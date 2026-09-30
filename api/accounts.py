"""Operator registration, email verification, login OTP, profile, and admin account controls."""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from api.auth import get_current_user, get_db, hash_password, log_action, require_admin, verify_password
from common.roles import normalize_requested_role, public_role_or_none
from api.face_rate_limit import allow
from common.models import EmailVerificationChallenge, FaceEnrollmentRequest, FaceEnrollmentSample, FaceProfile, LoginChallenge, User
from services.account_security import (
    account_block_code,
    generate_code,
    hash_code,
    issue_session,
    mask_email,
    new_challenge_id,
    normalize_email,
    normalize_username,
    validate_new_account,
)
from services.account_security import _int_env
from services.email_service import EmailDeliveryError, get_email_service

router = APIRouter(tags=["accounts"])


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: str
    username: str
    email: str
    password: str
    accept_terms: bool = False
    requested_role: str = "viewer"


class CodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge_id: str
    code: str


class ChallengeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge_id: str


class RoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str
    confirm: bool = False


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved_role: str | None = None


class RejectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = ""


class EmailChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str
    new_password: str


def _client(request: Request) -> str:
    if request.client is None or not request.client.host:
        return "unknown"
    return request.client.host


def _rate(request: Request, name: str, limit: int, window: int) -> None:
    if not allow(f"{name}:{_client(request)}", limit=limit, window_seconds=window):
        raise HTTPException(status_code=429, detail={"code": "TOO_MANY_ATTEMPTS", "message": "Too many attempts. Wait a moment and try again."})


@router.post("/auth/register")
def register(body: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    _rate(request, "register", 5, 3600)
    username = normalize_username(body.username)
    email = normalize_email(body.email)
    requested_role = normalize_requested_role(body.requested_role)
    validate_new_account(body.full_name, username, email, body.password, body.accept_terms)
    if db.query(User).filter(User.username == username).first():
        raise HTTPException(status_code=409, detail={"code": "USERNAME_ALREADY_EXISTS", "message": "That username is already registered"})
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail={"code": "EMAIL_ALREADY_REGISTERED", "message": "That email is already registered"})

    now = datetime.utcnow()
    user = User(
        username=username,
        email=email,
        full_name=body.full_name.strip(),
        hashed_password=hash_password(body.password),
        role="viewer",
        requested_role=requested_role,
        account_status="pending_email_verification",
        email_verified=False,
        is_active=True,
        created_at=now,
        updated_at=now,
        failed_login_attempts=0,
    )
    db.add(user)
    db.flush()
    code = generate_code()
    challenge = EmailVerificationChallenge(
        challenge_id=new_challenge_id(),
        user_id=user.id,
        code_hash=hash_code(code),
        created_at=now,
        expires_at=now + timedelta(seconds=_int_env("EMAIL_VERIFICATION_EXPIRY_SECONDS", 600)),
        attempt_count=0,
        resend_count=0,
        last_sent_at=now,
        used=False,
    )
    db.add(challenge)
    db.flush()
    try:
        get_email_service().send_registration_verification(
            to_email=email,
            full_name=user.full_name,
            username=username,
            code=code,
        )
    except EmailDeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail={"code": "EMAIL_DELIVERY_FAILED", "message": "The verification email could not be sent."}) from exc
    from services.account_deletion import mark_tombstones_superseded

    replaced_deleted_account = mark_tombstones_superseded(db, username, email)
    db.commit()
    log_action(db, username, "account_registered", f"requested_role={requested_role}")
    log_action(db, username, "role_requested", f"requested_role={requested_role}")
    if replaced_deleted_account:
        log_action(db, username, "new_account_registered_after_deletion", f"requested_role={requested_role}")
    log_action(db, username, "registration_verification_sent", "")
    return {
        "status": "email_verification_required",
        "requested_role": requested_role,
        "challenge_id": challenge.challenge_id,
        "email": mask_email(email),
        "expires_in": _int_env("EMAIL_VERIFICATION_EXPIRY_SECONDS", 600),
    }


