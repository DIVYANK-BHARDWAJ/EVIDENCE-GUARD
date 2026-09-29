"""Predefined administrator operations. There is no SQL console."""

from __future__ import annotations

import os
import glob
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from api.auth import ROLES
from common.models import (
    AudioTranscript,
    Camera,
    CameraTransition,
    DetectedObject,
    EmailVerificationChallenge,
    FaceProfile,
    LoginChallenge,
    User,
    UserCameraAccess,
    Video,
    VideoEvent,
)

CAMERA_ID_MIN = 2
CAMERA_ID_MAX = 64
PERMISSIONS = ("view", "search", "upload")


def reject(status_code: int, code: str, message: str) -> None:
    raise HTTPException(status_code=status_code, detail={"code": code, "message": message})


def active_admin_count(db: Session, excluding_id: int | None = None) -> int:
    query = db.query(User).filter(
        User.role == "admin",
        User.is_active.is_(True),
        or_(User.account_status.is_(None), User.account_status == "active"),
    )
    if excluding_id is not None:
        query = query.filter(User.id != excluding_id)
    return query.count()


def protect_last_admin(db: Session, target: User, *, new_role: str | None = None, disabling: bool = False) -> None:
    if target.role != "admin":
        return
    status_name = target.account_status or "active"
    if target.is_active is False or status_name != "active":
        return
    loses_admin = disabling or (new_role is not None and new_role != "admin")
    if loses_admin and active_admin_count(db, excluding_id=target.id) == 0:
        reject(409, "LAST_ADMIN_PROTECTION", "The last active administrator cannot be removed.")


def normalize_camera_id(value: str) -> str:
    camera_id = (value or "").strip().lower()
    if not CAMERA_ID_MIN <= len(camera_id) <= CAMERA_ID_MAX:
        reject(400, "INVALID_CAMERA", "Camera ID must be 2 to 64 characters.")
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789-_")
    if camera_id[0] not in set("abcdefghijklmnopqrstuvwxyz0123456789") or any(char not in allowed for char in camera_id):
        reject(400, "INVALID_CAMERA", "Camera ID may contain letters, numbers, hyphens, and underscores.")
    return camera_id


def normalize_permissions(values: list[str]) -> str:
    selected = []
    for value in values:
        name = value.strip().lower()
        if name not in PERMISSIONS:
            reject(400, "INVALID_PERMISSION", "Permission must be view, search, or upload.")
        if name not in selected:
            selected.append(name)
    if "upload" in selected and "view" not in selected:
        selected.insert(0, "view")
    if not selected:
        reject(400, "INVALID_PERMISSION", "Choose at least one permission or remove the camera.")
    return ",".join(selected)


def camera_or_404(db: Session, camera_id: str) -> Camera:
    camera = db.query(Camera).filter(Camera.camera_id == camera_id).first()
    if camera is None:
        reject(404, "CAMERA_NOT_FOUND", "Camera not found.")
    return camera


def assert_upload_camera(db: Session, user: User, camera_id: str | None) -> None:
    if not camera_id:
        return
    camera = db.query(Camera).filter(Camera.camera_id == camera_id).first()
    registry_exists = db.query(Camera.id).first() is not None
    if camera is None:
        if registry_exists:
            reject(400, "CAMERA_NOT_FOUND", "Register this camera before uploading evidence.")
        return
    if not camera.is_active or camera.status != "active":
        reject(403, "CAMERA_INACTIVE", "This camera is deactivated.")
    if user.role == "admin":
        return
    rows = (
        db.query(UserCameraAccess, Camera)
        .join(Camera, Camera.id == UserCameraAccess.camera_id)
        .filter(UserCameraAccess.user_id == user.id)
        .all()
    )
    if not rows:
        return
    allowed = {row.camera_id for access, row in rows if "upload" in access.permission.split(",")}
    if camera.camera_id not in allowed:
        reject(403, "CAMERA_ACCESS_DENIED", "This operator cannot upload to that camera.")


def assert_search_camera(db: Session, user: User, camera_id: str | None) -> None:
    if not camera_id or user.role == "admin":
        return
    rows = (
        db.query(UserCameraAccess, Camera)
        .join(Camera, Camera.id == UserCameraAccess.camera_id)
        .filter(UserCameraAccess.user_id == user.id)
        .all()
    )
    if not rows:
        return
    allowed = {
        row.camera_id
        for access, row in rows
        if "view" in access.permission.split(",") or "search" in access.permission.split(",")
    }
    if camera_id not in allowed:
        reject(403, "CAMERA_ACCESS_DENIED", "This operator cannot search that camera.")


