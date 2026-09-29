"""HTTP surface for operator face enrollment and login.

Biometric templates stay in PostgreSQL. Responses never include embeddings,
similarity scores, or the nearest non-matching identity.
"""

from __future__ import annotations

import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session

from api.auth import create_access_token, get_current_user, get_db, log_action, require_role
from api.face_rate_limit import allow
from common.models import FaceProfile, User
from core.face_auth import (
    FaceAuthError,
    FaceNotVerified,
    GalleryEntry,
    best_match,
    face_auth_enabled,
    get_face_service,
    liveness_enabled,
    liveness_pose_changed,
    open_template,
    pack_embeddings,
    seal_template,
    unpack_embeddings,
)

router = APIRouter(prefix="/auth/face", tags=["face-auth"])

ALLOWED_CONTENT_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp"}
ENROLLMENT_SAMPLES = 5
_PUBLIC_FAILURE = "We couldn't verify your identity."


def _http_error(exc: FaceAuthError) -> HTTPException:
    detail = {"code": exc.code, "message": str(exc)}
    if exc.sample_index is not None:
        detail["sample_index"] = exc.sample_index
    return HTTPException(status_code=exc.status_code, detail=detail)


def _require_enabled() -> None:
    if not face_auth_enabled():
        raise HTTPException(
            status_code=503,
            detail={"code": "FACE_AUTH_DISABLED", "message": "Face authentication is disabled"},
        )


def _client_key(request: Request) -> str:
    if request.client is None:
        return "unknown"
    return request.client.host or "unknown"


async def _read_image(upload: UploadFile, sample_index: int | None = None) -> bytes:
    content_type = (upload.content_type or "").split(";")[0].strip().lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INVALID_IMAGE",
                "message": "Image must be JPEG, PNG, or WebP",
                **({} if sample_index is None else {"sample_index": sample_index}),
            },
        )
    data = await upload.read()
    from core.face_auth import max_image_bytes

    if len(data) > max_image_bytes():
        raise HTTPException(
            status_code=413,
            detail={"code": "IMAGE_TOO_LARGE", "message": "Image is too large"},
        )
    return data


def _active_gallery(db: Session) -> list[tuple[User, GalleryEntry]]:
    rows = (
        db.query(FaceProfile, User)
        .join(User, User.id == FaceProfile.user_id)
        .filter(FaceProfile.is_active.is_(True))
        .all()
    )
    gallery: list[tuple[User, GalleryEntry]] = []
    for profile, user in rows:
        try:
            raw = open_template(profile.embedding, bool(profile.encrypted))
            vectors = unpack_embeddings(raw, profile.embedding_dimension, profile.enrollment_sample_count)
        except Exception:
            continue
        gallery.append((user, GalleryEntry(user_id=user.id, vectors=vectors)))
    return gallery


@router.get("/capabilities")
def capabilities():
    return {
        "enabled": face_auth_enabled(),
        "liveness_enabled": liveness_enabled() and face_auth_enabled(),
        "enrollment_samples": ENROLLMENT_SAMPLES,
    }


@router.get("/enrollments")
def list_enrollments(
    admin: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    _require_enabled()
    profiles = {
        profile.user_id: profile
        for profile in db.query(FaceProfile).all()
    }
    payload = []
    for user in db.query(User).order_by(User.username).all():
        profile = profiles.get(user.id)
        active = bool(profile and profile.is_active)
        payload.append({
            "user_id": user.id,
            "username": user.username,
            "role": user.role,
            "enrolled": active,
            "sample_count": profile.enrollment_sample_count if active else 0,
        })
    return payload


@router.get("/status/{user_id}")
def enrollment_status(
    user_id: int,
    admin: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    _require_enabled()
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail={"code": "USER_NOT_FOUND", "message": "User not found"})
    profile = (
        db.query(FaceProfile)
        .filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True))
        .first()
    )
    return {
        "user_id": user.id,
        "username": user.username,
        "role": user.role,
        "enrolled": profile is not None,
        "sample_count": profile.enrollment_sample_count if profile else 0,
    }


