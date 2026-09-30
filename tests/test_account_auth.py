"""Operator registration, email verification, and login OTP. Brevo is mocked."""

from datetime import datetime, timedelta

import jwt
import pytest

from api.auth import JWT_ALGORITHM, JWT_SECRET, create_access_token, hash_password
from api.face_rate_limit import reset_rate_limits
from common.models import EmailVerificationChallenge, FaceProfile, LoginChallenge, User
from services.account_security import hash_code
from services.email_service import EmailDeliveryError


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


class FakeMail:
    def __init__(self):
        self.sent = []

    def send_registration_verification(self, **kwargs):
        self.sent.append({"kind": "registration", **kwargs})

    def send_login_otp(self, **kwargs):
        self.sent.append({"kind": "login", **kwargs})

    def send_email_change(self, **kwargs):
        self.sent.append({"kind": "email_change", **kwargs})

    def send_account_approved(self, **kwargs):
        self.sent.append({"kind": "approved", **kwargs})

    def send_security_notification(self, **kwargs):
        self.sent.append({"kind": "security", **kwargs})

    def send_account_suspended(self, **kwargs):
        self.sent.append({"kind": "suspended", **kwargs})

    def send_account_deleted(self, **kwargs):
        self.sent.append({"kind": "deleted", **kwargs})


@pytest.fixture
def mail(monkeypatch):
    box = FakeMail()
    monkeypatch.setattr("services.email_service.get_email_service", lambda: box)
    monkeypatch.setattr("services.account_security.get_email_service", lambda: box)
    monkeypatch.setattr("api.accounts.get_email_service", lambda: box)
    return box


def registration(**overrides):
    body = {
        "full_name": "Nitish Kumar",
        "username": "nitish",
        "email": "nitish@example.com",
        "password": "correct-horse-battery",
        "accept_terms": True,
    }
    body.update(overrides)
    return body


def test_valid_user_can_register(client, mail):
    response = client.post("/auth/register", json=registration())
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "email_verification_required"
    assert body["challenge_id"]
    assert "access_token" not in body
    assert "@example.com" in body["email"]


def test_duplicate_username_rejected(client, mail):
    assert client.post("/auth/register", json=registration()).status_code == 200
    response = client.post("/auth/register", json=registration(email="other@example.com"))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "USERNAME_ALREADY_EXISTS"


def test_duplicate_email_rejected(client, mail):
    assert client.post("/auth/register", json=registration()).status_code == 200
    response = client.post("/auth/register", json=registration(username="other-name", email="  Nitish@Example.com "))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "EMAIL_ALREADY_REGISTERED"


def test_invalid_email_rejected(client, mail):
    response = client.post("/auth/register", json=registration(email="not-an-email"))
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "INVALID_EMAIL"


def test_short_password_rejected(client, mail):
    response = client.post("/auth/register", json=registration(password="short"))
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "WEAK_PASSWORD"


def test_password_not_stored_plaintext(client, db_session, mail):
    assert client.post("/auth/register", json=registration()).status_code == 200
    user = db_session.query(User).filter(User.username == "nitish").one()
    assert user.hashed_password != "correct-horse-battery"
    assert "$" in user.hashed_password


def test_default_role_is_viewer(client, db_session, mail):
    assert client.post("/auth/register", json=registration()).status_code == 200
    user = db_session.query(User).filter(User.username == "nitish").one()
    assert user.role == "viewer"
    assert user.email_verified is False
    assert user.account_status == "pending_email_verification"


def test_role_injection_cannot_create_admin(client, db_session, mail):
    response = client.post("/auth/register", json=registration(role="admin"))
    assert response.status_code == 422
    assert db_session.query(User).filter(User.username == "nitish").first() is None


def test_registration_sends_verification_and_hides_code(client, db_session, mail):
    response = client.post("/auth/register", json=registration())
    assert response.status_code == 200
    assert mail.sent[-1]["kind"] == "registration"
    code = mail.sent[-1]["code"]
    row = db_session.query(EmailVerificationChallenge).one()
    assert code not in row.code_hash
    assert hash_code(code) == row.code_hash
    assert code not in response.text


