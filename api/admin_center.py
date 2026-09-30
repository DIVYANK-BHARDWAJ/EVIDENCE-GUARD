"""Administrator control center. Every route checks the database role."""

from __future__ import annotations

import os
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.orm import Session

from api.auth import get_db, log_action, require_admin
from api.dependencies import get_qdrant
from api.face_auth import enroll_face
from common.models import AuditLog, Camera, DeletedAccountTombstone, FaceEnrollmentRequest, FaceProfile, User, UserCameraAccess, Video
from services.account_security import mask_email
from services.admin_ops import (
    apply_role_change,
    camera_evidence_counts,
    camera_or_404,
    cleanup_expired_challenges,
    deactivate_face,
    delete_camera_evidence,
    normalize_camera_id,
    normalize_permissions,
    protect_last_admin,
    reject,
)

router = APIRouter(prefix="/admin", tags=["admin"])


class CameraCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    camera_id: str
    name: str
    description: str = ""
    location_label: str = ""


class CameraUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    description: str | None = None
    location_label: str | None = None


class CameraAccessItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    camera_id: str
    permissions: list[str]


class CameraAccessUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cameras: list[CameraAccessItem]


class PurgeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: str


def _user_or_404(db: Session, user_id: int) -> User:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        reject(404, "USER_NOT_FOUND", "Operator not found.")
    return user


def _operator_row(user: User, enrolled: bool, face_request_id: str | None = None) -> dict:
    return {
        "user_id": user.id,
        "full_name": user.full_name,
        "username": user.username,
        "email": mask_email(user.email) if user.email else None,
        "role": user.role,
        "requested_role": user.requested_role,
        "approved_at": user.approved_at.isoformat() if user.approved_at else None,
        "account_status": user.account_status or "active",
        "email_verified": bool(user.email_verified),
        "face_enrolled": enrolled,
        "face_request_id": face_request_id,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "suspended_at": user.suspended_at.isoformat() if getattr(user, "suspended_at", None) else None,
    }


@router.get("/overview")
def overview(admin: User = Depends(require_admin), db: Session = Depends(get_db), qdrant=Depends(get_qdrant)):
    status_rows = db.query(User.account_status).all()
    pending = sum(1 for (name,) in status_rows if name in {"pending_email_verification", "pending_approval"})
    active_users = sum(1 for (name,) in status_rows if (name or "active") == "active")
    vectors = None
    qdrant_connected = False
    try:
        info = qdrant.get_collection("video_frames")
        vectors = getattr(info, "points_count", None)
        qdrant_connected = True
    except Exception:
        qdrant_connected = False
    redis_connected = False
    redis_url = os.getenv("REDIS_URL", "")
    if redis_url:
        try:
            import redis

            redis_connected = bool(redis.Redis.from_url(redis_url).ping())
        except Exception:
            redis_connected = False
    postgres_connected = True
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        postgres_connected = False
    return {
        "operators": db.query(User).count(),
        "operators_active": active_users,
        "pending_accounts": pending,
        "face_profiles": db.query(FaceProfile).filter(FaceProfile.is_active.is_(True)).count(),
        "pending_face_requests": db.query(FaceEnrollmentRequest).filter(FaceEnrollmentRequest.status == "pending").count(),
        "cameras": db.query(Camera).count(),
        "videos": db.query(Video).count(),
        "vector_records": vectors,
        "postgres": "connected" if postgres_connected else "unavailable",
        "qdrant": "connected" if qdrant_connected else "unavailable",
        "redis": "connected" if redis_connected else "unavailable",
    }