def _accepted(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@router.post("/auth/register/with-face")
async def register_with_face(
    request: Request,
    full_name: str = Form(...),
    username: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    accept_terms: str = Form(...),
    consent: str = Form(...),
    requested_role: str = Form("viewer"),
    samples: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    """Create a viewer account and a pending face review from the signup camera."""
    _rate(request, "register", 5, 3600)
    username = normalize_username(username)
    email = normalize_email(email)
    requested_role = normalize_requested_role(requested_role)
    validate_new_account(full_name, username, email, password, _accepted(accept_terms))
    if not _accepted(consent):
        raise HTTPException(status_code=400, detail={"code": "CONSENT_REQUIRED", "message": "Face capture requires explicit consent."})
    if db.query(User).filter(User.username == username).first():
        raise HTTPException(status_code=409, detail={"code": "USERNAME_ALREADY_EXISTS", "message": "That username is already registered"})
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail={"code": "EMAIL_ALREADY_REGISTERED", "message": "That email is already registered"})

    now = datetime.utcnow()
    user = User(
        username=username,
        email=email,
        full_name=full_name.strip(),
        hashed_password=hash_password(password),
        role="viewer",
        requested_role=requested_role,
        account_status="pending_email_verification",
        email_verified=False,
        is_active=True,
        created_at=now,
        updated_at=now,
        failed_login_attempts=0,
    )
    db.add(user)
    db.flush()
    code = generate_code()
    challenge = EmailVerificationChallenge(
        challenge_id=new_challenge_id(),
        user_id=user.id,
        code_hash=hash_code(code),
        created_at=now,
        expires_at=now + timedelta(seconds=_int_env("EMAIL_VERIFICATION_EXPIRY_SECONDS", 600)),
        attempt_count=0,
        resend_count=0,
        last_sent_at=now,
        used=False,
    )
    db.add(challenge)
    db.flush()
    from api.face_requests import _notify_admins, stage_pending_enrollment
    from services.face_enrollment import purge_request_files

    face_row = None
    try:
        face_row = await stage_pending_enrollment(db, user, samples)
        get_email_service().send_registration_verification(
            to_email=email,
            full_name=user.full_name,
            username=username,
            code=code,
        )
    except EmailDeliveryError as exc:
        if face_row is not None:
            stored = db.query(FaceEnrollmentSample).filter(FaceEnrollmentSample.request_pk == face_row.id).all()
            purge_request_files(stored)
        db.rollback()
        raise HTTPException(status_code=503, detail={"code": "EMAIL_DELIVERY_FAILED", "message": "The verification email could not be sent."}) from exc
    except HTTPException:
        if face_row is not None:
            stored = db.query(FaceEnrollmentSample).filter(FaceEnrollmentSample.request_pk == face_row.id).all()
            purge_request_files(stored)
        raise
    from services.account_deletion import mark_tombstones_superseded

    replaced_deleted_account = mark_tombstones_superseded(db, username, email)
    db.commit()
    log_action(db, username, "account_registered", f"requested_role={requested_role} face_capture=pending")
    log_action(db, username, "role_requested", f"requested_role={requested_role}")
    if replaced_deleted_account:
        log_action(db, username, "new_account_registered_after_deletion", f"requested_role={requested_role}")
    log_action(db, username, "registration_verification_sent", "")
    log_action(db, username, "face_enrollment_requested", face_row.request_id)
    _notify_admins(db, user, face_row)
    return {
        "status": "email_verification_required",
        "challenge_id": challenge.challenge_id,
        "email": mask_email(email),
        "requested_role": requested_role,
        "expires_in": _int_env("EMAIL_VERIFICATION_EXPIRY_SECONDS", 600),
        "face_status": "pending_admin_review",
        "request_id": face_row.request_id,
        "message": "The administrator is approving your account and face captures.",
    }


def _verification(db: Session, challenge_id: str) -> EmailVerificationChallenge:
    row = db.query(EmailVerificationChallenge).filter(EmailVerificationChallenge.challenge_id == challenge_id).first()
    if row is None or row.used:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "That verification code is not valid."})
    if row.expires_at < datetime.utcnow():
        raise HTTPException(status_code=400, detail={"code": "EXPIRED_CODE", "message": "That verification code has expired."})
    if row.attempt_count >= _int_env("EMAIL_VERIFICATION_MAX_ATTEMPTS", 5):
        raise HTTPException(status_code=429, detail={"code": "TOO_MANY_ATTEMPTS", "message": "Too many attempts. Request a new code."})
    return row


