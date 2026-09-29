from fastapi import HTTPException
from sqlalchemy.orm import Session

from common.models import User, UserScope, Video


def camera_ids_for_user(db: Session, user: User) -> set[str] | None:
    """Return allowed camera IDs, or None when the user has no camera grants (global access)."""
    rows = (
        db.query(UserScope)
        .filter(UserScope.username == user.username, UserScope.scope_type == "camera")
        .all()
    )
    if not rows:
        return None
    return {row.scope_id for row in rows}


def case_ids_for_user(db: Session, user: User) -> set[str] | None:
    rows = (
        db.query(UserScope)
        .filter(UserScope.username == user.username, UserScope.scope_type == "case")
        .all()
    )
    if not rows:
        return None
    return {row.scope_id for row in rows}


def case_is_authorized(db: Session, user: User, case_id: str | None) -> bool:
    allowed = case_ids_for_user(db, user)
    if allowed is None:
        return True
    if not case_id:
        return False
    return case_id in allowed


def camera_is_authorized(db: Session, user: User, camera_id: str | None) -> bool:
    allowed = camera_ids_for_user(db, user)
    if allowed is None:
        return True
    if not camera_id:
        return False
    return camera_id in allowed


def require_video_readable(db: Session, user: User, video: Video | None) -> Video:
    if video is None:
        raise HTTPException(status_code=404, detail="Video not found")
    if not camera_is_authorized(db, user, video.camera_id):
        raise HTTPException(status_code=403, detail="Not authorized for this camera")
    return video


def filter_hits_by_scope(db: Session, user: User, hits: list[dict]) -> list[dict]:
    allowed = camera_ids_for_user(db, user)
    if allowed is None:
        return hits
    return [hit for hit in hits if hit.get("camera_id") in allowed]