@router.get("/deleted-accounts")
def deleted_accounts(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.query(DeletedAccountTombstone).order_by(DeletedAccountTombstone.deleted_at.desc()).limit(100).all()
    return [
        {
            "id": row.id,
            "deleted_at": row.deleted_at.isoformat() if row.deleted_at else None,
            "deleted_by": row.deleted_by_username,
            "original_role": row.original_role,
            "superseded": row.superseded_at is not None,
        }
        for row in rows
    ]


def _pending_face_ids(db: Session) -> dict[int, str]:
    return {
        row.user_id: row.request_id
        for row in db.query(FaceEnrollmentRequest).filter(FaceEnrollmentRequest.status == "pending").all()
    }


@router.get("/users")
def list_users(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    enrolled = {row.user_id for row in db.query(FaceProfile.user_id).filter(FaceProfile.is_active.is_(True)).all()}
    pending_faces = _pending_face_ids(db)
    return [
        _operator_row(user, user.id in enrolled, pending_faces.get(user.id))
        for user in db.query(User).order_by(User.username).all()
    ]


@router.get("/users/{user_id}")
def user_detail(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = _user_or_404(db, user_id)
    profile = db.query(FaceProfile).filter(FaceProfile.user_id == user.id, FaceProfile.is_active.is_(True)).first()
    access = (
        db.query(UserCameraAccess, Camera)
        .join(Camera, Camera.id == UserCameraAccess.camera_id)
        .filter(UserCameraAccess.user_id == user.id)
        .all()
    )
    pending_face = (
        db.query(FaceEnrollmentRequest)
        .filter(FaceEnrollmentRequest.user_id == user.id, FaceEnrollmentRequest.status == "pending")
        .first()
    )
    row = _operator_row(user, profile is not None, pending_face.request_id if pending_face else None)
    row["face_model"] = profile.model_name if profile else None
    row["face_enrolled_at"] = profile.updated_at.isoformat() if profile and profile.updated_at else None
    row["cameras"] = [
        {"camera_id": camera.camera_id, "name": camera.name, "permissions": access_row.permission.split(",")}
        for access_row, camera in access
    ]
    return row


@router.put("/users/{user_id}/cameras")
def set_camera_access(
    user_id: int,
    body: CameraAccessUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = _user_or_404(db, user_id)
    db.query(UserCameraAccess).filter(UserCameraAccess.user_id == user.id).delete(synchronize_session=False)
    granted = []
    for item in body.cameras:
        camera = camera_or_404(db, normalize_camera_id(item.camera_id))
        permission = normalize_permissions(item.permissions)
        db.add(UserCameraAccess(
            user_id=user.id,
            camera_id=camera.id,
            permission=permission,
            created_by=admin.username,
        ))
        granted.append(camera.camera_id)
    db.commit()
    log_action(db, admin.username, "camera_access_changed", f"{user.username} {','.join(granted)}")
    return {"username": user.username, "cameras": granted}


@router.post("/users/{user_id}/face/enroll")
async def admin_enroll_face(
    user_id: int,
    consent: str = Form(...),
    replace: str = Form("true"),
    samples: list[UploadFile] = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    return await enroll_face(
        user_id=user_id,
        consent=consent,
        samples=samples,
        replace=replace,
        admin=admin,
        db=db,
    )


@router.delete("/users/{user_id}/face")
def admin_remove_face(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = _user_or_404(db, user_id)
    deactivate_face(db, user)
    log_action(db, admin.username, "face_removed", user.username)
    return {"username": user.username, "enrolled": False}


@router.post("/users/{user_id}/purge")
def purge_operator(user_id: int, body: PurgeBody, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = _user_or_404(db, user_id)
    if body.confirmation != f"PURGE {user.username}":
        reject(400, "DELETE_CONFIRMATION_REQUIRED", "Type the purge confirmation exactly.")
    if user.id == admin.id:
        reject(400, "INVALID_ACTION", "You cannot purge your own operator account.")
    protect_last_admin(db, user, disabling=True)
    username = user.username
    db.delete(user)
    db.commit()
    log_action(db, admin.username, "admin_user_disabled", f"purged {username}")
    return {"status": "purged", "username": username}


@router.get("/cameras")
def list_cameras(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    payload = []
    for camera in db.query(Camera).order_by(Camera.camera_id).all():
        counts = camera_evidence_counts(db, camera.camera_id)
        latest = (
            db.query(Video.uploaded_at)
            .filter(Video.camera_id == camera.camera_id)
            .order_by(Video.uploaded_at.desc())
            .first()
        )
        payload.append({
            "camera_id": camera.camera_id,
            "name": camera.name,
            "description": camera.description or "",
            "location_label": camera.location_label or "",
            "status": "active" if camera.is_active and camera.status == "active" else "inactive",
            "videos": counts["videos"],
            "detections": counts["detections"],
            "transcripts": counts["transcripts"],
            "last_activity": latest[0].isoformat() if latest and latest[0] else None,
        })
    return payload


@router.post("/cameras", status_code=201)
def create_camera(body: CameraCreate, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    camera_id = normalize_camera_id(body.camera_id)
    name = body.name.strip()
    if not name or len(name) > 120:
        reject(400, "INVALID_CAMERA", "Camera name is required.")
    if db.query(Camera).filter(Camera.camera_id == camera_id).first():
        reject(409, "CAMERA_ALREADY_EXISTS", "That camera ID is already registered.")
    camera = Camera(
        camera_id=camera_id,
        name=name,
        description=body.description.strip() or None,
        location_label=body.location_label.strip() or None,
        status="active",
        is_active=True,
        created_by=admin.username,
    )
    db.add(camera)
    db.commit()
    log_action(db, admin.username, "camera_created", f"{camera_id} {name}")
    return {"camera_id": camera.camera_id, "name": camera.name, "status": "active"}


@router.patch("/cameras/{camera_id}")
def update_camera(camera_id: str, body: CameraUpdate, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    camera = camera_or_404(db, camera_id)
    if body.name is not None:
        name = body.name.strip()
        if not name:
            reject(400, "INVALID_CAMERA", "Camera name is required.")
        camera.name = name
    if body.description is not None:
        camera.description = body.description.strip() or None
    if body.location_label is not None:
        camera.location_label = body.location_label.strip() or None
    camera.updated_at = datetime.utcnow()
    db.commit()
    log_action(db, admin.username, "camera_updated", camera.camera_id)
    return {"camera_id": camera.camera_id, "name": camera.name, "status": camera.status}


@router.post("/cameras/{camera_id}/deactivate")
def deactivate_camera(camera_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    camera = camera_or_404(db, camera_id)
    camera.status = "inactive"
    camera.is_active = False
    camera.updated_at = datetime.utcnow()
    db.commit()
    log_action(db, admin.username, "camera_deactivated", camera.camera_id)
    return {"camera_id": camera.camera_id, "status": "inactive"}


@router.post("/cameras/{camera_id}/reactivate")
def reactivate_camera(camera_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    camera = camera_or_404(db, camera_id)
    camera.status = "active"
    camera.is_active = True
    camera.updated_at = datetime.utcnow()
    db.commit()
    log_action(db, admin.username, "camera_updated", f"reactivated {camera.camera_id}")
    return {"camera_id": camera.camera_id, "status": "active"}


@router.delete("/cameras/{camera_id}")
def delete_camera(
    camera_id: str,
    confirmation: str = Query(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    camera = camera_or_404(db, camera_id)
    if confirmation != camera.camera_id:
        reject(400, "DELETE_CONFIRMATION_REQUIRED", "Type the camera ID to delete the registry record.")
    preserved = camera_evidence_counts(db, camera.camera_id)["videos"]
    db.delete(camera)
    db.commit()
    log_action(db, admin.username, "camera_deleted", f"{camera_id} evidence_preserved={preserved}")
    return {"camera_id": camera_id, "deleted": True, "evidence_preserved": preserved}


@router.delete("/cameras/{camera_id}/evidence")
def delete_evidence(
    camera_id: str,
    confirmation: str = Query(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    qdrant=Depends(get_qdrant),
):
    camera = camera_or_404(db, camera_id)
    expected = f"DELETE {camera.camera_id}"
    if confirmation != expected:
        reject(400, "DELETE_CONFIRMATION_REQUIRED", f"Type {expected} to remove this camera's evidence.")
    result = delete_camera_evidence(db, qdrant, camera.camera_id)
    log_action(db, admin.username, "camera_evidence_deleted", f"{camera.camera_id} videos={result['videos']}")
    return {"camera_id": camera.camera_id, **result}


@router.get("/audit")
def audit_log(
    action: str | None = None,
    operator: str | None = None,
    camera: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    query = db.query(AuditLog)
    if action:
        query = query.filter(AuditLog.action == action)
    if operator:
        query = query.filter(AuditLog.username == operator)
    if camera:
        query = query.filter(AuditLog.detail.contains(camera))
    if start:
        query = query.filter(AuditLog.created_at >= start)
    if end:
        query = query.filter(AuditLog.created_at <= end)
    rows = query.order_by(AuditLog.created_at.desc()).limit(200).all()
    return [
        {
            "id": row.id,
            "time": row.created_at.isoformat() if row.created_at else None,
            "admin": row.username,
            "action": row.action,
            "detail": row.detail or "",
        }
        for row in rows
    ]


@router.post("/cleanup/auth-challenges")
def cleanup_auth(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    removed = cleanup_expired_challenges(db)
    log_action(
        db,
        admin.username,
        "expired_auth_cleanup",
        f"login={removed['login_challenges']} email={removed['email_challenges']}",
    )
    return removed
