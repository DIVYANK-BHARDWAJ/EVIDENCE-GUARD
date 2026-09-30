"""Self-service Face ID requests. Activation happens only after an admin approves."""

from __future__ import annotations

import os
from datetime import datetime

import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from api.auth import get_current_user, get_db, log_action, require_admin
from api.face_auth import ENROLLMENT_SAMPLES, _http_error, _read_image, _require_enabled
from api.face_rate_limit import allow
from common.models import FaceEnrollmentRequest, FaceEnrollmentSample, FaceProfile, User
from api import face_auth as face_api
from core.face_auth import pack_embeddings, seal_template
from services.account_security import account_block_code, block_message, mask_email
from services.email_service import EmailDeliveryError, get_email_service
from services.face_enrollment import (
    SAMPLE_LABELS,
    SELF_SERVICE_ROLES,
    expire_due_requests,
    new_request_id,
    purge_request_files,
    request_ttl,
    required_samples,
    review_url,
    samples_consistent,
    write_sample,
)

router = APIRouter(tags=["face-requests"])


class RejectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str


def _reject(status_code: int, code: str, message: str) -> None:
    raise HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _own_status(db: Session, user: User) -> dict:
    expire_due_requests(db)
    profile = db.query(FaceProfile).filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True)).first()
    pending = (
        db.query(FaceEnrollmentRequest)
        .filter(FaceEnrollmentRequest.user_id == user.id, FaceEnrollmentRequest.status == "pending")
        .order_by(FaceEnrollmentRequest.created_at.desc())
        .first()
    )
    latest = (
        db.query(FaceEnrollmentRequest)
        .filter(FaceEnrollmentRequest.user_id == user.id)
        .order_by(FaceEnrollmentRequest.created_at.desc())
        .first()
    )
    if pending is not None:
        label = "pending"
    elif profile is not None:
        label = "active"
    elif latest is not None and latest.status in {"rejected", "expired", "cancelled"}:
        label = latest.status
    elif db.query(FaceProfile).filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(False)).first():
        label = "revoked"
    else:
        label = "not_enrolled"
    current = pending or latest
    return {
        "face_status": label,
        "request_id": current.request_id if current and label in {"pending", "rejected", "expired"} else None,
        "submitted_at": current.created_at.isoformat() if current and current.created_at else None,
        "reason": current.rejection_reason if current and label == "rejected" else None,
        "enrolled": profile is not None,
    }


def _notify_admins(db: Session, user: User, row: FaceEnrollmentRequest) -> None:
    configured = os.getenv("FACE_ENROLLMENT_ADMIN_EMAIL", "").strip()
    if configured:
        recipients = [item.strip() for item in configured.split(",") if item.strip()]
    else:
        recipients = [
            admin.email
            for admin in db.query(User).filter(User.role == "admin", User.email.isnot(None)).all()
            if admin.email and (admin.account_status or "active") == "active" and admin.is_active
        ]
    if os.getenv("FACE_ENROLLMENT_ADMIN_NOTIFICATION_ENABLED", "true").strip().lower() in {"0", "false", "no", "off"}:
        return
    link = review_url(row.request_id)
    for recipient in recipients:
        try:
            get_email_service().send_face_review_request(
                to_email=recipient,
                full_name=user.full_name or user.username,
                username=user.username,
                role=user.role,
                email_mask=mask_email(user.email) if user.email else "not set",
                request_id=row.request_id,
                submitted_at=row.created_at.strftime("%d %b %Y %H:%M UTC") if row.created_at else "",
                review_link=link,
            )
            log_action(db, "system", "face_enrollment_notification_sent", row.request_id)
        except EmailDeliveryError:
            log_action(db, "system", "face_enrollment_notification_sent", f"{row.request_id} delivery_failed")


@router.get("/auth/face/enrollment-status")
def enrollment_status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _own_status(db, user)