@router.post("/auth/register/verify-email")
def verify_email(body: CodeRequest, request: Request, db: Session = Depends(get_db)):
    _rate(request, "verify-email", 10, 60)
    row = _verification(db, body.challenge_id)
    import hmac
    if not hmac.compare_digest(hash_code(body.code.strip()), row.code_hash):
        row.attempt_count += 1
        db.commit()
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "That verification code is not valid."})
    user = db.query(User).filter(User.id == row.user_id).first()
    if user is None:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "That verification code is not valid."})
    now = datetime.utcnow()
    row.used = True
    row.verified_at = now
    user.email_verified = True
    user.email_verified_at = now
    user.updated_at = now
    pending_face = (
        db.query(FaceEnrollmentRequest)
        .filter(FaceEnrollmentRequest.user_id == user.id, FaceEnrollmentRequest.status == "pending")
        .first()
    )
    user.account_status = "pending_approval"
    status_name = "pending_approval"
    db.commit()
    log_action(db, user.username, "email_verified", status_name)
    log_action(db, user.username, "registration_email_verified", f"requested_role={user.requested_role or 'none'}")
    log_action(db, user.username, "operator_approval_requested", f"requested_role={user.requested_role or 'none'}")
    _notify_approval_required(db, user)
    payload = {
        "status": status_name,
        "requested_role": user.requested_role,
    }
    if pending_face is not None:
        payload["face_status"] = "pending_admin_review"
        payload["message"] = "The administrator is approving your account and face captures."
    return payload


@router.post("/auth/register/resend-verification")
def resend_verification(body: ChallengeRequest, request: Request, db: Session = Depends(get_db)):
    _rate(request, "resend-verification", 5, 3600)
    row = db.query(EmailVerificationChallenge).filter(EmailVerificationChallenge.challenge_id == body.challenge_id).first()
    if row is None or row.used:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "Request a new registration if this code is no longer available."})
    cooldown = _int_env("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", 30)
    if row.last_sent_at and (datetime.utcnow() - row.last_sent_at).total_seconds() < cooldown:
        raise HTTPException(status_code=429, detail={"code": "TOO_MANY_ATTEMPTS", "message": "Wait before requesting another code."})
    if row.resend_count >= _int_env("EMAIL_VERIFICATION_MAX_RESENDS", 3):
        raise HTTPException(status_code=429, detail={"code": "TOO_MANY_ATTEMPTS", "message": "This registration can no longer resend a code."})
    user = db.query(User).filter(User.id == row.user_id).first()
    if user is None or not user.email:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "Request a new registration if this code is no longer available."})
    code = generate_code()
    now = datetime.utcnow()
    row.code_hash = hash_code(code)
    row.attempt_count = 0
    row.resend_count += 1
    row.last_sent_at = now
    row.expires_at = now + timedelta(seconds=_int_env("EMAIL_VERIFICATION_EXPIRY_SECONDS", 600))
    db.flush()
    try:
        get_email_service().send_registration_verification(
            to_email=user.email,
            full_name=user.full_name or user.username,
            username=user.username,
            code=code,
        )
    except EmailDeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail={"code": "EMAIL_DELIVERY_FAILED", "message": "The verification email could not be sent."}) from exc
    db.commit()
    log_action(db, user.username, "registration_verification_sent", "resend")
    return {"status": "email_verification_required", "challenge_id": row.challenge_id, "email": mask_email(user.email)}


