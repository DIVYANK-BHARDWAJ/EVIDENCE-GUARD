from datetime import datetime, timedelta, timezone

import jwt
import pytest

from api.auth import (
    JWT_ALGORITHM,
    JWT_SECRET,
    create_access_token,
    hash_password,
    verify_password,
)
from common.models import AuditLog, User


def seed_user(db_session, username, password="password", role="viewer"):
    user = User(username=username, hashed_password=hash_password(password), role=role)
    db_session.add(user)
    db_session.commit()
    return user


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_login_valid_credentials_returns_working_token(client, db_session):
    seed_user(db_session, "login-ok", password="s3cret", role="investigator")

    response = client.post("/auth/token", data={"username": "login-ok", "password": "s3cret"})
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["role"] == "investigator"

    me = client.get("/auth/me", headers=bearer(body["access_token"]))
    assert me.status_code == 200
    assert me.json() == {"username": "login-ok", "role": "investigator"}

    # Login writes an audit trail entry
    audit = db_session.query(AuditLog).filter(AuditLog.username == "login-ok").all()
    assert any(entry.action == "login" for entry in audit)


def test_login_wrong_password_401(client, db_session):
    seed_user(db_session, "login-wrong-pass", password="right")
    response = client.post("/auth/token", data={"username": "login-wrong-pass", "password": "wrong"})
    assert response.status_code == 401


def test_login_user_without_password_hash_401(client, db_session, monkeypatch):
    user = seed_user(db_session, "no-hash-user")
    user.hashed_password = None
    monkeypatch.setattr("services.account_security.find_login_user", lambda db, identifier: user)
    response = client.post("/auth/token", data={"username": "no-hash-user", "password": "anything"})
    assert response.status_code == 401


def test_verify_password_malformed_hash_returns_false():
    assert verify_password("anything", "not-a-salted-hash") is False
    assert verify_password("password", None) is False
    assert verify_password("password", hash_password("password")) is True
    assert verify_password("other", hash_password("password")) is False


def test_malformed_token_401(client):
    response = client.get("/auth/me", headers=bearer("garbage.not.jwt"))
    assert response.status_code == 401


def test_expired_token_401(client, db_session):
    seed_user(db_session, "expired-user")
    expired = jwt.encode(
        {"sub": "expired-user", "role": "viewer", "exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )
    response = client.get("/auth/me", headers=bearer(expired))
    assert response.status_code == 401


def test_token_missing_sub_401(client):
    no_sub = jwt.encode(
        {"role": "admin", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )
    response = client.get("/auth/me", headers=bearer(no_sub))
    assert response.status_code == 401


def test_token_for_deleted_user_401(client):
    ghost = create_access_token("deleted-user", "admin")
    response = client.get("/auth/me", headers=bearer(ghost))
    assert response.status_code == 401


def test_admin_creates_user_then_new_user_can_login(client, db_session):
    seed_user(db_session, "admin-creator", password="adminpass", role="admin")
    token = create_access_token("admin-creator", "admin")

    response = client.post(
        "/auth/users",
        json={"username": "fresh-viewer", "password": "viewerpass", "role": "viewer"},
        headers=bearer(token),
    )
    assert response.status_code == 201
    assert response.json() == {"username": "fresh-viewer", "role": "viewer"}

    login = client.post("/auth/token", data={"username": "fresh-viewer", "password": "viewerpass"})
    assert login.status_code == 200


def test_non_admin_cannot_create_user_403(client, db_session):
    seed_user(db_session, "plain-viewer", role="viewer")
    token = create_access_token("plain-viewer", "viewer")
    response = client.post(
        "/auth/users",
        json={"username": "should-not-exist", "password": "x", "role": "viewer"},
        headers=bearer(token),
    )
    assert response.status_code == 403
    assert db_session.query(User).filter(User.username == "should-not-exist").first() is None


def test_create_user_invalid_role_400(client, db_session):
    seed_user(db_session, "admin-badrole", role="admin")
    token = create_access_token("admin-badrole", "admin")
    response = client.post(
        "/auth/users",
        json={"username": "x-invalid-role", "password": "x", "role": "superuser"},
        headers=bearer(token),
    )
    assert response.status_code == 400


def test_create_duplicate_user_409(client, db_session):
    seed_user(db_session, "admin-dup", role="admin")
    seed_user(db_session, "already-taken")
    token = create_access_token("admin-dup", "admin")
    response = client.post(
        "/auth/users",
        json={"username": "already-taken", "password": "x", "role": "viewer"},
        headers=bearer(token),
    )
    assert response.status_code == 409


def test_list_users_as_admin(client, db_session):
    seed_user(db_session, "admin-list", role="admin")
    seed_user(db_session, "viewer-list", role="viewer")
    token = create_access_token("admin-list", "admin")

    response = client.get("/auth/users", headers=bearer(token))
    assert response.status_code == 200
    users = response.json()
    assert len(users) >= 2
    usernames = [u["username"] for u in users]
    assert "admin-list" in usernames
    assert "viewer-list" in usernames


def test_list_users_as_viewer_403(client, db_session):
    seed_user(db_session, "viewer-try-list", role="viewer")
    token = create_access_token("viewer-try-list", "viewer")

    response = client.get("/auth/users", headers=bearer(token))
    assert response.status_code == 403


def test_list_audit_as_admin(client, db_session):
    seed_user(db_session, "admin-audit", role="admin")
    token = create_access_token("admin-audit", "admin")
    
    db_session.add(AuditLog(username="admin-audit", action="test", detail="check"))
    db_session.commit()

    response = client.get("/auth/audit", headers=bearer(token))
    assert response.status_code == 200
    logs = response.json()
    assert len(logs) >= 1
    assert logs[0]["username"] == "admin-audit"


def test_list_audit_as_viewer_403(client, db_session):
    seed_user(db_session, "viewer-try-audit", role="viewer")
    token = create_access_token("viewer-try-audit", "viewer")

    response = client.get("/auth/audit", headers=bearer(token))
    assert response.status_code == 403


def test_status_endpoint(client):
    response = client.get("/status")
    assert response.status_code == 200
    body = response.json()
    assert "postgres" in body
    assert "qdrant" in body
    assert "redis" in body
    assert "degraded" in body

