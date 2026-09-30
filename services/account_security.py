"""Operator registration checks, one-time codes, and login challenges."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy.orm import Session

from common.models import EmailVerificationChallenge, LoginChallenge, User
from services.email_service import EmailDeliveryError, get_email_service

USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
WEAK_PASSWORDS = {"password123", "1234567890", "qwertyuiop", "evidenceguard"}


def email_otp_enabled() -> bool:
    flag = os.getenv("EMAIL_OTP_ENABLED")
    if flag is None or not flag.strip():
        return bool(os.getenv("BREVO_API_KEY", "").strip())
    return flag.strip().lower() in {"1", "true", "yes", "on"}


def face_step_required() -> bool:
    flag = os.getenv("FACE_LOGIN_REQUIRED")
    if flag is None or not flag.strip():
        return False
    return flag.strip().lower() in {"1", "true", "yes", "on"}


def approval_required() -> bool:
    return os.getenv("REQUIRE_ADMIN_ACCOUNT_APPROVAL", "false").strip().lower() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def normalize_email(value: str) -> str:
    return value.strip().lower()


def normalize_username(value: str) -> str:
    return value.strip()


def validate_new_account(full_name: str, username: str, email: str, password: str, accept_terms: bool) -> None:
    if not accept_terms:
        raise HTTPException(status_code=400, detail={"code": "TERMS_REQUIRED", "message": "Authorized-use confirmation is required"})
    if not full_name.strip() or len(full_name.strip()) > 80:
        raise HTTPException(status_code=400, detail={"code": "INVALID_NAME", "message": "Enter the operator's name"})
    if any(ord(char) < 32 for char in username):
        raise HTTPException(status_code=400, detail={"code": "INVALID_USERNAME", "message": "Username contains unsupported characters"})
    if not USERNAME_RE.match(username):
        raise HTTPException(status_code=400, detail={"code": "INVALID_USERNAME", "message": "Username must be 3-32 letters, numbers, underscores, or hyphens"})
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise HTTPException(status_code=400, detail={"code": "INVALID_EMAIL", "message": "Enter a valid email address"})
    if len(password) < 10 or len(password) > 128:
        raise HTTPException(status_code=400, detail={"code": "WEAK_PASSWORD", "message": "Password must be 10 to 128 characters"})
    if password.lower() in WEAK_PASSWORDS:
        raise HTTPException(status_code=400, detail={"code": "WEAK_PASSWORD", "message": "Choose a less common password"})


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    if len(local) <= 2:
        hidden = local[:1] + "***"
    else:
        hidden = local[0] + "***" + local[-1]
    return f"{hidden}@{domain}"


def hash_code(code: str) -> str:
    secret = os.getenv("EMAIL_OTP_HASH_SECRET") or os.getenv("JWT_SECRET") or "dev-secret-change-me"
    return hmac.new(secret.encode(), code.encode(), hashlib.sha256).hexdigest()


def generate_code() -> str:
    length = min(max(_int_env("EMAIL_OTP_LENGTH", 6), 6), 8)
    upper = 10 ** length
    return f"{secrets.randbelow(upper):0{length}d}"


def new_challenge_id() -> str:
    return secrets.token_urlsafe(24)


def find_login_user(db: Session, identifier: str) -> User | None:
    cleaned = identifier.strip()
    if not cleaned:
        return None
    user = db.query(User).filter(User.username == cleaned).first()
    if user is not None:
        return user
    lowered = cleaned.lower()
    user = db.query(User).filter(User.email == lowered).first()
    if user is not None:
        return user
    return db.query(User).filter(User.username.ilike(cleaned)).first()


def account_block_code(user: User) -> str | None:
    if user.is_active is False or user.account_status == "disabled":
        return "ACCOUNT_DISABLED"
    if user.account_status == "suspended":
        return "ACCOUNT_SUSPENDED"
    if not user.email_verified or user.account_status == "pending_email_verification":
        return "EMAIL_NOT_VERIFIED"
    if user.account_status == "pending_approval":
        return "ACCOUNT_PENDING_APPROVAL"
    if user.account_status == "rejected":
        return "ACCOUNT_REJECTED"
    if user.account_status != "active":
        return "ACCOUNT_DISABLED"
    return None


def block_detail(user: User, code: str) -> dict:
    detail = {"code": code, "message": block_message(code)}
    if code == "ACCOUNT_PENDING_APPROVAL" and getattr(user, "requested_role", None):
        detail["requested_role"] = user.requested_role
    return detail


def block_message(code: str) -> str:
    return {
        "EMAIL_NOT_VERIFIED": "Verify this operator email before signing in.",
        "ACCOUNT_PENDING_APPROVAL": "An administrator must approve this operator before sign-in.",
        "ACCOUNT_REJECTED": "An administrator did not approve this operator request.",
        "ACCOUNT_SUSPENDED": "This operator account has been suspended by an administrator. Contact an EvidenceGuard administrator.",
        "ACCOUNT_DELETED": "This operator account was permanently removed. Create a new account to regain access.",
        "ACCOUNT_DISABLED": "This operator account is disabled.",
    }.get(code, "This operator account cannot sign in.")


def ready_face_challenge(db: Session, challenge_id: str) -> tuple[LoginChallenge, User]:
    """Return a login challenge whose email code already succeeded and whose face step is still open."""
    row = db.query(LoginChallenge).filter(LoginChallenge.challenge_id == challenge_id).first()
    if row is None or row.used or row.verified_at is None:
        raise HTTPException(
            status_code=400,
            detail={"code": "CHALLENGE_REQUIRED", "message": "Complete the email code before Face ID."},
        )
    if row.expires_at < datetime.utcnow():
        raise HTTPException(
            status_code=400,
            detail={"code": "EXPIRED_CODE", "message": "That login step has expired. Start again."},
        )
    user = db.query(User).filter(User.id == row.user_id).first()
    blocked = account_block_code(user) if user is not None else "ACCOUNT_DISABLED"
    if user is None or blocked:
        raise HTTPException(
            status_code=403,
            detail={"code": blocked or "ACCOUNT_DISABLED", "message": block_message(blocked or "ACCOUNT_DISABLED")},
        )
    return row, user


def start_login_challenge(db: Session, user: User, method: str) -> dict:
    if not user.email:
        raise HTTPException(status_code=400, detail={"code": "EMAIL_REQUIRED", "message": "This operator has no email address for a login code."})
    code = generate_code()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    expires = now + timedelta(seconds=_int_env("EMAIL_OTP_EXPIRY_SECONDS", 300))
    challenge = LoginChallenge(
        challenge_id=new_challenge_id(),
        user_id=user.id,
        otp_hash=hash_code(code),
        authentication_method=method,
        created_at=now,
        expires_at=expires,
        attempt_count=0,
        resend_count=0,
        last_sent_at=now,
        used=False,
    )
    db.add(challenge)
    db.flush()
    try:
        get_email_service().send_login_otp(
            to_email=user.email,
            full_name=user.full_name or user.username,
            method=method,
            code=code,
        )
    except EmailDeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail={"code": "EMAIL_DELIVERY_FAILED", "message": "The login code could not be sent."}) from exc
    db.commit()
    from api.auth import log_action

    log_action(db, user.username, "login_otp_sent", f"authentication_method={method}")
    if method == "face":
        log_action(db, user.username, "face_login_primary_success", "authentication_method=face")
    else:
        log_action(db, user.username, "password_login_primary_success", "authentication_method=password")
    return {
        "status": "otp_required",
        "challenge_id": challenge.challenge_id,
        "email": mask_email(user.email),
        "expires_in": _int_env("EMAIL_OTP_EXPIRY_SECONDS", 300),
        "authentication_method": method,
    }


def issue_session(db: Session, user: User, method: str) -> dict:
    from api.auth import create_access_token, log_action

    user.last_login_at = datetime.utcnow()
    user.failed_login_attempts = 0
    db.commit()
    log_action(db, user.username, "login_success", f"authentication_method={method}")
    token = create_access_token(user.username, user.role, method=method)
    return {
        "access_token": token,
        "token_type": "bearer",
        "username": user.username,
        "role": user.role,
        "authentication_method": method,
    }
