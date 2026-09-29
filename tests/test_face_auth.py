"""Operator face authentication. The embedding model is mocked; CI must stay offline."""

from pathlib import Path

import numpy as np
import pytest
from cryptography.fernet import Fernet

from api.face_rate_limit import reset_rate_limits
from api.auth import create_access_token, hash_password
from common.models import AuditLog, FaceProfile, User
from core.face_auth import (
    GalleryEntry,
    PoorFaceQuality,
    best_match,
    liveness_pose_changed,
    open_template,
    pack_embeddings,
    seal_template,
    unpack_embeddings,
    validate_face_quality,
)
from PIL import Image

DIM = 8


def seed_user(db_session, username, password="password", role="viewer"):
    user = User(username=username, hashed_password=hash_password(password), role=role)
    db_session.add(user)
    db_session.commit()
    return user


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _vector(index: int) -> np.ndarray:
    vector = np.zeros(DIM, dtype=np.float32)
    vector[index % DIM] = 1.0
    return vector


class FakeFaceService:
    def model_metadata(self):
        return {
            "model_name": "test-facenet",
            "model_version": "vggface2",
            "detector_name": "test-mtcnn",
            "embedding_dimension": DIM,
        }

    def extract_embedding(self, image_bytes: bytes, sample_index: int | None = None) -> np.ndarray:
        from core.face_auth import InvalidFaceImage, MultipleFacesDetected, NoFaceDetected, PoorFaceQuality

        if image_bytes.startswith(b"NOFACE"):
            raise NoFaceDetected("No face detected", sample_index=sample_index)
        if image_bytes.startswith(b"MULTI"):
            raise MultipleFacesDetected("Exactly one face must be in frame", sample_index=sample_index)
        if image_bytes.startswith(b"POOR"):
            raise PoorFaceQuality("Hold still so the image is sharp", sample_index=sample_index)
        if image_bytes.startswith(b"BADIMG"):
            raise InvalidFaceImage("Image could not be read", sample_index=sample_index)
        if image_bytes.startswith(b"ID"):
            digits = []
            for value in image_bytes[2:8]:
                if 48 <= value <= 57:
                    digits.append(chr(value))
                else:
                    break
            return _vector(int("".join(digits) or "0"))
        return _vector(0)

    def measure_yaw(self, image_bytes: bytes) -> float:
        if image_bytes.startswith(b"YAW"):
            return float(image_bytes.split(b":", 1)[1])
        return 0.0


