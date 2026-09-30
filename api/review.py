import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.access import camera_is_authorized, case_is_authorized, require_video_readable
from api.auth import get_current_user, get_db, log_action
from api.permissions import require_permission, user_has_permission
from common.models import (
    AudioTranscript,
    ClipBookmark,
    ComparisonSession,
    DetectedObject,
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
    start_ts: Optional[float] = Field(None, ge=0)
    end_ts: Optional[float] = None
    source_ts: Optional[float] = Field(None, ge=0)
    timestamp: Optional[float] = Field(None, ge=0)
    camera_id: Optional[str] = None
    score: Optional[float] = None


class CompareRequest(BaseModel):
    clips: list[ClipRef]
    case_id: Optional[str] = None


class SavedSearchIn(BaseModel):
    name: Optional[str] = None
    query_text: Optional[str] = None
    query: Optional[str] = None
    camera_id: Optional[str] = None
    object_label: Optional[str] = None
    start_ts: Optional[float] = Field(None, ge=0)
    end_ts: Optional[float] = Field(None, ge=0)
    reranker_backend: Optional[str] = None


class SavedSearchNameIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)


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


ALLOWED_RERANKERS = {"none", "rrf", "local", "anthropic"}
MAX_COMPARE_SECONDS = 60.0


def _api_error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _blank(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _clip_window(ref: ClipRef, video: Video) -> tuple[float, float, float]:
    source = ref.source_ts if ref.source_ts is not None else ref.timestamp
    if source is None or source < 0:
        raise _api_error(400, "INVALID_TIMESTAMP", "Each clip needs a valid timestamp.")
    duration = video.duration_seconds
    if duration is not None and source > float(duration) + 0.05:
        raise _api_error(400, "INVALID_TIMESTAMP", "Timestamp is past the end of this video.")
    if ref.start_ts is not None and ref.end_ts is not None:
        start = ref.start_ts
        end = ref.end_ts
    else:
        start = max(source - 5.0, 0.0)
        end = source + 5.0
    if duration is not None:
        end = min(end, float(duration))
    if end <= start:
        raise _api_error(400, "INVALID_TIMESTAMP", "Each clip needs a positive duration.")
    if end - start > MAX_COMPARE_SECONDS:
        raise _api_error(400, "INVALID_TIMESTAMP", "Clip duration is longer than the allowed window.")
    return start, end, source


def _evidence_signals(db: Session, video: Video, timestamp: float) -> dict:
    detections = (
        db.query(DetectedObject)
        .filter(DetectedObject.video_id == video.id)
        .all()
    )
    labels = []
    for row in detections:
        if row.timestamp is None or row.label is None:
            continue
        if abs(row.timestamp - timestamp) <= 2.0 and row.label not in labels:
            labels.append(row.label)
    transcripts = (
        db.query(AudioTranscript)
        .filter(AudioTranscript.video_id == video.id)
        .all()
    )
    snippet = None
    for row in transcripts:
        start = row.start_time or 0.0
        end = row.end_time if row.end_time is not None else start
        if start <= timestamp <= end or abs(start - timestamp) <= 2.0:
            text = (row.text or "").strip()
            if text:
                snippet = text[:180]
                break
    return {"objects": labels, "transcript_snippet": snippet}


def _clip_payload(video: Video, start: float, end: float, source: float, score: Optional[float], signals: dict) -> dict:
    return {
        "video_id": video.id,
        "camera_id": video.camera_id,
        "timestamp": source,
        "source_timestamp": source,
        "start": start,
        "end": end,
        "start_ts": start,
        "end_ts": end,
        "duration": end - start,
        "clip_url": f"/videos/{video.id}/clip?start={start}&end={end}",
        "score": score,
        "objects": signals["objects"],
        "transcript_snippet": signals["transcript_snippet"],
    }


def _load_authorized_video(db: Session, user: User, ref: ClipRef) -> Video:
    video = db.query(Video).filter(Video.id == ref.video_id).first()
    try:
        video = require_video_readable(db, user, video)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise _api_error(404, "VIDEO_NOT_FOUND", "Video not found") from exc
        if exc.status_code == 403:
            raise _api_error(403, "CLIP_ACCESS_DENIED", "Not authorized for this camera") from exc
        raise
    if (video.status or "").lower() in {"deleted", "removed"}:
        raise _api_error(404, "VIDEO_NOT_FOUND", "Video not found")
    if ref.camera_id and video.camera_id and ref.camera_id != video.camera_id:
        raise _api_error(403, "CLIP_ACCESS_DENIED", "Clip camera does not match the authorized video")
    if user.role != "admin" and not camera_is_authorized(db, user, video.camera_id):
        raise _api_error(403, "CLIP_ACCESS_DENIED", "Not authorized for this camera")
    return video


@router.post("/compare")
def compare_clips(
    body: CompareRequest,
    user: User = Depends(require_permission("evidence.compare")),
    db: Session = Depends(get_db),
):
    if len(body.clips) != 2:
        raise _api_error(400, "COMPARE_REQUIRES_EXACTLY_TWO_CLIPS", "Select exactly two authorized clips.")

    if body.case_id and not case_is_authorized(db, user, body.case_id):
        raise HTTPException(status_code=403, detail="Not authorized for this case")

    left_ref, right_ref = body.clips
    left_video = _load_authorized_video(db, user, left_ref)
    right_video = _load_authorized_video(db, user, right_ref)
    left_start, left_end, left_source = _clip_window(left_ref, left_video)
    right_start, right_end, right_source = _clip_window(right_ref, right_video)
    left_signals = _evidence_signals(db, left_video, left_source)
    right_signals = _evidence_signals(db, right_video, right_source)

    session = ComparisonSession(
        username=user.username,
        left_video_id=left_video.id,
        left_camera_id=left_video.camera_id,
        left_start_ts=left_start,
        left_end_ts=left_end,
        left_source_ts=left_source,
        right_video_id=right_video.id,
        right_camera_id=right_video.camera_id,
        right_start_ts=right_start,
        right_end_ts=right_end,
        right_source_ts=right_source,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    log_action(
        db,
        user.username,
        "comparison_session",
        f"id={session.id} left={left_video.id}@{left_source} right={right_video.id}@{right_source}",
    )
    log_action(
        db,
        user.username,
        "clip_comparison_started",
        f"id={session.id} left={left_video.id}@{left_source} right={right_video.id}@{right_source}",
    )
    left = _clip_payload(left_video, left_start, left_end, left_source, left_ref.score, left_signals)
    right = _clip_payload(right_video, right_start, right_end, right_source, right_ref.score, right_signals)
    payload = {
        "session_id": session.id,
        "disclaimer": COMPARISON_DISCLAIMER,
        "identity_inference": False,
        "confirmed_identity": False,
        "left": left,
        "right": right,
        "clips": [left, right],
    }
    if body.case_id:
        payload["case_id"] = body.case_id
    if user_has_permission(db, user, "observation.review"):
        from services.casework import build_match_signals

        payload["match_signals"] = {
            "left": build_match_signals(db, user, left_video, left_source, payload["left"]["duration"]),
            "right": build_match_signals(db, user, right_video, right_source, payload["right"]["duration"]),
        }
    return payload


def _saved_search_payload(row: SavedSearch) -> dict:
    return {
        "id": row.id,
        "search_id": row.search_id,
        "name": row.name,
        "query": row.query_text,
        "query_text": row.query_text,
        "camera_id": row.camera_id,
        "object_label": row.object_label,
        "start_ts": row.start_ts,
        "end_ts": row.end_ts,
        "reranker_backend": row.reranker_backend,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _owned_saved_search(db: Session, user: User, search_id: str) -> SavedSearch:
    token = (search_id or "").strip()
    row = db.query(SavedSearch).filter(SavedSearch.search_id == token).first()
    if row is None and token.isdigit():
        row = db.query(SavedSearch).filter(SavedSearch.id == int(token)).first()
    if row is None or (row.username != user.username and user.role != "admin"):
        raise HTTPException(status_code=404, detail={"code": "SEARCH_NOT_FOUND", "message": "Saved search not found"})
    return row


def _normalize_reranker(value: Optional[str]) -> Optional[str]:
    token = _blank(value)
    if token is None:
        return None
    token = token.lower()
    if token not in ALLOWED_RERANKERS:
        raise _api_error(400, "SEARCH_NOT_SAVED", "Reranker is not recognized.")
    return "none" if token == "rrf" else token


@router.get("/saved-searches")
def list_saved_searches(
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(SavedSearch)
        .filter(SavedSearch.username == user.username)
        .order_by(SavedSearch.created_at.desc(), SavedSearch.id.desc())
        .all()
    )
    changed = False
    for row in rows:
        if not row.search_id:
            row.search_id = str(uuid.uuid4())
            changed = True
    if changed:
        db.commit()
    return {"searches": [_saved_search_payload(row) for row in rows]}


@router.get("/saved-searches/{search_id}")
def get_saved_search(
    search_id: str,
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
):
    return _saved_search_payload(_owned_saved_search(db, user, search_id))


@router.post("/saved-searches", status_code=201)
def save_search(
    body: SavedSearchIn,
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
):
    query_text = _blank(body.query_text) or _blank(body.query)
    if not query_text:
        raise _api_error(400, "SEARCH_NOT_SAVED", "Enter a search query first.")
    camera_id = _blank(body.camera_id)
    object_label = _blank(body.object_label)
    if body.start_ts is not None and body.end_ts is not None and body.end_ts < body.start_ts:
        raise _api_error(400, "SEARCH_NOT_SAVED", "End time is before the start time.")
    if camera_id and user.role != "admin" and not camera_is_authorized(db, user, camera_id):
        raise _api_error(403, "CAMERA_ACCESS_DENIED", "Not authorized for this camera.")
    name = _blank(body.name)
    if name and len(name) > 120:
        raise _api_error(400, "SEARCH_NOT_SAVED", "Name is too long.")
    now = datetime.utcnow()
    row = SavedSearch(
        search_id=str(uuid.uuid4()),
        user_id=user.id,
        username=user.username,
        name=name,
        query_text=query_text,
        camera_id=camera_id,
        object_label=object_label,
        start_ts=body.start_ts,
        end_ts=body.end_ts,
        reranker_backend=_normalize_reranker(body.reranker_backend),
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    log_action(db, user.username, "saved_search", f"search_id={row.search_id}")
    log_action(db, user.username, "saved_search_created", f"search_id={row.search_id}")
    return _saved_search_payload(row)


@router.patch("/saved-searches/{search_id}")
def rename_saved_search(
    search_id: str,
    body: SavedSearchNameIn,
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
):
    row = _owned_saved_search(db, user, search_id)
    if user.role != "admin" and row.username != user.username:
        raise HTTPException(status_code=404, detail={"code": "SEARCH_NOT_FOUND", "message": "Saved search not found"})
    row.name = body.name.strip()
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return _saved_search_payload(row)


@router.post("/saved-searches/{search_id}/executed")
def mark_saved_search_executed(
    search_id: str,
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
):
    row = _owned_saved_search(db, user, search_id)
    if row.username != user.username and user.role != "admin":
        raise HTTPException(status_code=404, detail={"code": "SEARCH_NOT_FOUND", "message": "Saved search not found"})
    log_action(db, user.username, "saved_search_executed", f"search_id={row.search_id}")
    return _saved_search_payload(row)


@router.delete("/saved-searches/{search_id}", status_code=204)
def delete_saved_search(
    search_id: str,
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
):
    row = _owned_saved_search(db, user, search_id)
    if row.username != user.username and user.role != "admin":
        raise HTTPException(status_code=404, detail={"code": "SEARCH_NOT_FOUND", "message": "Saved search not found"})
    public_id = row.search_id or str(row.id)
    db.delete(row)
    db.commit()
    log_action(db, user.username, "saved_search_deleted", f"search_id={public_id}")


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