@router.post("/enroll")
async def enroll_face(
    user_id: int = Form(...),
    consent: str = Form(...),
    samples: list[UploadFile] = File(...),
    admin: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    _require_enabled()
    if str(consent).strip().lower() not in {"1", "true", "yes", "on"}:
        raise HTTPException(
            status_code=400,
            detail={"code": "CONSENT_REQUIRED", "message": "Enrollment requires explicit consent"},
        )
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail={"code": "USER_NOT_FOUND", "message": "User not found"})
    from services.account_security import account_block_code, block_message

    blocked = account_block_code(user)
    if blocked:
        raise HTTPException(status_code=403, detail={"code": blocked, "message": block_message(blocked)})
    existing = (
        db.query(FaceProfile)
        .filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True))
        .first()
    )
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail={"code": "FACE_ALREADY_ENROLLED", "message": "This operator already has an active Face ID"},
        )
    if len(samples) != ENROLLMENT_SAMPLES:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INVALID_IMAGE",
                "message": f"Enrollment requires exactly {ENROLLMENT_SAMPLES} samples",
            },
        )

    service = get_face_service()
    vectors = []
    for index, sample in enumerate(samples):
        data = await _read_image(sample, sample_index=index)
        try:
            vectors.append(service.extract_embedding(data, sample_index=index))
        except FaceAuthError as exc:
            raise _http_error(exc) from exc
        finally:
            del data

    meta = service.model_metadata()
    dimension = int(meta["embedding_dimension"])
    stacked = np.stack(vectors).astype(np.float32)
    if stacked.shape != (ENROLLMENT_SAMPLES, dimension):
        raise HTTPException(
            status_code=500,
            detail={"code": "FACE_MODEL_UNAVAILABLE", "message": "Face model is unavailable"},
        )
    try:
        sealed, encrypted = seal_template(pack_embeddings(stacked, dimension))
    except FaceAuthError as exc:
        raise _http_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=500,
            detail={"code": "FACE_MODEL_UNAVAILABLE", "message": "Face model is unavailable"},
        ) from exc
    profile = FaceProfile(
        user_id=user.id,
        embedding=sealed,
        embedding_dimension=int(meta["embedding_dimension"]),
        model_name=str(meta["model_name"]),
        model_version=str(meta["model_version"]),
        detector_name=str(meta["detector_name"]),
        is_active=True,
        enrollment_sample_count=ENROLLMENT_SAMPLES,
        encrypted=encrypted,
    )
    db.add(profile)
    db.commit()
    log_action(db, admin.username, "face_enrollment", f"enrolled {user.username} samples={ENROLLMENT_SAMPLES}")
    return {
        "success": True,
        "username": user.username,
        "enrolled": True,
        "samples_processed": ENROLLMENT_SAMPLES,
    }


@router.post("/enroll-login")
async def enroll_for_login(
    login_challenge_id: str = Form(...),
    samples: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    """Enroll the operator who just passed the email code. This does not issue a session token."""
    from services.account_security import ready_face_challenge

    _require_enabled()
    _row, user = ready_face_challenge(db, login_challenge_id)
    existing = (
        db.query(FaceProfile)
        .filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True))
        .first()
    )
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail={"code": "FACE_ALREADY_ENROLLED", "message": "Face ID is already enrolled. Verify your face to continue."},
        )
    if len(samples) != ENROLLMENT_SAMPLES:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_IMAGE", "message": f"Enrollment requires exactly {ENROLLMENT_SAMPLES} samples"},
        )
    service = get_face_service()
    vectors = []
    for index, sample in enumerate(samples):
        data = await _read_image(sample, sample_index=index)
        try:
            vectors.append(service.extract_embedding(data, sample_index=index))
        except FaceAuthError as exc:
            raise _http_error(exc) from exc
        finally:
            del data
    meta = service.model_metadata()
    dimension = int(meta["embedding_dimension"])
    stacked = np.stack(vectors).astype(np.float32)
    if stacked.shape != (ENROLLMENT_SAMPLES, dimension):
        raise HTTPException(status_code=500, detail={"code": "FACE_MODEL_UNAVAILABLE", "message": "Face model is unavailable"})
    try:
        sealed, encrypted = seal_template(pack_embeddings(stacked, dimension))
    except FaceAuthError as exc:
        raise _http_error(exc) from exc
    profile = FaceProfile(
        user_id=user.id,
        embedding=sealed,
        embedding_dimension=dimension,
        model_name=str(meta["model_name"]),
        model_version=str(meta["model_version"]),
        detector_name=str(meta["detector_name"]),
        is_active=True,
        enrollment_sample_count=ENROLLMENT_SAMPLES,
        encrypted=encrypted,
    )
    db.add(profile)
    db.commit()
    log_action(db, user.username, "face_enrollment", f"enrolled during login samples={ENROLLMENT_SAMPLES}")
    return {"success": True, "username": user.username, "enrolled": True, "samples_processed": ENROLLMENT_SAMPLES}