@pytest.fixture(autouse=True)
def face_test_isolation(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("FACE_AUTH_ENABLED", "true")
    monkeypatch.setenv("FACE_LIVENESS_ENABLED", "false")
    monkeypatch.delenv("FACE_EMBEDDING_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr("api.face_auth.get_face_service", lambda: FakeFaceService())
    reset_rate_limits()


def _jpeg(payload: bytes):
    return ("face.jpg", payload, "image/jpeg")


def _enroll(client, token, user_id, payload=b"ID0:sample", consent="true"):
    files = [("samples", _jpeg(payload + bytes([index]))) for index in range(5)]
    return client.post(
        "/auth/face/enroll",
        data={"user_id": str(user_id), "consent": consent},
        files=files,
        headers=bearer(token),
    )


def _login_frame(client, payload=b"ID0:probe"):
    return client.post("/auth/face/login", files={"frame": _jpeg(payload)})


def test_password_login_still_works(client, db_session):
    seed_user(db_session, "password-still-works", password="s3cret", role="investigator")
    response = client.post("/auth/token", data={"username": "password-still-works", "password": "s3cret"})
    assert response.status_code == 200
    assert response.json()["token_type"] == "bearer"
    assert "embedding" not in response.text


def test_admin_can_enroll_user(client, db_session):
    admin = seed_user(db_session, "face-admin", password="adminpass", role="admin")
    target = seed_user(db_session, "face-operator", role="investigator")
    token = __import__("api.auth", fromlist=["create_access_token"]).create_access_token(admin.username, "admin")

    response = _enroll(client, token, target.id)
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["username"] == "face-operator"
    assert body["enrolled"] is True
    assert body["samples_processed"] == 5
    assert body["replaced"] is False
    assert "embedding" not in response.text
    profile = db_session.query(FaceProfile).filter(FaceProfile.user_id == target.id).one()
    assert profile.is_active is True
    assert profile.enrollment_sample_count == 5
    assert profile.embedding_dimension == DIM
    audit = db_session.query(AuditLog).filter(AuditLog.action == "face_enrollment").all()
    assert any(entry.username == "face-admin" for entry in audit)


def test_non_admin_cannot_enroll(client, db_session):
    viewer = seed_user(db_session, "face-viewer", role="viewer")
    target = seed_user(db_session, "face-target", role="viewer")
    from api.auth import create_access_token

    token = create_access_token(viewer.username, "viewer")
    response = _enroll(client, token, target.id)
    assert response.status_code == 403
    assert db_session.query(FaceProfile).count() == 0


def test_enrollment_rejects_missing_consent(client, db_session):
    admin = seed_user(db_session, "consent-admin", role="admin")
    target = seed_user(db_session, "consent-user", role="viewer")
    from api.auth import create_access_token

    response = _enroll(client, create_access_token(admin.username, "admin"), target.id, consent="false")
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "CONSENT_REQUIRED"


def test_enrollment_rejects_zero_faces(client, db_session):
    admin = seed_user(db_session, "noface-admin", role="admin")
    target = seed_user(db_session, "noface-user", role="viewer")
    from api.auth import create_access_token

    response = _enroll(
        client,
        create_access_token(admin.username, "admin"),
        target.id,
        payload=b"NOFACE",
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "NO_FACE_DETECTED"


def test_enrollment_rejects_multiple_faces(client, db_session):
    admin = seed_user(db_session, "multi-admin", role="admin")
    target = seed_user(db_session, "multi-user", role="viewer")
    from api.auth import create_access_token

    response = _enroll(
        client,
        create_access_token(admin.username, "admin"),
        target.id,
        payload=b"MULTI",
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "MULTIPLE_FACES_DETECTED"


def test_successful_face_login_issues_existing_jwt(client, db_session):
    admin = seed_user(db_session, "login-admin", role="admin")
    target = seed_user(db_session, "login-face", role="investigator")
    from api.auth import create_access_token

    assert _enroll(client, create_access_token(admin.username, "admin"), target.id).status_code == 200
    response = _login_frame(client, b"ID0:probe")
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["username"] == "login-face"
    assert body["role"] == "investigator"
    assert body["authentication_method"] == "face"
    assert "embedding" not in response.text
    assert "similarity" not in response.text
    me = client.get("/auth/me", headers=bearer(body["access_token"]))
    assert me.status_code == 200
    assert me.json()["username"] == "login-face"
    audit = db_session.query(AuditLog).filter(AuditLog.action == "face_login_success").all()
    assert any(entry.username == "login-face" and "authentication_method=face" in entry.detail for entry in audit)


def test_unknown_face_rejected_without_identity_leak(client, db_session):
    admin = seed_user(db_session, "unknown-admin", role="admin")
    target = seed_user(db_session, "known-operator", role="viewer")
    from api.auth import create_access_token

    assert _enroll(client, create_access_token(admin.username, "admin"), target.id, payload=b"ID0:known").status_code == 200
    response = _login_frame(client, b"ID3:stranger")
    assert response.status_code == 401
    detail = response.json()["detail"]
    assert detail["code"] == "FACE_NOT_VERIFIED"
    assert detail["message"] == "We couldn't verify your identity."
    assert "known-operator" not in response.text
    audit = db_session.query(AuditLog).filter(AuditLog.action == "face_login_failure").all()
    assert audit
    assert all("known-operator" not in (entry.detail or "") for entry in audit)


def test_below_threshold_match_rejected(monkeypatch):
    monkeypatch.setenv("FACE_MATCH_THRESHOLD", "0.9")
    probe = _vector(0)
    near = _vector(0) * 0.5 + _vector(1) * 0.5
    near = near / np.linalg.norm(near)
    user_id, reason = best_match(probe, [GalleryEntry(user_id=7, vectors=np.stack([near]))])
    assert user_id is None
    assert reason == "low_confidence"


def test_ambiguous_match_rejected(monkeypatch):
    monkeypatch.setenv("FACE_MATCH_THRESHOLD", "0.5")
    monkeypatch.setenv("FACE_MATCH_MARGIN", "0.2")
    probe = _vector(0)
    twin = _vector(0)
    user_id, reason = best_match(
        probe,
        [
            GalleryEntry(user_id=1, vectors=np.stack([probe])),
            GalleryEntry(user_id=2, vectors=np.stack([twin])),
        ],
    )
    assert user_id is None
    assert reason == "low_confidence"


def test_inactive_profile_ignored(client, db_session):
    admin = seed_user(db_session, "inactive-admin", role="admin")
    target = seed_user(db_session, "inactive-user", role="viewer")
    from api.auth import create_access_token

    assert _enroll(client, create_access_token(admin.username, "admin"), target.id).status_code == 200
    profile = db_session.query(FaceProfile).filter(FaceProfile.user_id == target.id).one()
    profile.is_active = False
    db_session.commit()
    response = _login_frame(client)
    assert response.status_code == 401
    assert response.json()["detail"]["message"] == "We couldn't verify your identity."


def test_disabled_face_auth_rejects_endpoint(client, db_session, monkeypatch):
    monkeypatch.setenv("FACE_AUTH_ENABLED", "false")
    admin = seed_user(db_session, "disabled-admin", role="admin")
    target = seed_user(db_session, "disabled-user", role="viewer")
    from api.auth import create_access_token

    response = _enroll(client, create_access_token(admin.username, "admin"), target.id)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "FACE_AUTH_DISABLED"
    password = client.post("/auth/token", data={"username": "disabled-admin", "password": "password"})
    assert password.status_code == 200


def test_rate_limiting(client):
    for _ in range(5):
        response = _login_frame(client, b"NOFACE")
        assert response.status_code == 401
        assert response.json()["detail"]["code"] == "FACE_NOT_ENROLLED"
    blocked = _login_frame(client, b"NOFACE")
    assert blocked.status_code == 429
    assert blocked.json()["detail"]["code"] == "TOO_MANY_ATTEMPTS"


def test_delete_enrollment_disables_face_login_and_keeps_password(client, db_session):
    admin = seed_user(db_session, "delete-admin", password="adminpass", role="admin")
    target = seed_user(db_session, "delete-user", password="keep-me", role="investigator")
    from api.auth import create_access_token

    token = create_access_token(admin.username, "admin")
    assert _enroll(client, token, target.id).status_code == 200
    removed = client.delete(f"/auth/face/{target.id}", headers=bearer(token))
    assert removed.status_code == 200
    assert removed.json()["enrolled"] is False
    assert "embedding" not in removed.text
    denied = _login_frame(client)
    assert denied.status_code == 401
    password = client.post("/auth/token", data={"username": "delete-user", "password": "keep-me"})
    assert password.status_code == 200
    audit = db_session.query(AuditLog).filter(AuditLog.action == "face_enrollment_removed").all()
    assert any(entry.username == "delete-admin" for entry in audit)


def test_templates_round_trip_without_pickle():
    vectors = np.stack([_vector(0), _vector(1)])
    blob = pack_embeddings(vectors, DIM)
    restored = unpack_embeddings(blob, DIM, 2)
    assert np.allclose(vectors, restored)


def test_optional_encryption_round_trip(monkeypatch):
    monkeypatch.setenv("FACE_EMBEDDING_ENCRYPTION_KEY", Fernet.generate_key().decode())
    blob, encrypted = seal_template(pack_embeddings(np.stack([_vector(2)]), DIM))
    assert encrypted is True
    opened = unpack_embeddings(open_template(blob, True), DIM, 1)
    assert np.allclose(opened[0], _vector(2))


def test_quality_rejects_tiny_face():
    image = Image.new("RGB", (200, 200), (120, 120, 120))
    with pytest.raises(PoorFaceQuality):
        validate_face_quality(image, np.array([90, 90, 110, 110], dtype=np.float32))


def test_liveness_pose_direction():
    assert liveness_pose_changed([0.0, -0.2], "left") is True
    assert liveness_pose_changed([0.0, 0.2], "right") is True
    assert liveness_pose_changed([0.0, 0.01], "left") is False


def test_evidence_worker_does_not_reference_face_auth():
    source = Path("workers/vision_tasks.py").read_text(encoding="utf-8")
    assert "face_auth" not in source
    assert "FaceProfile" not in source
    assert "InceptionResnet" not in source


def test_duplicate_enrollment_conflict(client, db_session):
    admin = seed_user(db_session, "dup-admin", role="admin")
    target = seed_user(db_session, "dup-user", role="viewer")
    from api.auth import create_access_token

    token = create_access_token(admin.username, "admin")
    assert _enroll(client, token, target.id).status_code == 200
    again = _enroll(client, token, target.id)
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "FACE_ALREADY_ENROLLED"
