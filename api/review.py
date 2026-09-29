from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.access import camera_is_authorized, case_is_authorized, require_video_readable
from api.auth import get_current_user, get_db, log_action
from api.permissions import require_permission, user_has_permission
from common.models import (
    ClipBookmark,
    ComparisonSession,
    ReviewNote,
    SavedSearch,
    User,
    UserScope,
    Video,
)

router = APIRouter(prefix="/review", tags=["review"])

COMPARISON_DISCLAIMER = (
    "Comparison is a review aid. It does not identify a person and must not be "
    "treated as an investigative conclusion."
)
NOTE_DISCLAIMER = (
    "Private review notes are not evidence metadata and are not an investigative conclusion."
)


class ClipRef(BaseModel):
    video_id: str
    start_ts: float = Field(..., ge=0)
    end_ts: float
    source_ts: float = Field(..., ge=0)
    camera_id: Optional[str] = None


class CompareRequest(BaseModel):
    clips: list[ClipRef]
    case_id: Optional[str] = None


class SavedSearchIn(BaseModel):
    query_text: str
    camera_id: Optional[str] = None
    object_label: Optional[str] = None
    start_ts: Optional[float] = None
    end_ts: Optional[float] = None


class BookmarkIn(BaseModel):
    video_id: str
    camera_id: Optional[str] = None
    start_ts: float = Field(..., ge=0)
    end_ts: float
    source_ts: float = Field(..., ge=0)


class NoteIn(BaseModel):
    video_id: str
    timestamp: float = Field(..., ge=0)
    body: str


class ScopeIn(BaseModel):
    username: str
    scope_type: str
    scope_id: str


def _clip_payload(ref: ClipRef, video: Video) -> dict:
    duration = max(0.0, ref.end_ts - ref.start_ts)
    return {
        "video_id": video.id,
        "camera_id": video.camera_id,
        "source_timestamp": ref.source_ts,
        "start_ts": ref.start_ts,
        "end_ts": ref.end_ts,
        "duration": duration,
        "clip_url": f"/videos/{video.id}/clip?start={ref.start_ts}&end={ref.end_ts}",
    }


def _load_authorized_video(db: Session, user: User, ref: ClipRef) -> Video:
    video = db.query(Video).filter(Video.id == ref.video_id).first()
    video = require_video_readable(db, user, video)
    if ref.camera_id and video.camera_id and ref.camera_id != video.camera_id:
        raise HTTPException(status_code=403, detail="Clip camera does not match the authorized video")
    if not camera_is_authorized(db, user, video.camera_id):
        raise HTTPException(status_code=403, detail="Not authorized for this camera")
    return video


