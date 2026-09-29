"""Temporary Face ID enrollment requests. Raw images never go to email or evidence search."""

from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from PIL import Image, UnidentifiedImageError

from common.models import FaceEnrollmentRequest, FaceEnrollmentSample

SELF_SERVICE_ROLES = {"admin", "investigator", "analyst", "viewer"}
SAMPLE_LABELS = ("FRONT", "LEFT", "RIGHT", "ALT", "FINAL")


def request_ttl() -> timedelta:
    try:
        hours = int(os.getenv("FACE_ENROLLMENT_REQUEST_TTL_HOURS", "24"))
    except ValueError:
        hours = 24
    return timedelta(hours=max(1, hours))


def required_samples() -> int:
    try:
        count = int(os.getenv("FACE_ENROLLMENT_REQUIRED_SAMPLES", "5"))
    except ValueError:
        count = 5
    return count if count == 5 else 5


def storage_root() -> Path:
    root = Path(os.getenv("FACE_ENROLLMENT_DIR", "private/face_enrollment"))
    root.mkdir(parents=True, exist_ok=True)
    return root


def new_request_id() -> str:
    return "FG-FACE-" + secrets.token_urlsafe(18)


def app_base_url() -> str:
    return os.getenv("PUBLIC_APP_URL", "http://127.0.0.1:8000").rstrip("/")


def review_url(request_id: str) -> str:
    return f"{app_base_url()}/admin/face-requests/{request_id}/review"


def samples_consistent(vectors: list[np.ndarray]) -> bool:
    base = np.asarray(vectors[0], dtype=np.float32)
    for other in vectors[1:]:
        if float(np.dot(base, np.asarray(other, dtype=np.float32))) < 0.65:
            return False
    return True


def write_sample(request_id: str, image_bytes: bytes) -> tuple[str, str]:
    """Store one temporary JPEG outside the public static directory. Returns path and checksum."""
    folder = storage_root() / request_id
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{secrets.token_hex(8)}.jpg"
    payload = _reencode(image_bytes)
    target.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    return str(target), digest


def _reencode(image_bytes: bytes) -> bytes:
    import io

    try:
        image = Image.open(io.BytesIO(image_bytes))
        image.load()
    except (UnidentifiedImageError, OSError):
        return image_bytes
    frame = image.convert("RGB")
    frame.thumbnail((1280, 1280))
    output = io.BytesIO()
    frame.save(output, format="JPEG", quality=85)
    return output.getvalue()


def purge_request_files(samples: list[FaceEnrollmentSample]) -> None:
    now = datetime.utcnow()
    for sample in samples:
        path = sample.storage_path or ""
        if path and os.path.isfile(path):
            try:
                os.remove(path)
            except OSError:
                pass
        folder = os.path.dirname(path)
        sample.storage_path = ""
        sample.deleted_at = now
        if folder and os.path.isdir(folder) and not os.listdir(folder):
            try:
                os.rmdir(folder)
            except OSError:
                pass


def expire_due_requests(db) -> int:
    now = datetime.utcnow()
    rows = (
        db.query(FaceEnrollmentRequest)
        .filter(FaceEnrollmentRequest.status == "pending", FaceEnrollmentRequest.expires_at < now)
        .all()
    )
    for row in rows:
        samples = db.query(FaceEnrollmentSample).filter(FaceEnrollmentSample.request_pk == row.id).all()
        purge_request_files(samples)
        row.embedding = None
        row.status = "expired"
        row.updated_at = now
    if rows:
        db.commit()
    return len(rows)
