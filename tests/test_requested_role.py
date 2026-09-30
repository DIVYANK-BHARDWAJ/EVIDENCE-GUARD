"""First-time role requests stay inactive until an administrator approves them."""

from api.auth import create_access_token, hash_password
from api.face_rate_limit import reset_rate_limits
from api.permissions import ROLE_PERMISSIONS
from common.models import AuditLog, User
from common.roles import PUBLIC_REGISTRATION_ROLES, ROLE_SUMMARIES, UserRole


class FakeMail:
    def __init__(self):
        self.sent = []

    def send_registration_verification(self, **kwargs):
        self.sent.append({"kind": "registration", **kwargs})

    def send_login_otp(self, **kwargs):
        self.sent.append({"kind": "login", **kwargs})

    def send_account_approved(self, **kwargs):
        self.sent.append({"kind": "approved", **kwargs})

    def send_account_rejected(self, **kwargs):
        self.sent.append({"kind": "rejected", **kwargs})

    def send_operator_approval_required(self, **kwargs):
        self.sent.append({"kind": "approval_request", **kwargs})

    def send_account_suspended(self, **kwargs):
        self.sent.append({"kind": "suspended", **kwargs})

    def send_account_deleted(self, **kwargs):
        self.sent.append({"kind": "deleted", **kwargs})


def _mail(monkeypatch):
    box = FakeMail()
    monkeypatch.setattr("api.accounts.get_email_service", lambda: box)
    monkeypatch.setattr("services.email_service.get_email_service", lambda: box)
    monkeypatch.setattr("services.account_security.get_email_service", lambda: box)
    return box


def registration(**overrides):
    body = {
        "full_name": "Nitish Kumar",
        "username": "nitish",
        "email": "nitish@example.com",
        "password": "correct-horse-battery",
        "accept_terms": True,
        "requested_role": "viewer",
    }
    body.update(overrides)
    return body


def _headers(user):
    return {"Authorization": f"Bearer {create_access_token(user.username, user.role)}"}


def _admin(db):
    admin = User(
        username="role-admin",
        email="role-admin@example.com",
        full_name="Administrator",
        hashed_password=hash_password("correct-horse-battery"),
        role="admin",
        account_status="active",
        email_verified=True,
        is_active=True,
    )
    db.add(admin)
    db.commit()
    return admin


def _verify(client, mail, created):
    code = next(item["code"] for item in reversed(mail.sent) if item["kind"] == "registration")
    return client.post(
        "/auth/register/verify-email",
        json={"challenge_id": created["challenge_id"], "code": code},
    )


def test_public_roles_can_be_requested_and_admin_cannot(client, db_session, monkeypatch):
    mail = _mail(monkeypatch)
    for role in ("viewer", "analyst", "investigator"):
        reset_rate_limits()
        created = client.post("/auth/register", json=registration(
            username=role,
            email=f"{role}@example.com",
            requested_role=role,
        ))
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["status"] == "email_verification_required"
        assert body["requested_role"] == role
        assert "access_token" not in body
        assert "code" not in body
        user = db_session.query(User).filter(User.username == role).one()
        assert user.requested_role == role
        assert user.role == "viewer"
        assert user.account_status == "pending_email_verification"
        assert user_has_no_session(client, role)

    reset_rate_limits()
    rejected = client.post("/auth/register", json=registration(username="attacker", email="attacker@example.com", requested_role="admin"))
    assert rejected.status_code == 400
    assert rejected.json()["detail"]["code"] == "INVALID_REQUESTED_ROLE"
    assert db_session.query(User).filter(User.username == "attacker").first() is None

    for bad in ("superadmin", "root", "owner", "auditor"):
        reset_rate_limits()
        response = client.post("/auth/register", json=registration(username=bad, email=f"{bad}@example.com", requested_role=bad))
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "INVALID_REQUESTED_ROLE"

    reset_rate_limits()
    injected = client.post("/auth/register", json=registration(role="admin", requested_role="viewer"))
    assert injected.status_code == 422
    assert db_session.query(User).filter(User.username == "nitish").first() is None
    assert mail.sent


def user_has_no_session(client, username):
    response = client.post("/auth/token", data={"username": username, "password": "correct-horse-battery"})
    return response.status_code == 403 and "access_token" not in response.text