@router.delete("/me")
def remove_own_enrollment(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    deleted = db.query(FaceProfile).filter(FaceProfile.user_id == user.id).delete()
    db.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail={"code": "USER_NOT_FOUND", "message": "No Face ID is enrolled"})
    log_action(db, user.username, "face_removed", user.username)
    return {"success": True, "username": user.username, "enrolled": False}


@router.delete("/{user_id}")
def remove_enrollment(
    user_id: int,
    admin: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    _require_enabled()
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail={"code": "USER_NOT_FOUND", "message": "User not found"})
    deleted = db.query(FaceProfile).filter(FaceProfile.user_id == user.id).delete()
    db.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail={"code": "USER_NOT_FOUND", "message": "No Face ID is enrolled"})
    log_action(db, admin.username, "face_enrollment_removed", f"removed {user.username}")
    log_action(db, admin.username, "face_removed", f"removed {user.username}")
    return {"success": True, "username": user.username, "enrolled": False}


async def _require_liveness(service, challenge: str | None, challenge_frames: list[UploadFile] | None, db: Session) -> None:
    """Optional head-turn check. This is not presentation-attack detection."""
    if not liveness_enabled():
        return
    direction = (challenge or "").strip().lower()
    frames = challenge_frames or []
    if direction not in {"left", "right"} or len(frames) < 2:
        log_action(db, "anonymous", "face_login_failure", "liveness_failed")
        raise HTTPException(
            status_code=400,
            detail={"code": "LIVENESS_REQUIRED", "message": "Complete the head-turn challenge and try again."},
        )
    yaws: list[float] = []
    for upload in frames[:4]:
        data = await _read_image(upload)
        try:
            yaws.append(float(service.measure_yaw(data)))
        except FaceAuthError as exc:
            log_action(db, "anonymous", "face_login_failure", "liveness_failed")
            raise _http_error(exc) from exc
        finally:
            del data
    if not liveness_pose_changed(yaws, direction):
        log_action(db, "anonymous", "face_login_failure", "liveness_failed")
        raise HTTPException(
            status_code=400,
            detail={"code": "LIVENESS_REQUIRED", "message": "Complete the head-turn challenge and try again."},
        )