@router.post("/auth/face/enrollment-request")
async def submit_enrollment_request(
    consent: str = Form(...),
    user_id: str | None = Form(None),
    samples: list[UploadFile] = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_enabled()
    if user_id not in (None, ""):
        _reject(400, "USER_ID_NOT_ALLOWED", "Enrollment uses the signed-in operator only.")
    if user.role not in SELF_SERVICE_ROLES:
        _reject(403, "ROLE_NOT_ALLOWED", "This role cannot submit a Face ID request.")
    blocked = account_block_code(user)
    if blocked:
        _reject(403, blocked, block_message(blocked))
    if str(consent).strip().lower() not in {"1", "true", "yes", "on"}:
        _reject(400, "CONSENT_REQUIRED", "Enrollment requires explicit consent.")
    if not allow(f"face-enrollment:{user.id}", limit=3, window_seconds=3600):
        _reject(429, "TOO_MANY_ATTEMPTS", "Too many enrollment attempts. Wait and try again.")
    expire_due_requests(db)
    pending = (
        db.query(FaceEnrollmentRequest)
        .filter(FaceEnrollmentRequest.user_id == user.id, FaceEnrollmentRequest.status == "pending")
        .first()
    )
    if pending is not None:
        _reject(409, "FACE_ENROLLMENT_ALREADY_PENDING", "A Face ID request is already waiting for review.")
    row = await _build_pending_enrollment(db, user, samples)
    db.commit()
    log_action(db, user.username, "face_enrollment_requested", row.request_id)
    _notify_admins(db, user, row)
    return {
        "status": "pending_admin_review",
        "request_id": row.request_id,
        "submitted_at": row.created_at.isoformat() if row.created_at else None,
        "sample_count": ENROLLMENT_SAMPLES,
    }


async def _build_pending_enrollment(db: Session, user: User, samples: list[UploadFile]) -> FaceEnrollmentRequest:
    if len(samples) != required_samples():
        _reject(400, "INVALID_IMAGE", f"Enrollment requires exactly {ENROLLMENT_SAMPLES} samples.")

    service = face_api.get_face_service()
    vectors = []
    payloads = []
    for index, sample in enumerate(samples):
        data = await _read_image(sample, sample_index=index)
        if len(data) > int(float(os.getenv("FACE_ENROLLMENT_MAX_IMAGE_MB", "5")) * 1024 * 1024):
            _reject(413, "IMAGE_TOO_LARGE", "Image is too large.")
        try:
            vectors.append(service.extract_embedding(data, sample_index=index))
        except Exception as exc:
            from core.face_auth import FaceAuthError

            if isinstance(exc, FaceAuthError):
                raise _http_error(exc) from exc
            raise
        payloads.append(data)
    if not samples_consistent(vectors):
        _reject(400, "INCONSISTENT_FACE_SAMPLES", "The five samples do not look like the same person. Capture them again.")

    meta = service.model_metadata()
    stacked = np.stack(vectors).astype(np.float32)
    sealed, encrypted = seal_template(pack_embeddings(stacked, int(meta["embedding_dimension"])))
    now = datetime.utcnow()
    request_id = new_request_id()
    row = FaceEnrollmentRequest(
        request_id=request_id,
        user_id=user.id,
        status="pending",
        created_at=now,
        updated_at=now,
        expires_at=now + request_ttl(),
        consent_confirmed=True,
        sample_count=ENROLLMENT_SAMPLES,
        embedding=sealed,
        embedding_dimension=int(meta["embedding_dimension"]),
        model_name=str(meta["model_name"]),
        model_version=str(meta["model_version"]),
        detector_name=str(meta["detector_name"]),
        encrypted=encrypted,
    )
    db.add(row)
    db.flush()
    for index, payload in enumerate(payloads):
        path, digest = write_sample(request_id, payload)
        db.add(FaceEnrollmentSample(
            request_pk=row.id,
            sample_index=index,
            storage_path=path,
            checksum=digest,
        ))
    return row


async def stage_pending_enrollment(db: Session, user: User, samples: list[UploadFile]) -> FaceEnrollmentRequest:
    return await _build_pending_enrollment(db, user, samples)


@router.post("/auth/face/enrollment-cancel")
def cancel_enrollment(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = (
        db.query(FaceEnrollmentRequest)
        .filter(FaceEnrollmentRequest.user_id == user.id, FaceEnrollmentRequest.status == "pending")
        .first()
    )
    if row is None:
        _reject(404, "REQUEST_NOT_FOUND", "No pending Face ID request.")
    samples = db.query(FaceEnrollmentSample).filter(FaceEnrollmentSample.request_pk == row.id).all()
    purge_request_files(samples)
    row.embedding = None
    row.status = "cancelled"
    row.updated_at = datetime.utcnow()
    db.commit()
    log_action(db, user.username, "face_enrollment_cancelled", row.request_id)
    return {"status": "cancelled", "request_id": row.request_id}


def _pending_request(db: Session, request_id: str) -> FaceEnrollmentRequest:
    row = db.query(FaceEnrollmentRequest).filter(FaceEnrollmentRequest.request_id == request_id).first()
    if row is None:
        _reject(404, "REQUEST_NOT_FOUND", "Face enrollment request not found.")
    return row


@router.get("/admin/face-requests/{request_id}/review")
def review_redirect(request_id: str):
    """Public bookmark only. It does not reveal images or grant access."""
    return RedirectResponse(url=f"/static/index.html?face_request={request_id}")


@router.get("/admin/face-requests")
def list_requests(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    removed = expire_due_requests(db)
    if removed:
        log_action(db, admin.username, "face_enrollment_expired", str(removed))
    payload = []
    rows = db.query(FaceEnrollmentRequest).order_by(FaceEnrollmentRequest.created_at.desc()).limit(100).all()
    for row in rows:
        user = db.query(User).filter(User.id == row.user_id).first()
        payload.append({
            "request_id": row.request_id,
            "full_name": user.full_name if user else None,
            "username": user.username if user else None,
            "role": user.role if user else None,
            "account_status": (user.account_status or "active") if user else None,
            "sample_count": row.sample_count,
            "submitted_at": row.created_at.isoformat() if row.created_at else None,
            "status": row.status,
        })
    return payload


@router.get("/admin/face-requests/{request_id}")
def request_detail(request_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = _pending_request(db, request_id)
    user = db.query(User).filter(User.id == row.user_id).first()
    log_action(db, admin.username, "face_enrollment_reviewed", row.request_id)
    samples = (
        db.query(FaceEnrollmentSample)
        .filter(FaceEnrollmentSample.request_pk == row.id, FaceEnrollmentSample.deleted_at.is_(None))
        .order_by(FaceEnrollmentSample.sample_index)
        .all()
    )
    return {
        "request_id": row.request_id,
        "status": row.status,
        "full_name": user.full_name if user else None,
        "username": user.username if user else None,
        "role": user.role if user else None,
        "account_status": (user.account_status or "active") if user else None,
        "email": mask_email(user.email) if user and user.email else None,
        "submitted_at": row.created_at.isoformat() if row.created_at else None,
        "consent_confirmed": bool(row.consent_confirmed),
        "sample_count": row.sample_count,
        "samples": [
            {"sample_id": sample.id, "label": SAMPLE_LABELS[sample.sample_index], "index": sample.sample_index}
            for sample in samples
        ],
        "quality": "PASS" if row.status == "pending" and len(samples) == ENROLLMENT_SAMPLES else row.status.upper(),
    }


@router.get("/admin/face-requests/{request_id}/samples/{sample_id}")
def sample_image(
    request_id: str,
    sample_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = _pending_request(db, request_id)
    sample = (
        db.query(FaceEnrollmentSample)
        .filter(
            FaceEnrollmentSample.id == sample_id,
            FaceEnrollmentSample.request_pk == row.id,
            FaceEnrollmentSample.deleted_at.is_(None),
        )
        .first()
    )
    if sample is None or not sample.storage_path or not os.path.isfile(sample.storage_path):
        _reject(404, "SAMPLE_NOT_FOUND", "Enrollment sample is no longer available.")
    label = SAMPLE_LABELS[sample.sample_index] if sample.sample_index < len(SAMPLE_LABELS) else "sample"
    return FileResponse(
        sample.storage_path,
        media_type="image/jpeg",
        filename=f"{label.lower()}.jpg",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/admin/face-requests/{request_id}/approve")
def approve_request(request_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = _pending_request(db, request_id)
    if row.status != "pending":
        _reject(409, "REQUEST_NOT_PENDING", "This request is no longer pending.")
    if not row.embedding:
        _reject(400, "FACE_MODEL_UNAVAILABLE", "This request has no enrollment template.")
    user = db.query(User).filter(User.id == row.user_id).first()
    if user is None:
        _reject(404, "USER_NOT_FOUND", "Operator not found.")
    if user.id == admin.id:
        _reject(403, "SELF_APPROVAL_FORBIDDEN", "Another administrator must approve this Face ID request.")
    samples = db.query(FaceEnrollmentSample).filter(FaceEnrollmentSample.request_pk == row.id).all()
    if len([sample for sample in samples if not sample.deleted_at]) != ENROLLMENT_SAMPLES:
        _reject(400, "INVALID_IMAGE", "Enrollment samples are incomplete.")
    now = datetime.utcnow()
    activated_account = False
    blocked = account_block_code(user)
    if blocked == "ACCOUNT_PENDING_APPROVAL" and user.email_verified:
        from common.roles import public_role_or_none

        requested = public_role_or_none(user.requested_role)
        if requested:
            user.role = requested
        user.account_status = "active"
        user.is_active = True
        user.approved_at = now
        user.approved_by_admin_id = admin.id
        user.updated_at = now
        activated_account = True
        blocked = None
    if blocked:
        _reject(403, blocked, block_message(blocked))
    existing = db.query(FaceProfile).filter(FaceProfile.user_id == user.id).first()
    replaced = existing is not None and existing.is_active
    if existing is None:
        profile = FaceProfile(
            user_id=user.id,
            embedding=row.embedding,
            embedding_dimension=row.embedding_dimension,
            model_name=row.model_name,
            model_version=row.model_version,
            detector_name=row.detector_name,
            is_active=True,
            enrollment_sample_count=row.sample_count,
            encrypted=row.encrypted,
            enrolled_by_admin_id=admin.id,
            source_request_id=row.request_id,
        )
        db.add(profile)
    else:
        profile = existing
        profile.embedding = row.embedding
        profile.embedding_dimension = row.embedding_dimension
        profile.model_name = row.model_name
        profile.model_version = row.model_version
        profile.detector_name = row.detector_name
        profile.is_active = True
        profile.enrollment_sample_count = row.sample_count
        profile.encrypted = row.encrypted
        profile.enrolled_by_admin_id = admin.id
        profile.source_request_id = row.request_id
        profile.updated_at = now
    row.status = "approved"
    row.reviewed_at = now
    row.reviewed_by_admin_id = admin.id
    row.updated_at = now
    row.embedding = None
    purge_request_files(samples)
    db.commit()
    log_action(db, admin.username, "face_enrollment_approved", f"{row.request_id} {user.username}")
    log_action(db, admin.username, "face_profile_activated", user.username)
    if activated_account:
        log_action(db, admin.username, "admin_user_approved", user.username)
    if replaced:
        log_action(db, admin.username, "face_profile_replaced", user.username)
    if activated_account and user.email:
        try:
            get_email_service().send_account_approved(
                to_email=user.email,
                full_name=user.full_name or user.username,
                username=user.username,
            )
        except EmailDeliveryError:
            pass
    if user.email:
        try:
            get_email_service().send_face_enrollment_approved(
                to_email=user.email,
                full_name=user.full_name or user.username,
            )
        except EmailDeliveryError:
            pass
    return {"status": "approved", "username": user.username, "enrolled": True}


@router.post("/admin/face-requests/{request_id}/reject")
def reject_request(
    request_id: str,
    body: RejectBody,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = _pending_request(db, request_id)
    if row.status != "pending":
        _reject(409, "REQUEST_NOT_PENDING", "This request is no longer pending.")
    reason = body.reason.strip()
    if not reason or len(reason) > 240:
        _reject(400, "INVALID_REASON", "Provide a short rejection reason.")
    user = db.query(User).filter(User.id == row.user_id).first()
    samples = db.query(FaceEnrollmentSample).filter(FaceEnrollmentSample.request_pk == row.id).all()
    now = datetime.utcnow()
    row.status = "rejected"
    row.rejection_reason = reason
    row.reviewed_at = now
    row.reviewed_by_admin_id = admin.id
    row.updated_at = now
    row.embedding = None
    purge_request_files(samples)
    db.commit()
    log_action(db, admin.username, "face_enrollment_rejected", f"{row.request_id} {reason}")
    if user and user.email:
        try:
            get_email_service().send_face_enrollment_rejected(
                to_email=user.email,
                full_name=user.full_name or user.username,
                reason=reason,
            )
        except EmailDeliveryError:
            pass
    active = (
        db.query(FaceProfile)
        .filter(FaceProfile.user_id == row.user_id, FaceProfile.is_active.is_(True))
        .count()
    )
    return {"status": "rejected", "request_id": row.request_id, "active_profile": bool(active)}