@router.post("/auth/otp/verify")
def verify_login_otp(body: CodeRequest, request: Request, db: Session = Depends(get_db)):
    _rate(request, "otp-verify", 10, 60)
    row = db.query(LoginChallenge).filter(LoginChallenge.challenge_id == body.challenge_id).first()
    if row is None or row.used:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "That login code is not valid."})
    if row.expires_at < datetime.utcnow():
        raise HTTPException(status_code=400, detail={"code": "EXPIRED_CODE", "message": "That login code has expired."})
    if row.attempt_count >= _int_env("EMAIL_OTP_MAX_ATTEMPTS", 5):
        raise HTTPException(status_code=429, detail={"code": "TOO_MANY_ATTEMPTS", "message": "Too many attempts. Request a new code."})
    import hmac
    if not hmac.compare_digest(hash_code(body.code.strip()), row.otp_hash):
        row.attempt_count += 1
        db.commit()
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "That login code is not valid."})
    from services.account_security import account_block_code, face_step_required, mask_email

    user = db.query(User).filter(User.id == row.user_id).first()
    blocked = account_block_code(user) if user is not None else "ACCOUNT_DISABLED"
    if user is None or blocked:
        from services.account_security import block_message

        raise HTTPException(status_code=403, detail={"code": blocked, "message": block_message(blocked)})
    now = datetime.utcnow()
    row.verified_at = now
    log_action(db, user.username, "login_otp_verified", f"authentication_method={row.authentication_method}")
    if face_step_required():
        row.used = False
        row.expires_at = now + timedelta(seconds=_int_env("EMAIL_OTP_EXPIRY_SECONDS", 300))
        enrolled = db.query(FaceProfile).filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True)).first() is not None
        db.commit()
        return {
            "status": "face_required",
            "challenge_id": row.challenge_id,
            "face_enrolled": enrolled,
            "expires_in": _int_env("EMAIL_OTP_EXPIRY_SECONDS", 300),
            "email": mask_email(user.email) if user.email else None,
        }
    row.used = True
    db.commit()
    return issue_session(db, user, f"{row.authentication_method}+email_otp")


@router.post("/auth/otp/resend")
def resend_login_otp(body: ChallengeRequest, request: Request, db: Session = Depends(get_db)):
    _rate(request, "otp-resend", 5, 3600)
    row = db.query(LoginChallenge).filter(LoginChallenge.challenge_id == body.challenge_id).first()
    if row is None or row.used or row.verified_at is not None:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "Request a new sign-in if this code is no longer available."})
    cooldown = _int_env("EMAIL_OTP_RESEND_COOLDOWN_SECONDS", 30)
    if row.last_sent_at and (datetime.utcnow() - row.last_sent_at).total_seconds() < cooldown:
        raise HTTPException(status_code=429, detail={"code": "TOO_MANY_ATTEMPTS", "message": "Wait before requesting another code."})
    if row.resend_count >= _int_env("EMAIL_OTP_MAX_RESENDS", 3):
        raise HTTPException(status_code=429, detail={"code": "TOO_MANY_ATTEMPTS", "message": "This sign-in can no longer resend a code."})
    user = db.query(User).filter(User.id == row.user_id).first()
    blocked = account_block_code(user) if user is not None else "ACCOUNT_DISABLED"
    if user is None or not user.email or blocked:
        from services.account_security import block_message

        raise HTTPException(status_code=403, detail={"code": blocked, "message": block_message(blocked)})
    code = generate_code()
    now = datetime.utcnow()
    row.otp_hash = hash_code(code)
    row.attempt_count = 0
    row.resend_count += 1
    row.last_sent_at = now
    row.expires_at = now + timedelta(seconds=_int_env("EMAIL_OTP_EXPIRY_SECONDS", 300))
    db.flush()
    try:
        get_email_service().send_login_otp(
            to_email=user.email,
            full_name=user.full_name or user.username,
            method=row.authentication_method,
            code=code,
            resent=True,
        )
    except EmailDeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail={"code": "EMAIL_DELIVERY_FAILED", "message": "The login code could not be sent."}) from exc
    db.commit()
    log_action(db, user.username, "login_otp_sent", "resend")
    return {"status": "otp_required", "challenge_id": row.challenge_id, "email": mask_email(user.email)}


@router.get("/auth/profile")
def profile(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    enrolled = db.query(FaceProfile).filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True)).first()
    return {
        "full_name": user.full_name or user.username,
        "username": user.username,
        "email": mask_email(user.email) if user.email else None,
        "email_verified": bool(user.email_verified),
        "role": user.role,
        "requested_role": user.requested_role,
        "account_status": user.account_status or "active",
        "face_enrolled": enrolled is not None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }


@router.post("/auth/password/change")
def change_password(body: PasswordChangeRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(body.current_password, user.hashed_password):
        raise HTTPException(status_code=400, detail={"code": "INVALID_PASSWORD", "message": "The current password is not correct."})
    validate_new_account(user.full_name or user.username, user.username, user.email or "operator@example.com", body.new_password, True)
    user.hashed_password = hash_password(body.new_password)
    user.updated_at = datetime.utcnow()
    db.commit()
    log_action(db, user.username, "password_changed", "")
    if user.email:
        try:
            get_email_service().send_security_notification(
                to_email=user.email,
                full_name=user.full_name or user.username,
                message="The password for this EvidenceGuard operator account was changed.",
            )
        except EmailDeliveryError:
            pass
    return {"status": "password_changed"}


@router.post("/auth/email/change-request")
def request_email_change(body: EmailChangeRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    email = normalize_email(body.email)
    validate_new_account(user.full_name or user.username, user.username, email, "placeholder-pass", True)
    if db.query(User).filter(User.email == email, User.id != user.id).first():
        raise HTTPException(status_code=409, detail={"code": "EMAIL_ALREADY_REGISTERED", "message": "That email is already registered"})
    code = generate_code()
    now = datetime.utcnow()
    challenge = EmailVerificationChallenge(
        challenge_id=new_challenge_id(),
        user_id=user.id,
        code_hash=hash_code(f"email-change:{email}:{code}"),
        created_at=now,
        expires_at=now + timedelta(seconds=_int_env("EMAIL_VERIFICATION_EXPIRY_SECONDS", 600)),
        last_sent_at=now,
        used=False,
        attempt_count=0,
        resend_count=0,
    )
    db.add(challenge)
    db.flush()
    try:
        get_email_service().send_email_change(to_email=email, full_name=user.full_name or user.username, username=user.username, code=code)
    except EmailDeliveryError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail={"code": "EMAIL_DELIVERY_FAILED", "message": "The verification email could not be sent."}) from exc
    db.commit()
    log_action(db, user.username, "email_change_requested", "")
    return {"status": "email_verification_required", "challenge_id": challenge.challenge_id, "email": mask_email(email)}


class EmailChangeConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge_id: str
    code: str
    email: str


@router.post("/auth/email/change-confirm")
def confirm_email_change(body: EmailChangeConfirm, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    email = normalize_email(body.email)
    row = _verification(db, body.challenge_id)
    if row.user_id != user.id:
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "That verification code is not valid."})
    import hmac
    if not hmac.compare_digest(hash_code(f"email-change:{email}:{body.code.strip()}"), row.code_hash):
        row.attempt_count += 1
        db.commit()
        raise HTTPException(status_code=400, detail={"code": "INVALID_CODE", "message": "That verification code is not valid."})
    if db.query(User).filter(User.email == email, User.id != user.id).first():
        raise HTTPException(status_code=409, detail={"code": "EMAIL_ALREADY_REGISTERED", "message": "That email is already registered"})
    row.used = True
    row.verified_at = datetime.utcnow()
    user.email = email
    user.email_verified = True
    user.email_verified_at = datetime.utcnow()
    user.updated_at = datetime.utcnow()
    db.commit()
    log_action(db, user.username, "email_changed", "")
    return {"status": "email_changed", "email": mask_email(email)}


def _managed_user(db: Session, user_id: int) -> User:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail={"code": "USER_NOT_FOUND", "message": "Operator not found"})
    return user