def validate_role(role: str) -> str:
    if role not in ROLES:
        reject(400, "INVALID_ROLE", "Role must be admin, investigator, analyst, or viewer.")
    return role


def apply_role_change(db: Session, actor: User, target: User, role: str, confirm: bool) -> None:
    role = validate_role(role)
    if role == target.role:
        return
    if role == "admin" and not confirm:
        reject(400, "CONFIRMATION_REQUIRED", "Type confirmation before granting administrator authority.")
    if actor.id == target.id and role != "admin" and not confirm:
        reject(400, "CONFIRMATION_REQUIRED", "Confirm before changing your own role.")
    protect_last_admin(db, target, new_role=role)
    target.role = role
    target.updated_at = datetime.utcnow()


def camera_evidence_counts(db: Session, camera_id: str) -> dict[str, int]:
    video_ids = [row.id for row in db.query(Video.id).filter(Video.camera_id == camera_id).all()]
    detections = transcripts = events = 0
    if video_ids:
        detections = db.query(DetectedObject).filter(DetectedObject.video_id.in_(video_ids)).count()
        transcripts = db.query(AudioTranscript).filter(AudioTranscript.video_id.in_(video_ids)).count()
        events = db.query(VideoEvent).filter(VideoEvent.video_id.in_(video_ids)).count()
    transitions = db.query(CameraTransition).filter(
        or_(CameraTransition.source_camera_id == camera_id, CameraTransition.target_camera_id == camera_id)
    ).count()
    return {
        "videos": len(video_ids),
        "detections": detections,
        "transcripts": transcripts,
        "events": events,
        "transitions": transitions,
    }


def delete_camera_evidence(db, qdrant, camera_id: str) -> dict:
    """Remove evidence for one camera. Other cameras and the vector collection stay."""
    counts = camera_evidence_counts(db, camera_id)
    video_ids = [row.id for row in db.query(Video.id).filter(Video.camera_id == camera_id).all()]
    try:
        from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

        qdrant.delete(
            collection_name="video_frames",
            points_selector=FilterSelector(
                filter=Filter(must=[FieldCondition(key="camera_id", match=MatchValue(value=camera_id))])
            ),
        )
    except Exception:
        reject(502, "VECTOR_CLEANUP_FAILED", "Vector cleanup failed. Evidence records were left in place.")

    file_errors = []
    removed_files = []
    for video_id in video_ids:
        for path in glob.glob(f"uploads/{video_id}.*") + glob.glob(f"uploads/cache/*{video_id}*"):
            try:
                os.remove(path)
                removed_files.append(os.path.basename(path))
            except OSError:
                file_errors.append(os.path.basename(path))

    if video_ids:
        db.query(DetectedObject).filter(DetectedObject.video_id.in_(video_ids)).delete(synchronize_session=False)
        db.query(AudioTranscript).filter(AudioTranscript.video_id.in_(video_ids)).delete(synchronize_session=False)
        db.query(VideoEvent).filter(VideoEvent.video_id.in_(video_ids)).delete(synchronize_session=False)
        db.query(Video).filter(Video.id.in_(video_ids)).delete(synchronize_session=False)
    db.query(CameraTransition).filter(
        or_(CameraTransition.source_camera_id == camera_id, CameraTransition.target_camera_id == camera_id)
    ).delete(synchronize_session=False)
    db.commit()
    result = {**counts, "files_removed": len(removed_files), "files_failed": file_errors}
    if file_errors:
        reject(502, "DATABASE_OPERATION_FAILED", "Evidence rows were removed, but some files could not be deleted.")
    return result


def cleanup_expired_challenges(db: Session) -> dict[str, int]:
    now = datetime.utcnow()
    login_deleted = db.query(LoginChallenge).filter(LoginChallenge.expires_at < now).delete(synchronize_session=False)
    email_deleted = (
        db.query(EmailVerificationChallenge)
        .filter(EmailVerificationChallenge.expires_at < now)
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"login_challenges": int(login_deleted or 0), "email_challenges": int(email_deleted or 0)}


def deactivate_face(db: Session, user: User) -> FaceProfile:
    profile = (
        db.query(FaceProfile)
        .filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True))
        .first()
    )
    if profile is None:
        reject(404, "FACE_PROFILE_NOT_FOUND", "No active Face ID is enrolled for this operator.")
    profile.is_active = False
    profile.updated_at = datetime.utcnow()
    db.commit()
    return profile