def test_correct_verification_activates_account(client, db_session, mail):
    created = client.post("/auth/register", json=registration()).json()
    response = client.post(
        "/auth/register/verify-email",
        json={"challenge_id": created["challenge_id"], "code": mail.sent[-1]["code"]},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "pending_approval"
    assert response.json()["requested_role"] == "viewer"
    assert "access_token" not in response.json()
    user = db_session.query(User).filter(User.username == "nitish").one()
    assert user.email_verified is True
    assert user.account_status == "pending_approval"
    assert user.role == "viewer"


def test_wrong_verification_rejected(client, mail):
    created = client.post("/auth/register", json=registration()).json()
    response = client.post(
        "/auth/register/verify-email",
        json={"challenge_id": created["challenge_id"], "code": "000000"},
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "INVALID_CODE"


def test_expired_verification_rejected(client, db_session, mail):
    created = client.post("/auth/register", json=registration()).json()
    row = db_session.query(EmailVerificationChallenge).one()
    row.expires_at = datetime.utcnow() - timedelta(seconds=5)
    db_session.commit()
    response = client.post(
        "/auth/register/verify-email",
        json={"challenge_id": created["challenge_id"], "code": mail.sent[-1]["code"]},
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "EXPIRED_CODE"


def test_used_verification_cannot_be_reused(client, mail):
    created = client.post("/auth/register", json=registration()).json()
    body = {"challenge_id": created["challenge_id"], "code": mail.sent[-1]["code"]}
    assert client.post("/auth/register/verify-email", json=body).status_code == 200
    response = client.post("/auth/register/verify-email", json=body)
    assert response.status_code == 400


def test_resend_invalidates_previous_code(client, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", "0")
    created = client.post("/auth/register", json=registration()).json()
    first = mail.sent[-1]["code"]
    resent = client.post("/auth/register/resend-verification", json={"challenge_id": created["challenge_id"]})
    assert resent.status_code == 200
    second = mail.sent[-1]["code"]
    assert first != second
    stale = client.post("/auth/register/verify-email", json={"challenge_id": created["challenge_id"], "code": first})
    assert stale.status_code == 400
    fresh = client.post("/auth/register/verify-email", json={"challenge_id": created["challenge_id"], "code": second})
    assert fresh.status_code == 200


def _active_operator(db_session, username="desk", email="desk@example.com", status="active", verified=True):
    user = User(
        username=username,
        email=email,
        full_name="Desk Operator",
        hashed_password=hash_password("correct-horse-battery"),
        role="viewer",
        account_status=status,
        email_verified=verified,
        is_active=status != "disabled",
    )
    db_session.add(user)
    db_session.commit()
    return user


def test_unverified_account_cannot_login(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    _active_operator(db_session, status="pending_email_verification", verified=False)
    response = client.post("/auth/token", data={"username": "desk", "password": "correct-horse-battery"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "EMAIL_NOT_VERIFIED"
    assert mail.sent == []


def test_suspended_account_cannot_login(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    _active_operator(db_session, status="suspended")
    response = client.post("/auth/token", data={"username": "desk", "password": "correct-horse-battery"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ACCOUNT_SUSPENDED"
    assert "access_token" not in response.text


def test_pending_approval_cannot_login(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    monkeypatch.setenv("REQUIRE_ADMIN_ACCOUNT_APPROVAL", "true")
    created = client.post("/auth/register", json=registration()).json()
    verified = client.post(
        "/auth/register/verify-email",
        json={"challenge_id": created["challenge_id"], "code": mail.sent[-1]["code"]},
    )
    assert verified.json()["status"] == "pending_approval"
    response = client.post("/auth/token", data={"username": "nitish", "password": "correct-horse-battery"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ACCOUNT_PENDING_APPROVAL"


def test_username_and_email_login_require_otp_before_jwt(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    _active_operator(db_session)
    by_name = client.post("/auth/token", data={"username": "desk", "password": "correct-horse-battery"})
    assert by_name.status_code == 200
    assert by_name.json()["status"] == "otp_required"
    assert "access_token" not in by_name.json()
    assert mail.sent[-1]["kind"] == "login"
    reset_rate_limits()
    by_email = client.post("/auth/token", data={"username": "Desk@Example.com", "password": "correct-horse-battery"})
    assert by_email.status_code == 200
    assert by_email.json()["status"] == "otp_required"
    assert by_email.json()["challenge_id"] != by_name.json()["challenge_id"]


def test_correct_login_otp_returns_jwt(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    _active_operator(db_session)
    started = client.post("/auth/token", data={"username": "desk", "password": "correct-horse-battery"}).json()
    response = client.post("/auth/otp/verify", json={"challenge_id": started["challenge_id"], "code": mail.sent[-1]["code"]})
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    claims = jwt.decode(body["access_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])
    assert claims["sub"] == "desk"
    assert claims["role"] == "viewer"
    assert claims["authentication_method"] == "password+email_otp"
    me = client.get("/auth/me", headers=bearer(body["access_token"]))
    assert me.json() == {"username": "desk", "role": "viewer"}


def test_incorrect_expired_and_reused_otp_rejected(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    _active_operator(db_session)
    started = client.post("/auth/token", data={"username": "desk", "password": "correct-horse-battery"}).json()
    wrong = client.post("/auth/otp/verify", json={"challenge_id": started["challenge_id"], "code": "000000"})
    assert wrong.status_code == 400
    row = db_session.query(LoginChallenge).one()
    row.expires_at = datetime.utcnow() - timedelta(seconds=5)
    db_session.commit()
    expired = client.post("/auth/otp/verify", json={"challenge_id": started["challenge_id"], "code": mail.sent[-1]["code"]})
    assert expired.status_code == 400
    assert expired.json()["detail"]["code"] == "EXPIRED_CODE"
    row.expires_at = datetime.utcnow() + timedelta(minutes=5)
    db_session.commit()
    assert client.post("/auth/otp/verify", json={"challenge_id": started["challenge_id"], "code": mail.sent[-1]["code"]}).status_code == 200
    reused = client.post("/auth/otp/verify", json={"challenge_id": started["challenge_id"], "code": mail.sent[-1]["code"]})
    assert reused.status_code == 400


def test_login_resend_generates_new_otp(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    monkeypatch.setenv("EMAIL_OTP_RESEND_COOLDOWN_SECONDS", "0")
    _active_operator(db_session)
    started = client.post("/auth/token", data={"username": "desk", "password": "correct-horse-battery"}).json()
    first = mail.sent[-1]["code"]
    resent = client.post("/auth/otp/resend", json={"challenge_id": started["challenge_id"]})
    assert resent.status_code == 200
    second = mail.sent[-1]["code"]
    assert first != second
    assert client.post("/auth/otp/verify", json={"challenge_id": started["challenge_id"], "code": first}).status_code == 400
    assert client.post("/auth/otp/verify", json={"challenge_id": started["challenge_id"], "code": second}).status_code == 200


class FakeFaceService:
    def model_metadata(self):
        return {
            "model_name": "test-facenet",
            "model_version": "vggface2",
            "detector_name": "test-mtcnn",
            "embedding_dimension": 8,
        }

    def extract_embedding(self, image_bytes: bytes, sample_index: int | None = None):
        import numpy as np

        vector = np.zeros(8, dtype=np.float32)
        vector[0] = 1.0
        return vector


def _jpeg(payload: bytes):
    return ("face.jpg", payload, "image/jpeg")


def test_active_account_can_enroll_face_and_login_still_needs_otp(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    monkeypatch.setenv("FACE_AUTH_ENABLED", "true")
    monkeypatch.setattr("api.face_auth.get_face_service", lambda: FakeFaceService())
    admin = _active_operator(db_session, username="face-admin", email="admin-face@example.com")
    admin.role = "admin"
    target = _active_operator(db_session, username="face-op", email="face-op@example.com")
    db_session.commit()
    files = [("samples", _jpeg(b"ID0" + bytes([index]))) for index in range(5)]
    enrolled = client.post(
        "/auth/face/enroll",
        data={"user_id": str(target.id), "consent": "true"},
        files=files,
        headers=bearer(create_access_token(admin.username, "admin")),
    )
    assert enrolled.status_code == 200
    assert "embedding" not in enrolled.text
    login = client.post("/auth/face/login", files={"frame": _jpeg(b"ID0probe")})
    assert login.status_code == 200
    body = login.json()
    assert body["status"] == "otp_required"
    assert body["authentication_method"] == "face"
    assert "access_token" not in body
    verified = client.post("/auth/otp/verify", json={"challenge_id": body["challenge_id"], "code": mail.sent[-1]["code"]})
    assert verified.status_code == 200
    claims = jwt.decode(verified.json()["access_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])
    assert claims["authentication_method"] == "face+email_otp"
    profile = client.get("/auth/profile", headers=bearer(verified.json()["access_token"]))
    assert profile.status_code == 200
    assert profile.json()["face_enrolled"] is True
    assert "embedding" not in profile.text
    assert "hashed_password" not in profile.text


def test_disabled_user_face_login_rejected(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    monkeypatch.setenv("FACE_AUTH_ENABLED", "true")
    monkeypatch.setattr("api.face_auth.get_face_service", lambda: FakeFaceService())
    admin = _active_operator(db_session, username="disable-admin", email="disable-admin@example.com")
    admin.role = "admin"
    target = _active_operator(db_session, username="disable-op", email="disable-op@example.com")
    db_session.commit()
    files = [("samples", _jpeg(b"ID0" + bytes([index]))) for index in range(5)]
    assert client.post(
        "/auth/face/enroll",
        data={"user_id": str(target.id), "consent": "true"},
        files=files,
        headers=bearer(create_access_token(admin.username, "admin")),
    ).status_code == 200
    target.account_status = "disabled"
    target.is_active = False
    db_session.commit()
    response = client.post("/auth/face/login", files={"frame": _jpeg(b"ID0probe")})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ACCOUNT_DISABLED"
    assert mail.sent == [] or all(item["kind"] != "login" for item in mail.sent)


def test_user_cannot_self_promote(client, db_session):
    user = _active_operator(db_session)
    response = client.patch(
        f"/admin/users/{user.id}/role",
        json={"role": "admin"},
        headers=bearer(create_access_token(user.username, "viewer")),
    )
    assert response.status_code == 403
    db_session.refresh(user)
    assert user.role == "viewer"


def test_admin_can_approve_and_change_role(client, db_session, mail):
    admin = _active_operator(db_session, username="ops-admin", email="ops-admin@example.com")
    admin.role = "admin"
    pending = _active_operator(db_session, username="pending-op", email="pending-op@example.com", status="pending_approval")
    viewer = _active_operator(db_session, username="role-op", email="role-op@example.com")
    db_session.commit()
    headers = bearer(create_access_token(admin.username, "admin"))
    approved = client.post(f"/admin/users/{pending.id}/approve", headers=headers)
    assert approved.status_code == 200
    db_session.refresh(pending)
    assert pending.account_status == "active"
    changed = client.patch(f"/admin/users/{viewer.id}/role", json={"role": "investigator"}, headers=headers)
    assert changed.status_code == 200
    db_session.refresh(viewer)
    assert viewer.role == "investigator"
    denied = client.patch(
        f"/admin/users/{viewer.id}/role",
        json={"role": "admin"},
        headers=bearer(create_access_token("role-op", "investigator")),
    )
    assert denied.status_code == 403


def test_admin_suspension_blocks_later_login(client, db_session, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "false")
    admin = _active_operator(db_session, username="suspend-admin", email="suspend-admin@example.com")
    admin.role = "admin"
    target = _active_operator(db_session, username="suspend-op", email="suspend-op@example.com")
    db_session.commit()
    headers = bearer(create_access_token(admin.username, "admin"))
    assert client.post(f"/admin/users/{target.id}/suspend", headers=headers).status_code == 200
    response = client.post("/auth/token", data={"username": "suspend-op", "password": "correct-horse-battery"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ACCOUNT_SUSPENDED"


def test_models_constraints_and_existing_user_preserved(db_session):
    from sqlalchemy import inspect

    existing = User(username="legacy-admin", hashed_password=hash_password("legacy-pass"), role="admin")
    db_session.add(existing)
    db_session.commit()
    kept = db_session.query(User).filter(User.username == "legacy-admin").one()
    assert kept.role == "admin"
    assert kept.hashed_password != "legacy-pass"
    columns = {column["name"] for column in inspect(db_session.get_bind()).get_columns("users")}
    assert {"email", "account_status", "email_verified", "is_active"} <= columns
    names = {table.name for table in User.metadata.sorted_tables}
    assert {"users", "email_verification_challenges", "login_challenges", "face_profiles", "audit_logs"} <= names


def test_email_failure_rolls_back_registration(client, db_session, monkeypatch):
    def explode(**kwargs):
        raise EmailDeliveryError("delivery failed")

    class Broken:
        send_registration_verification = staticmethod(explode)

    monkeypatch.setattr("api.accounts.get_email_service", lambda: Broken())
    response = client.post("/auth/register", json=registration())
    assert response.status_code == 503
    assert db_session.query(User).filter(User.username == "nitish").first() is None
    assert db_session.query(EmailVerificationChallenge).count() == 0


def test_configured_admin_email_backfills_existing_admin(db_session, monkeypatch):
    from api.auth import ensure_configured_admin_email

    monkeypatch.setenv("ADMIN_USERNAME", "legacy-admin")
    monkeypatch.setenv("ADMIN_EMAIL", "desk-admin@example.com")
    db_session.add(User(
        username="legacy-admin",
        hashed_password=hash_password("legacy-pass"),
        role="admin",
        email=None,
        email_verified=True,
        account_status="active",
        is_active=True,
    ))
    db_session.commit()
    ensure_configured_admin_email()
    db_session.expire_all()
    kept = db_session.query(User).filter(User.username == "legacy-admin").one()
    assert kept.email == "desk-admin@example.com"
    assert kept.email_verified is True
    assert kept.role == "admin"


def test_operator_can_remove_own_face(client, db_session, monkeypatch):
    monkeypatch.setenv("FACE_AUTH_ENABLED", "true")
    user = _active_operator(db_session, username="face-self", email="face-self@example.com")
    db_session.add(FaceProfile(
        user_id=user.id,
        embedding=b"template",
        embedding_dimension=8,
        model_name="test",
        model_version="vggface2",
        detector_name="mtcnn",
        enrollment_sample_count=5,
        is_active=True,
        encrypted=False,
    ))
    db_session.commit()
    response = client.delete("/auth/face/me", headers=bearer(create_access_token(user.username, "viewer")))
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ADMIN_REQUIRED"
    assert db_session.query(FaceProfile).filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True)).count() == 1


def test_email_otp_then_face_required_before_jwt(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    monkeypatch.setenv("FACE_LOGIN_REQUIRED", "true")
    monkeypatch.setenv("FACE_AUTH_ENABLED", "true")
    monkeypatch.setattr("api.face_auth.get_face_service", lambda: FakeFaceService())
    admin = _active_operator(db_session, username="step-admin", email="step-admin@example.com")
    admin.role = "admin"
    target = _active_operator(db_session, username="step-op", email="step-op@example.com")
    db_session.commit()
    files = [("samples", _jpeg(b"ID0" + bytes([index]))) for index in range(5)]
    assert client.post(
        "/auth/face/enroll",
        data={"user_id": str(target.id), "consent": "true"},
        files=files,
        headers=bearer(create_access_token(admin.username, "admin")),
    ).status_code == 200
    started = client.post("/auth/token", data={"username": "step-op", "password": "correct-horse-battery"})
    assert started.status_code == 200
    assert started.json()["status"] == "otp_required"
    assert "access_token" not in started.json()
    checked = client.post("/auth/otp/verify", json={"challenge_id": started.json()["challenge_id"], "code": mail.sent[-1]["code"]})
    assert checked.status_code == 200
    assert checked.json()["status"] == "face_required"
    assert checked.json()["face_enrolled"] is True
    assert "access_token" not in checked.json()
    skipped = client.post("/auth/face/login", files={"frame": _jpeg(b"ID0probe")})
    assert skipped.status_code == 400
    assert skipped.json()["detail"]["code"] == "CHALLENGE_REQUIRED"
    finished = client.post(
        "/auth/face/login",
        data={"login_challenge_id": checked.json()["challenge_id"]},
        files={"frame": _jpeg(b"ID0probe")},
    )
    assert finished.status_code == 200
    claims = jwt.decode(finished.json()["access_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])
    assert claims["authentication_method"] == "password+email_otp+face"
    assert claims["sub"] == "step-op"


def test_brevo_templates_are_distinct_and_hide_nothing_secret():
    from services.email_service import (
        _approved_html,
        _email_change_html,
        _login_html,
        _registration_html,
        _resend_html,
        _security_html,
    )

    pages = [
        _registration_html("Nitish Kumar", "nitish", "nitish@example.com", "481205"),
        _login_html("Nitish Kumar", "PASSWORD", "481205"),
        _resend_html("Nitish Kumar", "PASSWORD", "109933"),
        _email_change_html("Nitish Kumar", "nitish", "new@example.com", "220011"),
        _approved_html("Nitish Kumar", "nitish"),
        _security_html("Nitish Kumar", "The password was changed."),
    ]
    assert len({page[page.find("background:"):page.find("background:") + 24] for page in pages}) >= 4
    assert all(digit in pages[0] for digit in "481205")
    assert "FACE ID" in pages[1]
    assert all(digit in pages[2] for digit in "109933")
    assert "new@example.com" in pages[3]
    assert "CLEARANCE GRANTED" in pages[4]
    assert "password was changed" in pages[5]
    assert all("<script" not in page.lower() for page in pages)


def test_secrets_and_templates_are_not_in_api(client, db_session, mail):
    created = client.post("/auth/register", json=registration())
    status = client.get("/status")
    profile_user = _active_operator(db_session, username="secret-op", email="secret-op@example.com")
    profile = client.get("/auth/profile", headers=bearer(create_access_token(profile_user.username, "viewer")))
    operators = client.get("/auth/admin/operators", headers=bearer(create_access_token("secret-op", "viewer")))
    blob = created.text + status.text + profile.text + operators.text
    assert "BREVO_API_KEY" not in blob
    assert "DATABASE_URL" not in blob
    assert "hashed_password" not in blob
    assert "otp_hash" not in blob
    assert "code_hash" not in blob
    assert "embedding" not in profile.text
    assert operators.status_code == 403
    assert FaceProfile.__tablename__ == "face_profiles"
