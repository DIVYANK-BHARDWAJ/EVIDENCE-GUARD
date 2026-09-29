"""Permanent removal of a suspended operator. Evidence records are left in place."""

from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime

from sqlalchemy import or_
from sqlalchemy.orm import Session

from common.models import (
    DeletedAccountTombstone,
    EmailVerificationChallenge,
    FaceEnrollmentRequest,
    FaceEnrollmentSample,
    FaceProfile,
    LoginChallenge,
    User,
    UserCameraAccess,
)
from services.admin_ops import active_admin_count, reject
from services.face_enrollment import purge_request_files


class BiometricCleanupError(Exception):
    """A temporary face image could not be removed from private storage."""


def lookup_secret() -> bytes:
    secret = os.getenv("DELETED_ACCOUNT_LOOKUP_SECRET", "").strip()
    if not secret:
        secret = os.getenv("JWT_SECRET", "").strip() or "dev-secret-change-me"
    return secret.encode()


def identifier_fingerprint(kind: str, value: str) -> str:
    normalized = (value or "").strip().lower()
    return hmac.new(lookup_secret(), f"{kind}:{normalized}".encode(), hashlib.sha256).hexdigest()


def deleted_identifier(db: Session, identifier: str) -> bool:
    cleaned = (identifier or "").strip()
    if not cleaned:
        return False
    username_fp = identifier_fingerprint("username", cleaned)
    email_fp = identifier_fingerprint("email", cleaned)
    row = (
        db.query(DeletedAccountTombstone.id)
        .filter(
            or_(
                DeletedAccountTombstone.username_fingerprint == username_fp,
                DeletedAccountTombstone.email_fingerprint == email_fp,
            )
        )
        .first()
    )
    return row is not None


def mark_tombstones_superseded(db: Session, username: str, email: str) -> bool:
    username_fp = identifier_fingerprint("username", username)
    email_fp = identifier_fingerprint("email", email)
    rows = (
        db.query(DeletedAccountTombstone)
        .filter(
            DeletedAccountTombstone.superseded_at.is_(None),
            or_(
                DeletedAccountTombstone.username_fingerprint == username_fp,
                DeletedAccountTombstone.email_fingerprint == email_fp,
            ),
        )
        .all()
    )
    now = datetime.utcnow()
    for row in rows:
        row.superseded_at = now
    return bool(rows)


def revoke_login_challenges(db: Session, user_id: int) -> None:
    now = datetime.utcnow()
    db.query(LoginChallenge).filter(LoginChallenge.user_id == user_id, LoginChallenge.used.is_(False)).update(
        {LoginChallenge.used: True, LoginChallenge.expires_at: now},
        synchronize_session=False,
    )
    db.query(EmailVerificationChallenge).filter(
        EmailVerificationChallenge.user_id == user_id,
        EmailVerificationChallenge.used.is_(False),
    ).update(
        {EmailVerificationChallenge.used: True, EmailVerificationChallenge.expires_at: now},
        synchronize_session=False,
    )


def _remove_files(samples: list[FaceEnrollmentSample]) -> None:
    for sample in samples:
        path = sample.storage_path or ""
        if path and os.path.isfile(path):
            try:
                os.remove(path)
            except OSError as exc:
                raise BiometricCleanupError("Enrollment image could not be deleted") from exc
            if os.path.isfile(path):
                raise BiometricCleanupError("Enrollment image could not be deleted")
    purge_request_files(samples)


def delete_suspended_account(db: Session, admin: User, user: User, confirmation: str) -> dict:
    if admin.id == user.id:
        reject(400, "INVALID_ACTION", "You cannot permanently delete your own operator account.")
    if (user.account_status or "") != "suspended":
        reject(409, "ACCOUNT_MUST_BE_SUSPENDED_FIRST", "Suspend this operator before permanent deletion.")
    expected = f"DELETE {user.username}"
    if confirmation != expected:
        reject(400, "DELETE_CONFIRMATION_INVALID", f"Type {expected} to confirm permanent deletion.")
    if user.role == "admin" and active_admin_count(db, excluding_id=user.id) == 0:
        reject(409, "LAST_ADMIN_PROTECTION", "The last active administrator cannot be removed.")

    historical_id = user.id
    username = user.username
    email = user.email
    role = user.role
    requests = db.query(FaceEnrollmentRequest).filter(FaceEnrollmentRequest.user_id == user.id).all()
    samples: list[FaceEnrollmentSample] = []
    for row in requests:
        samples.extend(db.query(FaceEnrollmentSample).filter(FaceEnrollmentSample.request_pk == row.id).all())
    _remove_files(samples)

    if email:
        try:
            from services.email_service import EmailDeliveryError, get_email_service

            get_email_service().send_account_deleted(
                to_email=email,
                full_name=user.full_name or username,
                username=username,
            )
        except EmailDeliveryError:
            pass

    for sample in samples:
        db.delete(sample)
    for row in requests:
        row.embedding = None
        db.delete(row)
    db.query(FaceProfile).filter(FaceProfile.user_id == user.id).delete(synchronize_session=False)
    db.query(FaceProfile).filter(FaceProfile.enrolled_by_admin_id == user.id).update(
        {FaceProfile.enrolled_by_admin_id: None},
        synchronize_session=False,
    )
    db.query(FaceEnrollmentRequest).filter(FaceEnrollmentRequest.reviewed_by_admin_id == user.id).update(
        {FaceEnrollmentRequest.reviewed_by_admin_id: None},
        synchronize_session=False,
    )
    db.query(LoginChallenge).filter(LoginChallenge.user_id == user.id).delete(synchronize_session=False)
    db.query(EmailVerificationChallenge).filter(EmailVerificationChallenge.user_id == user.id).delete(synchronize_session=False)
    db.query(UserCameraAccess).filter(UserCameraAccess.user_id == user.id).delete(synchronize_session=False)
    db.add(DeletedAccountTombstone(
        username_fingerprint=identifier_fingerprint("username", username),
        email_fingerprint=identifier_fingerprint("email", email) if email else None,
        deleted_at=datetime.utcnow(),
        deleted_by_admin_id=admin.id,
        deleted_by_username=admin.username,
        original_role=role,
    ))
    db.delete(user)
    db.commit()
    return {
        "status": "deleted",
        "historical_id": historical_id,
        "username": username,
        "role": role,
    }
