"""Suspend, permanently delete, and re-register an operator without restoring the old identity."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from api.auth import create_access_token, hash_password
from common.models import (
    AuditLog,
    Camera,
    DeletedAccountTombstone,
    EmailVerificationChallenge,
    FaceEnrollmentRequest,
    FaceEnrollmentSample,
    FaceProfile,
    LoginChallenge,
    User,
    UserCameraAccess,
    Video,
)
from services.account_deletion import identifier_fingerprint


class FakeMail:
    def __init__(self):
        self.sent = []

    def send_account_suspended(self, **kwargs):
        self.sent.append({"kind": "suspended", **kwargs})

    def send_account_deleted(self, **kwargs):
        self.sent.append({"kind": "deleted", **kwargs})

    def send_registration_verification(self, **kwargs):
        self.sent.append({"kind": "registration", **kwargs})

    def send_login_otp(self, **kwargs):
        self.sent.append({"kind": "login", **kwargs})

    def send_account_approved(self, **kwargs):
        self.sent.append({"kind": "approved", **kwargs})


@pytest.fixture
def mail(monkeypatch):
    box = FakeMail()
    monkeypatch.setattr("api.accounts.get_email_service", lambda: box)
    monkeypatch.setattr("services.email_service.get_email_service", lambda: box)
    monkeypatch.setattr("services.account_security.get_email_service", lambda: box)
    return box


def _user(db, username, role="investigator", status="active", email=None):
    user = User(
        username=username,
        hashed_password=hash_password("correct-horse-battery"),
        role=role,
        account_status=status,
        email=email or f"{username}@example.com",
        email_verified=True,
        is_active=True,
        full_name="Nitish Kumar",
    )
    db.add(user)
    db.commit()
    return user


def _headers(user):
    return {"Authorization": f"Bearer {create_access_token(user.username, user.role)}"}


def _suspend(client, admin, user):
    return client.post(f"/admin/users/{user.id}/suspend", headers=_headers(admin))


def test_admin_suspends_and_access_stops(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    admin = _user(db_session, "life-admin", role="admin", email="life-admin@example.com")
    target = _user(db_session, "nitish", role="investigator")
    token = create_access_token(target.username, target.role)
    outsider = _user(db_session, "life-viewer", role="viewer")
    assert client.post(f"/admin/users/{target.id}/suspend", headers=_headers(outsider)).status_code == 403
    suspended = _suspend(client, admin, target)
    assert suspended.status_code == 200
    assert suspended.json()["account_status"] == "suspended"
    db_session.expire_all()
    stored = db_session.query(User).filter(User.username == "nitish").one()
    assert stored.suspended_at is not None
    assert stored.suspended_by_admin_id == admin.id
    password = client.post("/auth/token", data={"username": "nitish", "password": "correct-horse-battery"})
    assert password.status_code == 403
    assert password.json()["detail"]["code"] == "ACCOUNT_SUSPENDED"
    assert all(item["kind"] != "login" for item in mail.sent)
    assert mail.sent[-1]["kind"] == "suspended"
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 403
    assert me.json()["detail"]["code"] == "ACCOUNT_SUSPENDED"
    assert db_session.query(AuditLog).filter(AuditLog.action == "account_suspended").count() == 1
    again = _suspend(client, admin, target)
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "ACCOUNT_ALREADY_SUSPENDED"


def test_reactivation_restores_login(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "false")
    admin = _user(db_session, "react-admin", role="admin")
    target = _user(db_session, "react-op")
    _suspend(client, admin, target)
    restored = client.post(f"/admin/users/{target.id}/reactivate", headers=_headers(admin))
    assert restored.status_code == 200
    login = client.post("/auth/token", data={"username": "react-op", "password": "correct-horse-battery"})
    assert login.status_code == 200
    assert "access_token" in login.json()
    assert db_session.query(AuditLog).filter(AuditLog.action == "account_reactivated").count() == 1


def test_only_suspended_account_can_be_deleted(client, db_session, mail, tmp_path):
    admin = _user(db_session, "del-admin", role="admin", email="del-admin@example.com")
    target = _user(db_session, "nitish-del", role="investigator", email="nitish-del@example.com")
    profile = FaceProfile(
        user_id=target.id,
        embedding=b"not-a-real-template",
        embedding_dimension=8,
        model_name="test",
        model_version="v1",
        detector_name="test",
        enrollment_sample_count=5,
        is_active=True,
    )
    db_session.add(profile)
    request = FaceEnrollmentRequest(
        request_id="FG-FACE-lifecycle",
        user_id=target.id,
        status="pending",
        expires_at=datetime.utcnow() + timedelta(hours=1),
        consent_confirmed=True,
        sample_count=1,
        embedding=b"temporary-template",
    )
    db_session.add(request)
    db_session.flush()
    sample_path = tmp_path / "face.jpg"
    sample_path.write_bytes(b"jpeg-bytes")
    db_session.add(FaceEnrollmentSample(request_pk=request.id, sample_index=0, storage_path=str(sample_path), checksum="abc"))
    db_session.add(LoginChallenge(
        challenge_id="login-life",
        user_id=target.id,
        otp_hash="hash",
        authentication_method="password",
        expires_at=datetime.utcnow() + timedelta(minutes=5),
    ))
    db_session.add(EmailVerificationChallenge(
        challenge_id="verify-life",
        user_id=target.id,
        code_hash="hash",
        expires_at=datetime.utcnow() + timedelta(minutes=5),
    ))
    camera = Camera(camera_id="gate-cam", name="Gate")
    db_session.add(camera)
    db_session.flush()
    db_session.add(UserCameraAccess(user_id=target.id, camera_id=camera.id, permission="view"))
    video = Video(id="video-kept", filename="kept.mp4", camera_id="gate-cam", uploaded_by="nitish-del")
    db_session.add(video)
    db_session.commit()
    historical_id = target.id

    active_delete = client.request(
        "DELETE",
        f"/admin/users/{target.id}",
        headers=_headers(admin),
        json={"confirmation": "DELETE nitish-del"},
    )
    assert active_delete.status_code == 409
    assert active_delete.json()["detail"]["code"] == "ACCOUNT_MUST_BE_SUSPENDED_FIRST"
    _suspend(client, admin, target)
    bad = client.request(
        "DELETE",
        f"/admin/users/{target.id}",
        headers=_headers(admin),
        json={"confirmation": "delete nitish-del"},
    )
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "DELETE_CONFIRMATION_INVALID"
    viewer = _user(db_session, "del-viewer", role="viewer")
    assert client.request(
        "DELETE",
        f"/admin/users/{target.id}",
        headers=_headers(viewer),
        json={"confirmation": "DELETE nitish-del"},
    ).status_code == 403
    removed = client.request(
        "DELETE",
        f"/admin/users/{target.id}",
        headers=_headers(admin),
        json={"confirmation": "DELETE nitish-del"},
    )
    assert removed.status_code == 200
    db_session.expire_all()
    assert db_session.query(User).filter(User.username == "nitish-del").count() == 0
    assert db_session.query(FaceProfile).filter(FaceProfile.user_id == historical_id).count() == 0
    assert db_session.query(FaceEnrollmentRequest).filter(FaceEnrollmentRequest.user_id == historical_id).count() == 0
    assert db_session.query(FaceEnrollmentSample).count() == 0
    assert not Path(sample_path).exists()
    assert db_session.query(LoginChallenge).filter(LoginChallenge.user_id == historical_id).count() == 0
    assert db_session.query(EmailVerificationChallenge).filter(EmailVerificationChallenge.user_id == historical_id).count() == 0
    assert db_session.query(UserCameraAccess).filter(UserCameraAccess.user_id == historical_id).count() == 0
    assert db_session.query(Video).filter(Video.id == "video-kept").count() == 1
    assert db_session.query(Camera).filter(Camera.camera_id == "gate-cam").count() == 1
    assert db_session.query(AuditLog).filter(AuditLog.action == "account_permanently_deleted").count() == 1
    tombstone = db_session.query(DeletedAccountTombstone).one()
    assert tombstone.username_fingerprint == identifier_fingerprint("username", "nitish-del")
    assert "nitish-del@example.com" not in (tombstone.email_fingerprint or "")
    assert tombstone.email_fingerprint != "nitish-del@example.com"
    assert not hasattr(tombstone, "hashed_password") or "hashed_password" not in tombstone.__dict__
    stale = client.get("/auth/me", headers={"Authorization": f"Bearer {create_access_token('nitish-del', 'investigator')}"})
    assert stale.status_code == 401
    assert stale.json()["detail"]["code"] == "ACCOUNT_NOT_FOUND"


def test_deleted_login_sends_no_otp_and_new_account_is_fresh(client, db_session, mail, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    monkeypatch.setenv("REQUIRE_ADMIN_ACCOUNT_APPROVAL", "true")
    admin = _user(db_session, "fresh-admin", role="admin", email="fresh-admin@example.com")
    target = _user(db_session, "former", role="investigator", email="former@example.com")
    _suspend(client, admin, target)
    assert client.request(
        "DELETE",
        f"/admin/users/{target.id}",
        headers=_headers(admin),
        json={"confirmation": "DELETE former"},
    ).status_code == 200
    before = len(mail.sent)
    by_name = client.post("/auth/token", data={"username": "former", "password": "whatever"})
    by_email = client.post("/auth/token", data={"username": "former@example.com", "password": "whatever"})
    assert by_name.json()["detail"]["code"] == "ACCOUNT_DELETED"
    assert by_email.json()["detail"]["code"] == "ACCOUNT_DELETED"
    assert all(item["kind"] != "login" for item in mail.sent[before:])
    assert "DeletedAccountTombstone" not in Path("api/face_auth.py").read_text(encoding="utf-8")
    _user(db_session, "spacer-after-delete", role="viewer", email="spacer-after-delete@example.com")
    registered = client.post("/auth/register", json={
        "full_name": "Nitish Kumar",
        "username": "former",
        "email": "former@example.com",
        "password": "correct-horse-battery",
        "accept_terms": True,
    })
    assert registered.status_code == 200
    code = next(item["code"] for item in mail.sent if item["kind"] == "registration")
    verified = client.post("/auth/register/verify-email", json={
        "challenge_id": registered.json()["challenge_id"],
        "code": code,
    })
    assert verified.json()["status"] == "pending_approval"
    created = db_session.query(User).filter(User.username == "former").one()
    assert created.id != target.id
    assert created.role == "viewer"
    assert db_session.query(FaceProfile).filter(FaceProfile.user_id == created.id).count() == 0
    assert db_session.query(UserCameraAccess).filter(UserCameraAccess.user_id == created.id).count() == 0
    assert db_session.query(AuditLog).filter(AuditLog.action == "new_account_registered_after_deletion").count() == 1
    approved = client.post(f"/admin/users/{created.id}/approve", headers=_headers(admin))
    assert approved.status_code == 200
    active_login = client.post("/auth/token", data={"username": "former", "password": "correct-horse-battery"})
    assert active_login.status_code == 200
    assert active_login.json()["status"] == "otp_required"


def test_last_admin_cannot_be_suspended_or_deleted(client, db_session, mail):
    admin = _user(db_session, "only-admin", role="admin")
    other = _user(db_session, "other-op", role="viewer")
    db_session.query(User).filter(User.role == "admin", User.id != admin.id).update({User.role: "viewer"}, synchronize_session=False)
    db_session.commit()
    denied = client.post(f"/admin/users/{admin.id}/suspend", headers=_headers(other))
    assert denied.status_code == 403
    self_suspend = client.post(f"/admin/users/{admin.id}/suspend", headers=_headers(admin))
    assert self_suspend.status_code == 400


def test_biometric_cleanup_failure_keeps_the_account(client, db_session, mail, tmp_path, monkeypatch):
    admin = _user(db_session, "clean-admin", role="admin")
    target = _user(db_session, "clean-op")
    request = FaceEnrollmentRequest(
        request_id="FG-FACE-cleanup",
        user_id=target.id,
        status="pending",
        expires_at=datetime.utcnow() + timedelta(hours=1),
        consent_confirmed=True,
        sample_count=1,
    )
    db_session.add(request)
    db_session.flush()
    sample_path = tmp_path / "stuck.jpg"
    sample_path.write_bytes(b"jpeg")
    db_session.add(FaceEnrollmentSample(request_pk=request.id, sample_index=0, storage_path=str(sample_path), checksum="abc"))
    db_session.commit()
    _suspend(client, admin, target)

    def _fail(path):
        raise OSError("locked")

    monkeypatch.setattr("services.account_deletion.os.remove", _fail)
    response = client.request(
        "DELETE",
        f"/admin/users/{target.id}",
        headers=_headers(admin),
        json={"confirmation": "DELETE clean-op"},
    )
    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "BIOMETRIC_CLEANUP_FAILED"
    assert db_session.query(User).filter(User.username == "clean-op").count() == 1