@router.post("/login")
async def login_with_face(
    request: Request,
    frame: UploadFile = File(...),
    challenge: str | None = Form(None),
    login_challenge_id: str | None = Form(None),
    challenge_frames: list[UploadFile] | None = File(None),
    db: Session = Depends(get_db),
):
    from services.account_security import account_block_code, block_message, email_otp_enabled, face_step_required, issue_session, ready_face_challenge, start_login_challenge

    _require_enabled()
    if not allow(_client_key(request)):
        log_action(db, "anonymous", "face_login_failure", "rate_limited")
        raise HTTPException(
            status_code=429,
            detail={"code": "TOO_MANY_ATTEMPTS", "message": "Too many attempts. Wait a moment and try again."},
        )

    bound_user = None
    bound_row = None
    if face_step_required():
        if not login_challenge_id:
            raise HTTPException(
                status_code=400,
                detail={"code": "CHALLENGE_REQUIRED", "message": "Complete the email code before Face ID."},
            )
        bound_row, bound_user = ready_face_challenge(db, login_challenge_id)

    service = get_face_service()
    await _require_liveness(service, challenge, challenge_frames, db)
    if bound_user is None:
        has_profile = db.query(FaceProfile.id).first() is not None
        if not has_profile:
            log_action(db, "anonymous", "face_login_failure", "not_enrolled")
            raise HTTPException(
                status_code=401,
                detail={
                    "code": "FACE_NOT_ENROLLED",
                    "message": "No Face ID is enrolled yet. Sign in with your password, then open FACE ID ENROLLMENT.",
                },
            )
    else:
        enrolled = (
            db.query(FaceProfile)
            .filter(FaceProfile.user_id == bound_user.id, FaceProfile.is_active.is_(True))
            .first()
        )
        if enrolled is None:
            raise HTTPException(
                status_code=401,
                detail={"code": "FACE_NOT_ENROLLED", "message": "Enroll Face ID for this operator, then verify the same face."},
            )
    data = await _read_image(frame)
    try:
        probe = service.extract_embedding(data)
    except FaceNotVerified as exc:
        log_action(db, "anonymous", "face_login_failure", "low_confidence")
        raise HTTPException(
            status_code=401,
            detail={"code": exc.code, "message": _PUBLIC_FAILURE},
        ) from exc
    except FaceAuthError as exc:
        reason = {
            "NO_FACE_DETECTED": "no_face",
            "MULTIPLE_FACES_DETECTED": "multiple_faces",
            "POOR_FACE_QUALITY": "low_confidence",
            "INVALID_IMAGE": "invalid_image",
            "IMAGE_TOO_LARGE": "invalid_image",
        }.get(exc.code, "invalid_image")
        log_action(db, "anonymous", "face_login_failure", reason)
        if exc.code in {"NO_FACE_DETECTED", "MULTIPLE_FACES_DETECTED", "POOR_FACE_QUALITY", "INVALID_IMAGE", "IMAGE_TOO_LARGE"}:
            raise _http_error(exc) from exc
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": "Face authentication is unavailable"},
        ) from exc
    finally:
        del data

    gallery = _active_gallery(db)
    if bound_user is not None:
        gallery = [item for item in gallery if item[0].id == bound_user.id]
    if not gallery:
        if bound_user is None:
            log_action(db, "anonymous", "face_login_failure", "low_confidence")
            raise HTTPException(status_code=401, detail={"code": "FACE_NOT_VERIFIED", "message": _PUBLIC_FAILURE})
        log_action(db, bound_user.username, "face_login_failure", "not_enrolled")
        raise HTTPException(status_code=401, detail={"code": "FACE_NOT_ENROLLED", "message": "Enroll Face ID for this operator, then verify the same face."})
    user_id, reason = best_match(probe, [entry for _, entry in gallery])
    if user_id is None or (bound_user is not None and user_id != bound_user.id):
        log_action(db, bound_user.username if bound_user is not None else "anonymous", "face_login_failure", reason or "low_confidence")
        raise HTTPException(status_code=401, detail={"code": "FACE_NOT_VERIFIED", "message": _PUBLIC_FAILURE})

    matched = next((user for user, _entry in gallery if user.id == user_id), None)
    if matched is None:
        log_action(db, "anonymous", "face_login_failure", "low_confidence")
        raise HTTPException(status_code=401, detail={"code": "FACE_NOT_VERIFIED", "message": _PUBLIC_FAILURE})

    log_action(db, matched.username, "face_login_success", "authentication_method=face")
    blocked = account_block_code(matched)
    if blocked:
        raise HTTPException(status_code=403, detail={"code": blocked, "message": block_message(blocked)})
    if bound_row is not None and bound_user is not None:
        bound_row.used = True
        db.commit()
        return issue_session(db, matched, "password+email_otp+face")
    if email_otp_enabled():
        return start_login_challenge(db, matched, "face")
    token = create_access_token(matched.username, matched.role, method="face")
    return {
        "access_token": token,
        "token_type": "bearer",
        "username": matched.username,
        "role": matched.role,
        "authentication_method": "face",
    }
