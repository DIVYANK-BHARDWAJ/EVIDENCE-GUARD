"""Self-service Face ID requests stay pending until an administrator approves them."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

import numpy as np

from api.auth import create_access_token, hash_password
from api.face_rate_limit import reset_rate_limits
from common.models import AuditLog, FaceEnrollmentRequest, FaceEnrollmentSample, FaceProfile, User

DIM = 8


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
        if image_bytes.startswith(b"ID"):
            digits = []
            for value in image_bytes[2:8]:
                if 48 <= value <= 57:
                    digits.append(chr(value))
                else:
                    break
            return _vector(int("".join(digits) or "0"))
        return _vector(0)


def _jpeg(payload: bytes):
    return ("face.jpg", payload, "image/jpeg")


class FakeMail:
    def __init__(self):
        self.sent = []

    def send_face_review_request(self, **kwargs):
        self.sent.append({"kind": "review", **kwargs})

    def send_face_enrollment_approved(self, **kwargs):
        self.sent.append({"kind": "approved", **kwargs})

    def send_face_enrollment_rejected(self, **kwargs):
        self.sent.append({"kind": "rejected", **kwargs})

    def send_login_otp(self, **kwargs):
        self.sent.append({"kind": "login", **kwargs})

    def send_registration_verification(self, **kwargs):
        self.sent.append({"kind": "registration", **kwargs})

    def send_account_approved(self, **kwargs):
        self.sent.append({"kind": "account", **kwargs})


@pytest.fixture(autouse=True)
def enrollment_isolation(monkeypatch, tmp_path):
    monkeypatch.setenv("FACE_AUTH_ENABLED", "true")
    monkeypatch.setenv("FACE_ENROLLMENT_DIR", str(tmp_path))
    monkeypatch.setenv("FACE_ENROLLMENT_ADMIN_EMAIL", "security@example.com")
    monkeypatch.setenv("FACE_ENROLLMENT_ADMIN_NOTIFICATION_ENABLED", "true")
    monkeypatch.setenv("PUBLIC_APP_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr("api.face_auth.get_face_service", lambda: FakeFaceService())
    box = FakeMail()
    monkeypatch.setattr("api.face_requests.get_email_service", lambda: box)
    monkeypatch.setattr("api.accounts.get_email_service", lambda: box)
    monkeypatch.setattr("services.account_security.get_email_service", lambda: box)
    reset_rate_limits()
    return box


def _user(db, username, role="investigator", **overrides):
    user = User(
        username=username,
        hashed_password=hash_password("password"),
        role=role,
        full_name=overrides.get("full_name", username),
        email=overrides.get("email", f"{username}@example.com"),
        email_verified=overrides.get("email_verified", True),
        account_status=overrides.get("account_status", "active"),
        is_active=overrides.get("is_active", True),
    )
    db.add(user)
    db.commit()
    return user


def _headers(user):
    return {"Authorization": f"Bearer {create_access_token(user.username, user.role)}"}


def _samples(prefix=b"ID7:same"):
    return [("samples", _jpeg(prefix + bytes([index]))) for index in range(5)]


def _submit(client, user, files=None, data=None):
    payload = {"consent": "true"}
    if data:
        payload.update(data)
    return client.post(
        "/auth/face/enrollment-request",
        data=payload,
        files=files if files is not None else _samples(),
        headers=_headers(user),
    )


@pytest.mark.parametrize("role", ["admin", "investigator", "analyst", "viewer"])
def test_operator_can_request_own_face(client, db_session, enrollment_isolation, role):
    user = _user(db_session, f"own-{role}", role=role, full_name="Nitish Kumar")
    response = _submit(client, user)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "pending_admin_review"
    assert body["sample_count"] == 5
    assert body["request_id"].startswith("FG-FACE-")
    assert "embedding" not in response.text
    assert "storage_path" not in response.text
    profile = db_session.query(FaceProfile).filter(FaceProfile.user_id == user.id).first()
    assert profile is None
    review = enrollment_isolation.sent[0]
    assert review["kind"] == "review"
    assert review["username"] == user.username
    assert review["request_id"] == body["request_id"]
    assert f"/admin/face-requests/{body['request_id']}/review" in review["review_link"]
    joined = str(review)
    assert "embedding" not in joined.lower()
    assert b"ID7" not in str(review).encode()


def test_supplied_user_id_is_rejected(client, db_session):
    user = _user(db_session, "spoof-source", role="investigator")
    other = _user(db_session, "spoof-target", role="viewer")
    response = _submit(client, user, data={"user_id": str(other.id)})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "USER_ID_NOT_ALLOWED"
    assert db_session.query(FaceEnrollmentRequest).count() == 0


def test_suspended_and_unverified_cannot_submit(client, db_session):
    suspended = _user(db_session, "suspended-op", account_status="suspended")
    unverified = _user(db_session, "unverified-op", email_verified=False)
    denied = _submit(client, suspended)
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "ACCOUNT_SUSPENDED"
    assert db_session.query(FaceEnrollmentRequest).filter_by(user_id=suspended.id).count() == 0
    assert _submit(client, unverified).json()["detail"]["code"] == "EMAIL_NOT_VERIFIED"


def test_consent_and_sample_count_required(client, db_session):
    user = _user(db_session, "consent-op")
    missing = _submit(client, user, data={"consent": "false"})
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "CONSENT_REQUIRED"
    short = _submit(client, user, files=[("samples", _jpeg(b"ID7:only"))])
    assert short.status_code == 400


def test_invalid_and_multiple_faces_rejected(client, db_session):
    user = _user(db_session, "bad-face")
    none = _submit(client, user, files=[("samples", _jpeg(b"NOFACE" + bytes([index]))) for index in range(5)])
    assert none.json()["detail"]["code"] == "NO_FACE_DETECTED"
    many = _submit(client, user, files=[("samples", _jpeg(b"MULTI" + bytes([index]))) for index in range(5)])
    assert many.json()["detail"]["code"] == "MULTIPLE_FACES_DETECTED"


def test_inconsistent_samples_and_duplicate_pending(client, db_session):
    user = _user(db_session, "dup-op")
    mixed = [("samples", _jpeg((b"ID1:a" if index == 0 else b"ID2:b") + bytes([index]))) for index in range(5)]
    assert _submit(client, user, files=mixed).json()["detail"]["code"] == "INCONSISTENT_FACE_SAMPLES"
    assert _submit(client, user).status_code == 200
    again = _submit(client, user)
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "FACE_ENROLLMENT_ALREADY_PENDING"


def test_non_admin_cannot_review_or_fetch_samples(client, db_session):
    operator = _user(db_session, "queue-op", role="analyst")
    submitted = _submit(client, operator)
    request_id = submitted.json()["request_id"]
    sample_id = db_session.query(FaceEnrollmentSample).first().id
    for role in ("investigator", "analyst", "viewer"):
        actor = _user(db_session, f"blocked-{role}", role=role)
        assert client.get("/admin/face-requests", headers=_headers(actor)).status_code == 403
        assert client.get(f"/admin/face-requests/{request_id}", headers=_headers(actor)).status_code == 403
    public = client.get(f"/admin/face-requests/{request_id}/samples/{sample_id}")
    assert public.status_code == 401
    redirect = client.get(f"/admin/face-requests/{request_id}/review", follow_redirects=False)
    assert redirect.status_code in {302, 307}
    assert f"face_request={request_id}" in redirect.headers["location"]
    assert "image" not in redirect.headers.get("content-type", "")


def test_admin_cannot_approve_own_face_request(client, db_session):
    requester = _user(db_session, "self-admin", role="admin", email="self-admin@example.com")
    reviewer = _user(db_session, "other-admin", role="admin", email="other-admin@example.com")
    submitted = _submit(client, requester)
    assert submitted.status_code == 200, submitted.text
    request_id = submitted.json()["request_id"]
    assert db_session.query(FaceProfile).filter(FaceProfile.user_id == requester.id).count() == 0
    denied = client.post(f"/admin/face-requests/{request_id}/approve", headers=_headers(requester))
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "SELF_APPROVAL_FORBIDDEN"
    approved = client.post(f"/admin/face-requests/{request_id}/approve", headers=_headers(reviewer))
    assert approved.status_code == 200
    profile = db_session.query(FaceProfile).filter(FaceProfile.user_id == requester.id).one()
    assert profile.is_active is True
    assert profile.enrolled_by_admin_id == reviewer.id


def test_admin_reviews_and_approval_activates_profile(client, db_session, enrollment_isolation):
    operator = _user(db_session, "approve-op", role="viewer", full_name="Nitish Kumar")
    admin = _user(db_session, "approve-admin", role="admin", email="admin-review@example.com")
    request_id = _submit(client, operator).json()["request_id"]
    listing = client.get("/admin/face-requests", headers=_headers(admin))
    assert listing.status_code == 200
    assert listing.json()[0]["username"] == "approve-op"
    detail = client.get(f"/admin/face-requests/{request_id}", headers=_headers(admin))
    assert detail.status_code == 200
    assert "embedding" not in detail.text
    assert detail.json()["email"].endswith("@example.com")
    assert "*" in detail.json()["email"]
    sample = detail.json()["samples"][0]
    stored = db_session.query(FaceEnrollmentSample).filter(FaceEnrollmentSample.id == sample["sample_id"]).one()
    stored_path = stored.storage_path
    assert Path(stored_path).is_file()
    assert "static" not in Path(stored_path).parts
    picture = client.get(
        f"/admin/face-requests/{request_id}/samples/{sample['sample_id']}",
        headers=_headers(admin),
    )
    assert picture.status_code == 200
    assert picture.headers["cache-control"] == "no-store"
    assert picture.headers["content-type"].startswith("image/jpeg")
    approved = client.post(f"/admin/face-requests/{request_id}/approve", headers=_headers(admin))
    assert approved.status_code == 200
    assert "embedding" not in approved.text
    db_session.expire_all()
    profile = db_session.query(FaceProfile).filter(FaceProfile.user_id == operator.id).one()
    assert profile.is_active is True
    assert profile.enrolled_by_admin_id == admin.id
    assert profile.source_request_id == request_id
    assert db_session.query(FaceEnrollmentRequest).filter_by(request_id=request_id).one().embedding is None
    assert not Path(stored_path).exists()
    assert enrollment_isolation.sent[-1]["kind"] == "approved"
    actions = {row.action for row in db_session.query(AuditLog).all()}
    assert {"face_enrollment_requested", "face_enrollment_approved", "face_profile_activated"} <= actions


def test_approved_face_login_still_requires_email_otp(client, db_session, monkeypatch):
    operator = _user(db_session, "otp-op", role="investigator")
    admin = _user(db_session, "otp-admin", role="admin")
    request_id = _submit(client, operator).json()["request_id"]
    client.post(f"/admin/face-requests/{request_id}/approve", headers=_headers(admin))
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    monkeypatch.setenv("FACE_LOGIN_REQUIRED", "false")
    login = client.post("/auth/face/login", files={"frame": _jpeg(b"ID7:probe")})
    assert login.status_code == 200
    body = login.json()
    assert body["status"] == "otp_required"
    assert "access_token" not in body
    assert "embedding" not in login.text


def test_rejection_deletes_samples_and_allows_resubmit(client, db_session, enrollment_isolation):
    operator = _user(db_session, "reject-op", role="analyst")
    admin = _user(db_session, "reject-admin", role="admin")
    request_id = _submit(client, operator).json()["request_id"]
    stored = db_session.query(FaceEnrollmentSample).all()
    paths = [row.storage_path for row in stored]
    rejected = client.post(
        f"/admin/face-requests/{request_id}/reject",
        json={"reason": "Image quality insufficient"},
        headers=_headers(admin),
    )
    assert rejected.status_code == 200
    assert rejected.json()["active_profile"] is False
    db_session.expire_all()
    assert db_session.query(FaceProfile).filter(FaceProfile.user_id == operator.id).count() == 0
    assert all(not Path(path).exists() for path in paths)
    assert enrollment_isolation.sent[-1]["kind"] == "rejected"
    assert "Image quality insufficient" in enrollment_isolation.sent[-1]["reason"]
    assert db_session.query(AuditLog).filter(AuditLog.action == "face_enrollment_rejected").count() == 1
    assert _submit(client, operator).status_code == 200


def test_rejected_reenroll_keeps_existing_profile(client, db_session):
    operator = _user(db_session, "keep-op", role="investigator")
    admin = _user(db_session, "keep-admin", role="admin")
    enrolled = client.post(
        "/auth/face/enroll",
        data={"user_id": str(operator.id), "consent": "true"},
        files=_samples(b"ID3:old"),
        headers=_headers(admin),
    )
    assert enrolled.status_code == 200
    request_id = _submit(client, operator, files=_samples(b"ID4:new")).json()["request_id"]
    assert db_session.query(FaceProfile).filter(FaceProfile.user_id == operator.id, FaceProfile.is_active.is_(True)).count() == 1
    client.post(
        f"/admin/face-requests/{request_id}/reject",
        json={"reason": "Try again"},
        headers=_headers(admin),
    )
    db_session.expire_all()
    profile = db_session.query(FaceProfile).filter(FaceProfile.user_id == operator.id).one()
    assert profile.is_active is True
    assert profile.source_request_id is None


def test_expired_request_deletes_images(client, db_session):
    operator = _user(db_session, "expire-op")
    request_id = _submit(client, operator).json()["request_id"]
    row = db_session.query(FaceEnrollmentRequest).filter_by(request_id=request_id).one()
    paths = [sample.storage_path for sample in db_session.query(FaceEnrollmentSample).filter_by(request_pk=row.id)]
    row.expires_at = datetime.utcnow() - timedelta(hours=1)
    db_session.commit()
    status = client.get("/auth/face/enrollment-status", headers=_headers(operator))
    assert status.json()["face_status"] == "expired"
    db_session.expire_all()
    assert db_session.query(FaceEnrollmentRequest).filter_by(request_id=request_id).one().embedding is None
    assert all(not Path(path).exists() for path in paths)


def test_review_email_has_no_image_markup():
    from services.email_service import _face_review_html

    html = _face_review_html("Nitish Kumar", "nitish", "investigator", "n***h@example.com", "FG-FACE-abc", "29 Sep 2026", "http://127.0.0.1:8000/admin/face-requests/FG-FACE-abc/review")
    assert "REVIEW REQUEST" in html
    assert "<img" not in html.lower()
    assert "embedding" not in html.lower()
    assert "attachment" not in html.lower()


def test_signup_face_capture_waits_for_admin_review(client, db_session, enrollment_isolation):
    response = client.post(
        "/auth/register/with-face",
        data={
            "full_name": "New Operator",
            "username": "new-op",
            "email": "new-op@example.com",
            "password": "correct-horse-battery",
            "accept_terms": "true",
            "consent": "true",
        },
        files=_samples(),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "email_verification_required"
    assert body["face_status"] == "pending_admin_review"
    assert "approving" in body["message"].lower()
    code = next(item["code"] for item in enrollment_isolation.sent if item["kind"] == "registration")
    verified = client.post(
        "/auth/register/verify-email",
        json={"challenge_id": body["challenge_id"], "code": code},
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["status"] == "pending_approval"
    assert verified.json()["face_status"] == "pending_admin_review"
    db_session.expire_all()
    user = db_session.query(User).filter(User.username == "new-op").one()
    assert db_session.query(FaceProfile).filter(FaceProfile.user_id == user.id).first() is None
    request_row = db_session.query(FaceEnrollmentRequest).filter(FaceEnrollmentRequest.user_id == user.id).one()
    assert request_row.status == "pending"
    admin = _user(db_session, "signup-admin", role="admin")
    listed = client.get("/admin/users", headers=_headers(admin))
    match = next(row for row in listed.json() if row["username"] == "new-op")
    assert match["account_status"] == "pending_approval"
    assert match["face_request_id"] == request_row.request_id
    detail = client.get(f"/admin/face-requests/{request_row.request_id}", headers=_headers(admin))
    assert detail.status_code == 200
    assert detail.json()["account_status"] == "pending_approval"
    assert len(detail.json()["samples"]) == 5
    sample_id = detail.json()["samples"][0]["sample_id"]
    image = client.get(
        f"/admin/face-requests/{request_row.request_id}/samples/{sample_id}",
        headers=_headers(admin),
    )
    assert image.status_code == 200
    assert image.headers["content-type"].startswith("image/jpeg")
    review = next(item for item in enrollment_isolation.sent if item["kind"] == "review")
    assert "sample" not in review
    assert "embedding" not in review
    approved = client.post(f"/admin/face-requests/{request_row.request_id}/approve", headers=_headers(admin))
    assert approved.status_code == 200, approved.text
    db_session.expire_all()
    assert db_session.query(User).filter(User.username == "new-op").one().account_status == "active"
    assert db_session.query(FaceProfile).filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True)).count() == 1