@router.get("/auth/admin/operators")
def list_operators(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    profiles = {row.user_id for row in db.query(FaceProfile).filter(FaceProfile.is_active.is_(True)).all()}
    pending_faces = {
        row.user_id: row.request_id
        for row in db.query(FaceEnrollmentRequest).filter(FaceEnrollmentRequest.status == "pending").all()
    }
    payload = []
    for user in db.query(User).order_by(User.username).all():
        payload.append({
            "user_id": user.id,
            "full_name": user.full_name,
            "username": user.username,
            "email": user.email,
            "email_verified": bool(user.email_verified),
            "role": user.role,
            "requested_role": user.requested_role,
            "account_status": user.account_status or "active",
            "face_enrolled": user.id in profiles,
            "face_request_id": pending_faces.get(user.id),
            "created_at": user.created_at.isoformat() if user.created_at else None,
            "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        })
    return payload


@router.post("/admin/users/{user_id}/approve")
def approve_user(
    user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    body: ApproveBody | None = None,
):
    user = _managed_user(db, user_id)
    if (user.account_status or "") != "pending_approval":
        raise HTTPException(
            status_code=409,
            detail={"code": "ACCOUNT_NOT_PENDING", "message": "Only a pending operator can be approved."},
        )
    if not user.email_verified:
        raise HTTPException(status_code=400, detail={"code": "EMAIL_NOT_VERIFIED", "message": "The operator must verify email first."})
    requested = public_role_or_none(user.requested_role) or "viewer"
    approved_role = requested
    if body is not None and body.approved_role:
        approved_role = normalize_requested_role(body.approved_role)
    now = datetime.utcnow()
    user.role = approved_role
    user.account_status = "active"
    user.is_active = True
    user.approved_at = now
    user.approved_by_admin_id = admin.id
    user.rejection_reason = None
    user.updated_at = now
    db.commit()
    log_action(
        db,
        admin.username,
        "operator_approved",
        f"user={user.username} requested_role={user.requested_role or 'none'} approved_role={approved_role}",
    )
    log_action(db, admin.username, "admin_user_approved", f"{user.username} role={approved_role}")
    if user.requested_role and user.requested_role != approved_role:
        log_action(
            db,
            admin.username,
            "requested_role_overridden",
            f"user={user.username} requested={user.requested_role} approved={approved_role}",
        )
    if user.email:
        _deliver(
            "send_account_approved",
            to_email=user.email,
            full_name=user.full_name or user.username,
            username=user.username,
            approved_role=approved_role,
        )
    return {
        "status": "active",
        "username": user.username,
        "role": user.role,
        "requested_role": user.requested_role,
    }


@router.post("/admin/users/{user_id}/reject")
def reject_user(
    user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    body: RejectBody | None = None,
):
    user = _managed_user(db, user_id)
    if (user.account_status or "") not in {"pending_approval", "pending_email_verification"}:
        raise HTTPException(
            status_code=409,
            detail={"code": "ACCOUNT_NOT_PENDING", "message": "Only a pending operator request can be rejected."},
        )
    reason = ""
    if body is not None and body.reason:
        reason = " ".join(body.reason.split())
        if len(reason) > 240:
            raise HTTPException(status_code=400, detail={"code": "INVALID_REASON", "message": "Keep the reason under 240 characters."})
    now = datetime.utcnow()
    user.account_status = "rejected"
    user.rejection_reason = reason or None
    user.updated_at = now
    db.commit()
    log_action(db, admin.username, "operator_rejected", f"user={user.username} requested_role={user.requested_role or 'none'}")
    if user.email:
        _deliver(
            "send_account_rejected",
            to_email=user.email,
            full_name=user.full_name or user.username,
            username=user.username,
            reason=reason,
        )
    return {"status": "rejected", "username": user.username, "requested_role": user.requested_role}


@router.post("/admin/users/{user_id}/disable")
def disable_user(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    from services.admin_ops import protect_last_admin

    user = _managed_user(db, user_id)
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail={"code": "INVALID_ACTION", "message": "You cannot disable your own operator account."})
    protect_last_admin(db, user, disabling=True)
    user.account_status = "disabled"
    user.is_active = False
    user.updated_at = datetime.utcnow()
    db.commit()
    log_action(db, admin.username, "admin_user_disabled", user.username)
    return {"status": "disabled", "username": user.username}


@router.post("/admin/users/{user_id}/suspend")
def suspend_user(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    from services.admin_ops import protect_last_admin

    user = _managed_user(db, user_id)
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail={"code": "INVALID_ACTION", "message": "You cannot suspend your own operator account."})
    if (user.account_status or "") == "suspended":
        raise HTTPException(status_code=409, detail={"code": "ACCOUNT_ALREADY_SUSPENDED", "message": "This operator is already suspended."})
    protect_last_admin(db, user, disabling=True)
    from services.account_deletion import revoke_login_challenges

    now = datetime.utcnow()
    user.account_status = "suspended"
    user.suspended_at = now
    user.suspended_by_admin_id = admin.id
    user.updated_at = now
    revoke_login_challenges(db, user.id)
    db.commit()
    log_action(db, admin.username, "admin_user_suspended", user.username)
    log_action(db, admin.username, "account_suspended", f"operator:{user.id} role={user.role}")
    if user.email:
        try:
            get_email_service().send_account_suspended(
                to_email=user.email,
                full_name=user.full_name or user.username,
                username=user.username,
            )
        except EmailDeliveryError:
            pass
    return {
        "status": "suspended",
        "username": user.username,
        "account_status": "suspended",
        "suspended_at": now.isoformat(),
        "role": user.role,
    }


@router.post("/admin/users/{user_id}/reactivate")
def reactivate_user(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = _managed_user(db, user_id)
    if not user.email_verified:
        raise HTTPException(status_code=400, detail={"code": "EMAIL_NOT_VERIFIED", "message": "The operator must verify email first."})
    user.account_status = "active"
    user.is_active = True
    user.suspended_at = None
    user.suspended_by_admin_id = None
    user.updated_at = datetime.utcnow()
    db.commit()
    log_action(db, admin.username, "admin_user_reactivated", user.username)
    log_action(db, admin.username, "account_reactivated", user.username)
    return {"status": "active", "username": user.username, "account_status": "active"}


class DeleteAccountBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: str


@router.delete("/admin/users/{user_id}")
def delete_user(user_id: int, body: DeleteAccountBody, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    from services.account_deletion import BiometricCleanupError, delete_suspended_account

    user = _managed_user(db, user_id)
    try:
        result = delete_suspended_account(db, admin, user, body.confirmation)
    except BiometricCleanupError as exc:
        raise HTTPException(
            status_code=500,
            detail={"code": "BIOMETRIC_CLEANUP_FAILED", "message": "Face enrollment images could not be deleted. The account was kept."},
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail={"code": "DATABASE_DELETE_FAILED", "message": "The operator account could not be deleted."},
        ) from exc
    log_action(
        db,
        admin.username,
        "account_permanently_deleted",
        f"deleted_operator:{result['historical_id']} role={result['role']}",
    )
    return {"status": "deleted"}


@router.patch("/admin/users/{user_id}/role")
def change_role(user_id: int, body: RoleUpdate, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    from services.admin_ops import apply_role_change

    user = _managed_user(db, user_id)
    previous = user.role
    apply_role_change(db, admin, user, body.role, body.confirm)
    db.commit()
    log_action(db, admin.username, "admin_role_changed", f"{user.username} {previous} -> {user.role}")
    log_action(db, admin.username, "role_changed", f"{user.username} {previous} -> {user.role}")
    return {"username": user.username, "role": user.role}


def _deliver(method_name: str, **kwargs) -> None:
    sender = get_email_service()
    method = getattr(sender, method_name, None)
    if method is None:
        return
    try:
        method(**kwargs)
    except EmailDeliveryError:
        return


def _notify_approval_required(db: Session, user: User) -> None:
    import os

    from services.face_enrollment import app_base_url

    recipients = []
    for admin in db.query(User).filter(User.role == "admin").all():
        if admin.email and admin.is_active and (admin.account_status or "active") == "active":
            if admin.email not in recipients:
                recipients.append(admin.email)
    configured = os.getenv("ADMIN_EMAIL", "").strip().lower()
    if configured and "@" in configured and configured not in recipients:
        recipients.append(configured)
    review_link = f"{app_base_url()}/?operator={user.id}"
    for address in recipients:
        _deliver(
            "send_operator_approval_required",
            to_email=address,
            full_name=user.full_name or user.username,
            username=user.username,
            email_mask=mask_email(user.email) if user.email else "not set",
            requested_role=(user.requested_role or "viewer").upper(),
            review_link=review_link,
        )