@router.post("/compare")
def compare_clips(
    body: CompareRequest,
    user: User = Depends(require_permission("evidence.compare")),
    db: Session = Depends(get_db),
):
    if len(body.clips) != 2:
        raise HTTPException(status_code=400, detail="Select exactly two authorized clips")
    left_ref, right_ref = body.clips
    if left_ref.end_ts <= left_ref.start_ts or right_ref.end_ts <= right_ref.start_ts:
        raise HTTPException(status_code=400, detail="Each clip needs a positive duration")

    if body.case_id and not case_is_authorized(db, user, body.case_id):
        raise HTTPException(status_code=403, detail="Not authorized for this case")

    left_video = _load_authorized_video(db, user, left_ref)
    right_video = _load_authorized_video(db, user, right_ref)

    session = ComparisonSession(
        username=user.username,
        left_video_id=left_video.id,
        left_camera_id=left_video.camera_id,
        left_start_ts=left_ref.start_ts,
        left_end_ts=left_ref.end_ts,
        left_source_ts=left_ref.source_ts,
        right_video_id=right_video.id,
        right_camera_id=right_video.camera_id,
        right_start_ts=right_ref.start_ts,
        right_end_ts=right_ref.end_ts,
        right_source_ts=right_ref.source_ts,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    log_action(
        db,
        user.username,
        "comparison_session",
        f"id={session.id} left={left_video.id}@{left_ref.source_ts} right={right_video.id}@{right_ref.source_ts}",
    )
    payload = {
        "session_id": session.id,
        "disclaimer": COMPARISON_DISCLAIMER,
        "identity_inference": False,
        "confirmed_identity": False,
        "left": _clip_payload(left_ref, left_video),
        "right": _clip_payload(right_ref, right_video),
    }
    if body.case_id:
        payload["case_id"] = body.case_id
    if user_has_permission(db, user, "observation.review"):
        from services.casework import build_match_signals

        payload["match_signals"] = {
            "left": build_match_signals(db, user, left_video, left_ref.source_ts, payload["left"]["duration"]),
            "right": build_match_signals(db, user, right_video, right_ref.source_ts, payload["right"]["duration"]),
        }
    return payload


@router.get("/saved-searches")
def list_saved_searches(
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(SavedSearch)
        .filter(SavedSearch.username == user.username)
        .order_by(SavedSearch.created_at.desc())
        .all()
    )
    return {
        "searches": [
            {
                "id": row.id,
                "query_text": row.query_text,
                "camera_id": row.camera_id,
                "object_label": row.object_label,
                "start_ts": row.start_ts,
                "end_ts": row.end_ts,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]
    }


@router.post("/saved-searches", status_code=201)
def save_search(
    body: SavedSearchIn,
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
):
    query_text = body.query_text.strip()
    if not query_text:
        raise HTTPException(status_code=400, detail="Query text is required")
    if body.camera_id and not camera_is_authorized(db, user, body.camera_id):
        raise HTTPException(status_code=403, detail="Not authorized for this camera")
    row = SavedSearch(
        username=user.username,
        query_text=query_text,
        camera_id=body.camera_id,
        object_label=body.object_label,
        start_ts=body.start_ts,
        end_ts=body.end_ts,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    log_action(db, user.username, "saved_search", f"id={row.id} q={query_text!r}")
    return {"id": row.id, "query_text": row.query_text}


@router.delete("/saved-searches/{search_id}", status_code=204)
def delete_saved_search(
    search_id: int,
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
):
    row = db.query(SavedSearch).filter(SavedSearch.id == search_id, SavedSearch.username == user.username).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Saved search not found")
    db.delete(row)
    db.commit()
    log_action(db, user.username, "saved_search_delete", f"id={search_id}")


@router.get("/bookmarks")
def list_bookmarks(
    user: User = Depends(require_permission("evidence.bookmark")),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(ClipBookmark)
        .filter(ClipBookmark.username == user.username)
        .order_by(ClipBookmark.created_at.desc())
        .all()
    )
    return {
        "bookmarks": [
            {
                "id": row.id,
                "video_id": row.video_id,
                "camera_id": row.camera_id,
                "start_ts": row.start_ts,
                "end_ts": row.end_ts,
                "source_ts": row.source_ts,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]
    }


@router.post("/bookmarks", status_code=201)
def create_bookmark(
    body: BookmarkIn,
    user: User = Depends(require_permission("evidence.bookmark")),
    db: Session = Depends(get_db),
):
    if body.end_ts <= body.start_ts:
        raise HTTPException(status_code=400, detail="Bookmark clip needs a positive duration")
    video = db.query(Video).filter(Video.id == body.video_id).first()
    require_video_readable(db, user, video)
    row = ClipBookmark(
        username=user.username,
        video_id=body.video_id,
        camera_id=video.camera_id or body.camera_id,
        start_ts=body.start_ts,
        end_ts=body.end_ts,
        source_ts=body.source_ts,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    log_action(db, user.username, "bookmark", f"id={row.id} video={body.video_id} ts={body.source_ts}")
    return {"id": row.id, "video_id": row.video_id}


@router.delete("/bookmarks/{bookmark_id}", status_code=204)
def delete_bookmark(
    bookmark_id: int,
    user: User = Depends(require_permission("evidence.bookmark")),
    db: Session = Depends(get_db),
):
    row = db.query(ClipBookmark).filter(ClipBookmark.id == bookmark_id, ClipBookmark.username == user.username).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Bookmark not found")
    db.delete(row)
    db.commit()
    log_action(db, user.username, "bookmark_delete", f"id={bookmark_id}")


@router.get("/notes")
def list_notes(
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(ReviewNote)
        .filter(ReviewNote.username == user.username)
        .order_by(ReviewNote.created_at.desc())
        .all()
    )
    return {
        "disclaimer": NOTE_DISCLAIMER,
        "notes": [
            {
                "id": row.id,
                "video_id": row.video_id,
                "timestamp": row.timestamp,
                "body": row.body,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ],
    }


@router.post("/notes", status_code=201)
def create_note(
    body: NoteIn,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    text = body.body.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Note text is required")
    video = db.query(Video).filter(Video.id == body.video_id).first()
    require_video_readable(db, user, video)
    row = ReviewNote(
        username=user.username,
        video_id=body.video_id,
        timestamp=body.timestamp,
        body=text,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    log_action(db, user.username, "review_note", f"id={row.id} video={body.video_id} ts={body.timestamp}")
    return {
        "id": row.id,
        "video_id": row.video_id,
        "timestamp": row.timestamp,
        "disclaimer": NOTE_DISCLAIMER,
        "metadata_modified": False,
    }


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(
    note_id: int,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    row = db.query(ReviewNote).filter(ReviewNote.id == note_id, ReviewNote.username == user.username).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Note not found")
    db.delete(row)
    db.commit()
    log_action(db, user.username, "review_note_delete", f"id={note_id}")


@router.post("/export")
def export_forbidden(user: User = Depends(get_current_user)):
    raise HTTPException(
        status_code=403 if user.role == "viewer" else 403,
        detail="Clip export, download, share, and report generation are not available to this role",
    )


@router.post("/scopes", status_code=201)
def assign_scope(
    body: ScopeIn,
    admin: User = Depends(require_permission("scope.manage")),
    db: Session = Depends(get_db),
):
    if body.scope_type not in ("camera", "case"):
        raise HTTPException(status_code=400, detail="scope_type must be camera or case")
    target = db.query(User).filter(User.username == body.username).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    row = UserScope(username=body.username, scope_type=body.scope_type, scope_id=body.scope_id.strip())
    db.add(row)
    db.commit()
    db.refresh(row)
    log_action(db, admin.username, "scope_grant", f"user={body.username} {body.scope_type}={body.scope_id}")
    return {"id": row.id, "username": row.username, "scope_type": row.scope_type, "scope_id": row.scope_id}