def test_verification_waits_for_admin_and_blocks_login(client, db_session, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    monkeypatch.setenv("ADMIN_EMAIL", "desk@example.com")
    mail = _mail(monkeypatch)
    admin = _admin(db_session)
    created = client.post("/auth/register", json=registration(requested_role="investigator")).json()
    verified = _verify(client, mail, created)
    assert verified.status_code == 200
    assert verified.json()["status"] == "pending_approval"
    assert verified.json()["requested_role"] == "investigator"
    user = db_session.query(User).filter(User.username == "nitish").one()
    assert user.account_status == "pending_approval"
    assert user.role == "viewer"
    assert user.email_verified is True
    login = client.post("/auth/token", data={"username": "nitish", "password": "correct-horse-battery"})
    assert login.status_code == 403
    assert login.json()["detail"]["code"] == "ACCOUNT_PENDING_APPROVAL"
    assert login.json()["detail"]["requested_role"] == "investigator"
    assert "access_token" not in login.text
    assert all(item["kind"] != "login" for item in mail.sent)
    notice = next(item for item in mail.sent if item["kind"] == "approval_request")
    assert notice["to_email"] == admin.email
    assert notice["requested_role"] == "INVESTIGATOR"
    assert "approve" not in notice["review_link"]
    assert f"operator={user.id}" in notice["review_link"]
    listed = client.get("/admin/users", headers=_headers(admin))
    match = next(row for row in listed.json() if row["username"] == "nitish")
    assert match["requested_role"] == "investigator"
    assert match["account_status"] == "pending_approval"


def test_admin_approves_same_role_or_override_and_others_cannot(client, db_session, monkeypatch):
    monkeypatch.setenv("EMAIL_OTP_ENABLED", "true")
    mail = _mail(monkeypatch)
    admin = _admin(db_session)
    outsider = User(
        username="outsider",
        email="outsider@example.com",
        hashed_password=hash_password("correct-horse-battery"),
        role="analyst",
        account_status="active",
        email_verified=True,
        is_active=True,
    )
    db_session.add(outsider)
    db_session.commit()

    for requested, approved in (("viewer", "viewer"), ("analyst", "analyst"), ("investigator", "analyst")):
        created = client.post("/auth/register", json=registration(
            username=requested,
            email=f"{requested}@example.com",
            requested_role=requested,
        )).json()
        assert _verify(client, mail, created).status_code == 200
        user = db_session.query(User).filter(User.username == requested).one()
        denied = client.post(
            f"/admin/users/{user.id}/approve",
            json={"approved_role": approved},
            headers=_headers(outsider),
        )
        assert denied.status_code == 403
        admin_role = client.post(
            f"/admin/users/{user.id}/approve",
            json={"approved_role": "admin"},
            headers=_headers(admin),
        )
        assert admin_role.status_code == 400
        assert admin_role.json()["detail"]["code"] == "INVALID_REQUESTED_ROLE"
        db_session.refresh(user)
        assert user.account_status == "pending_approval"
        ok = client.post(
            f"/admin/users/{user.id}/approve",
            json={"approved_role": approved},
            headers=_headers(admin),
        )
        assert ok.status_code == 200, ok.text
        db_session.refresh(user)
        assert user.account_status == "active"
        assert user.role == approved
        assert user.requested_role == requested
        assert user.approved_by_admin_id == admin.id
        assert user.approved_at is not None
        login = client.post("/auth/token", data={"username": requested, "password": "correct-horse-battery"})
        assert login.status_code == 200
        assert login.json()["status"] == "otp_required"
        assert "access_token" not in login.json()

    overridden = db_session.query(User).filter(User.username == "investigator").one()
    assert overridden.role == "analyst"
    assert overridden.requested_role == "investigator"
    actions = {row.action for row in db_session.query(AuditLog).all()}
    assert {"account_registered", "role_requested", "registration_email_verified", "operator_approval_requested", "operator_approved", "requested_role_overridden"} <= actions


def test_authorization_uses_approved_role_not_requested_role(client, db_session):
    viewer = User(
        username="stored-viewer",
        email="stored-viewer@example.com",
        hashed_password=hash_password("correct-horse-battery"),
        role="viewer",
        requested_role="investigator",
        account_status="active",
        email_verified=True,
        is_active=True,
    )
    analyst = User(
        username="stored-analyst",
        email="stored-analyst@example.com",
        hashed_password=hash_password("correct-horse-battery"),
        role="analyst",
        requested_role="viewer",
        account_status="active",
        email_verified=True,
        is_active=True,
    )
    investigator = User(
        username="stored-investigator",
        email="stored-investigator@example.com",
        hashed_password=hash_password("correct-horse-battery"),
        role="investigator",
        account_status="active",
        email_verified=True,
        is_active=True,
    )
    db_session.add_all([viewer, analyst, investigator])
    db_session.commit()
    assert client.get("/videos", headers=_headers(viewer)).status_code == 403
    assert client.get("/videos", headers=_headers(analyst)).status_code == 200
    assert client.get("/videos", headers=_headers(investigator)).status_code == 200
    assert client.get("/admin/users", headers=_headers(investigator)).status_code == 403
    own = client.patch(
        f"/admin/users/{viewer.id}/role",
        json={"role": "investigator"},
        headers=_headers(viewer),
    )
    assert own.status_code == 403
    db_session.refresh(viewer)
    assert viewer.role == "viewer"
    assert viewer.requested_role == "investigator"
    assert "evidence.upload" not in ROLE_PERMISSIONS["viewer"]
    assert "evidence.upload" in ROLE_PERMISSIONS["analyst"]
    assert "evidence.reindex" in ROLE_PERMISSIONS["investigator"]
    assert "evidence.reindex" not in ROLE_PERMISSIONS["analyst"]
    assert "user.manage" in ROLE_PERMISSIONS["admin"]
    assert UserRole.ADMIN not in PUBLIC_REGISTRATION_ROLES
    assert "upload" in ROLE_SUMMARIES[UserRole.ANALYST].lower()
    assert "reindex" in ROLE_SUMMARIES[UserRole.INVESTIGATOR].lower()


def test_pending_user_cannot_enroll_face(client, db_session, monkeypatch):
    monkeypatch.setattr("api.face_auth.face_auth_enabled", lambda: True)
    pending = User(
        username="face-pending",
        email="face-pending@example.com",
        hashed_password=hash_password("correct-horse-battery"),
        role="viewer",
        requested_role="investigator",
        account_status="pending_approval",
        email_verified=True,
        is_active=True,
    )
    db_session.add(pending)
    db_session.commit()
    response = client.post(
        "/auth/face/enrollment-request",
        data={"consent": "true"},
        files=[("samples", ("face.jpg", b"jpeg", "image/jpeg"))],
        headers=_headers(pending),
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "ACCOUNT_PENDING_APPROVAL"


def test_rejection_is_logged_and_blocks_login(client, db_session, monkeypatch):
    mail = _mail(monkeypatch)
    admin = _admin(db_session)
    created = client.post("/auth/register", json=registration(requested_role="analyst")).json()
    assert _verify(client, mail, created).status_code == 200
    user = db_session.query(User).filter(User.username == "nitish").one()
    rejected = client.post(
        f"/admin/users/{user.id}/reject",
        json={"reason": "Unable to verify operator request"},
        headers=_headers(admin),
    )
    assert rejected.status_code == 200
    db_session.refresh(user)
    assert user.account_status == "rejected"
    assert user.role == "viewer"
    login = client.post("/auth/token", data={"username": "nitish", "password": "correct-horse-battery"})
    assert login.status_code == 403
    assert login.json()["detail"]["code"] == "ACCOUNT_REJECTED"
    assert any(row.action == "operator_rejected" for row in db_session.query(AuditLog).all())
    note = next(item for item in mail.sent if item["kind"] == "rejected")
    assert "Unable to verify operator request" in note["reason"]
    assert "hashed_password" not in str(note)


def test_deleted_account_reregisters_with_a_new_requested_role(client, db_session, monkeypatch):
    mail = _mail(monkeypatch)
    admin = _admin(db_session)
    former = User(
        username="former",
        email="former@example.com",
        hashed_password=hash_password("correct-horse-battery"),
        role="investigator",
        requested_role="investigator",
        account_status="active",
        email_verified=True,
        is_active=True,
        full_name="Nitish Kumar",
    )
    db_session.add(former)
    db_session.commit()
    old_id = former.id
    assert client.post(f"/admin/users/{former.id}/suspend", headers=_headers(admin)).status_code == 200
    deleted = client.request(
        "DELETE",
        f"/admin/users/{former.id}",
        headers=_headers(admin),
        json={"confirmation": "DELETE former"},
    )
    assert deleted.status_code == 200, deleted.text
    spacer = User(
        username="spacer-after-delete",
        email="spacer-after-delete@example.com",
        hashed_password=hash_password("correct-horse-battery"),
        role="viewer",
        account_status="active",
        email_verified=True,
        is_active=True,
    )
    db_session.add(spacer)
    db_session.commit()
    created = client.post("/auth/register", json=registration(
        username="former",
        email="former@example.com",
        requested_role="analyst",
    ))
    assert created.status_code == 200, created.text
    verified = _verify(client, mail, created.json())
    assert verified.json()["status"] == "pending_approval"
    assert verified.json()["requested_role"] == "analyst"
    fresh = db_session.query(User).filter(User.username == "former").one()
    assert fresh.id != old_id
    assert fresh.role == "viewer"
    assert fresh.requested_role == "analyst"
    assert fresh.account_status == "pending_approval"


def test_signup_screen_does_not_offer_admin():
    page = open("static/index.html", encoding="utf-8").read()
    start = page.index('id="signupForm"')
    end = page.index('id="verifyEmailForm"')
    signup = page[start:end]
    assert 'data-role="viewer"' in signup
    assert 'data-role="analyst"' in signup
    assert 'data-role="investigator"' in signup
    assert 'data-role="admin"' not in signup
    assert "administrator approval" in signup.lower()
