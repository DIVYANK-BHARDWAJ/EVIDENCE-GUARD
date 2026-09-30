"""Evidence notes linked to a full Video.id and a normalized timestamp."""

from __future__ import annotations

import math
import re
import uuid
from datetime import datetime

from sqlalchemy import or_
from sqlalchemy.orm import Session

from api.access import camera_ids_for_user, camera_is_authorized
from common.models import EvidenceNote, User, Video
from core.media_probe import find_upload, probe_media

VIDEO_ID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
TITLE_LIMIT = 120
CONTENT_LIMIT = 5000
_PART = re.compile(r"^\d+(?:\.\d+)?$")


class NoteError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message


def parse_note_timestamp(value) -> float:
    """Accept seconds, MM:SS, or HH:MM:SS and return seconds."""
    if isinstance(value, bool) or value is None:
        raise NoteError(400, "INVALID_TIMESTAMP", "Enter a timestamp in seconds, MM:SS, or HH:MM:SS.")
    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        text = str(value).strip()
        if not text:
            raise NoteError(400, "INVALID_TIMESTAMP", "Enter a timestamp in seconds, MM:SS, or HH:MM:SS.")
        if ":" in text:
            parts = text.split(":")
            if len(parts) < 2 or len(parts) > 3 or any(not _PART.match(part) for part in parts):
                raise NoteError(400, "INVALID_TIMESTAMP", "Enter a timestamp in seconds, MM:SS, or HH:MM:SS.")
            seconds = 0.0
            for part in parts:
                seconds = seconds * 60 + float(part)
        elif not _PART.match(text):
            raise NoteError(400, "INVALID_TIMESTAMP", "Enter a timestamp in seconds, MM:SS, or HH:MM:SS.")
        else:
            seconds = float(text)
    if not math.isfinite(seconds) or seconds < 0:
        raise NoteError(400, "INVALID_TIMESTAMP", "Timestamp must be zero or greater.")
    return seconds


def format_timestamp(seconds: float) -> str:
    whole = max(0, int(float(seconds)))
    hours, remainder = divmod(whole, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def clean_text(value: str | None, *, limit: int, required: bool, label: str) -> str | None:
    text = (value or "").replace("\x00", "").strip()
    if required and not text:
        raise NoteError(400, "NOTE_REQUIRED", f"{label} is required.")
    if len(text) > limit:
        raise NoteError(400, "NOTE_TOO_LONG", f"{label} must be {limit} characters or fewer.")
    return text or None


def video_for_note(db: Session, user: User, video_id: str) -> Video:
    if not VIDEO_ID_PATTERN.match(video_id or ""):
        raise NoteError(400, "INVALID_VIDEO_ID", "Invalid video ID.")
    video = db.query(Video).filter(Video.id == video_id).first()
    if video is None or (video.status or "") == "deleted":
        raise NoteError(404, "VIDEO_NOT_FOUND", "Video not found.")
    if user.role != "admin" and not camera_is_authorized(db, user, video.camera_id):
        raise NoteError(403, "VIDEO_ACCESS_DENIED", "You cannot annotate this video.")
    return video


def ensure_duration(db: Session, video: Video) -> float | None:
    stored = video.duration_seconds
    if stored is not None and stored > 0:
        return float(stored)
    path = find_upload(video.id)
    if not path:
        return None
    try:
        probed = probe_media(path)
    except Exception:
        return None
    if not probed.get("ok"):
        return None
    try:
        duration = float(probed.get("duration") or 0)
    except (TypeError, ValueError):
        return None
    if duration <= 0:
        return None
    video.duration_seconds = duration
    db.commit()
    return duration


def _check_range(seconds: float, duration: float | None) -> None:
    if duration is not None and seconds > duration + 0.05:
        raise NoteError(
            400,
            "TIMESTAMP_OUT_OF_RANGE",
            f"Timestamp {format_timestamp(seconds)} is past the video duration {format_timestamp(duration)}.",
        )


def _owns(user: User, note: EvidenceNote) -> bool:
    return user.role == "admin" or note.created_by_user_id == user.id or note.created_by_username == user.username


def _public(note: EvidenceNote, camera_id: str | None, user: User) -> dict:
    return {
        "note_id": note.note_id,
        "video_id": note.video_id,
        "camera_id": camera_id,
        "timestamp_seconds": note.timestamp_seconds,
        "timestamp_display": format_timestamp(note.timestamp_seconds),
        "title": note.title,
        "content": note.content,
        "created_by": note.created_by_username,
        "created_at": note.created_at.isoformat() if note.created_at else None,
        "updated_at": note.updated_at.isoformat() if note.updated_at else None,
        "can_edit": _owns(user, note),
    }


def _load(db: Session, user: User, note_id: str) -> tuple[EvidenceNote, Video]:
    note = db.query(EvidenceNote).filter(EvidenceNote.note_id == note_id, EvidenceNote.is_deleted.is_(False)).first()
    if note is None:
        raise NoteError(404, "NOTE_NOT_FOUND", "Note not found.")
    video = video_for_note(db, user, note.video_id)
    return note, video


def create_note(db: Session, user: User, body: dict) -> dict:
    video = video_for_note(db, user, str(body.get("video_id") or "").strip())
    seconds = parse_note_timestamp(body.get("timestamp"))
    _check_range(seconds, ensure_duration(db, video))
    title = clean_text(body.get("title"), limit=TITLE_LIMIT, required=False, label="Title")
    content = clean_text(body.get("content"), limit=CONTENT_LIMIT, required=True, label="Note")
    note = EvidenceNote(
        note_id=str(uuid.uuid4()),
        video_id=video.id,
        timestamp_seconds=seconds,
        title=title,
        content=content,
        created_by_user_id=user.id,
        created_by_username=user.username,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        is_deleted=False,
    )
    db.add(note)
    db.commit()
    db.refresh(note)
    return _public(note, video.camera_id, user)


def update_note(db: Session, user: User, note_id: str, body: dict) -> dict:
    note, video = _load(db, user, note_id)
    if not _owns(user, note):
        raise NoteError(403, "NOTE_FORBIDDEN", "You can only edit your own notes.")
    if body.get("video_id") and str(body.get("video_id")).strip() != note.video_id:
        raise NoteError(400, "VIDEO_ID_IMMUTABLE", "A note stays on the video it was created for.")
    if "timestamp" in body and body.get("timestamp") is not None:
        seconds = parse_note_timestamp(body.get("timestamp"))
        _check_range(seconds, ensure_duration(db, video))
        note.timestamp_seconds = seconds
    if "title" in body:
        note.title = clean_text(body.get("title"), limit=TITLE_LIMIT, required=False, label="Title")
    if "content" in body:
        note.content = clean_text(body.get("content"), limit=CONTENT_LIMIT, required=True, label="Note")
    note.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(note)
    return _public(note, video.camera_id, user)


def delete_note(db: Session, user: User, note_id: str) -> dict:
    note, _video = _load(db, user, note_id)
    if not _owns(user, note):
        raise NoteError(403, "NOTE_FORBIDDEN", "You can only delete your own notes.")
    note.is_deleted = True
    note.deleted_at = datetime.utcnow()
    note.deleted_by_username = user.username
    note.updated_at = datetime.utcnow()
    db.commit()
    return {"note_id": note.note_id, "video_id": note.video_id, "is_deleted": True}


def list_notes(
    db: Session,
    user: User,
    *,
    video_id: str | None = None,
    created_by: str | None = None,
    camera: str | None = None,
    start_ts: float | None = None,
    end_ts: float | None = None,
    q: str | None = None,
) -> list[dict]:
    query = (
        db.query(EvidenceNote, Video)
        .join(Video, Video.id == EvidenceNote.video_id)
        .filter(EvidenceNote.is_deleted.is_(False))
    )
    if user.role != "admin":
        allowed = camera_ids_for_user(db, user)
        if allowed is not None:
            query = query.filter(Video.camera_id.in_(allowed))
    if video_id:
        token = video_id.strip().removesuffix("...")
        if VIDEO_ID_PATTERN.match(token):
            video_for_note(db, user, token)
            query = query.filter(EvidenceNote.video_id == token)
        elif len(token) >= 4:
            query = query.filter(EvidenceNote.video_id.ilike(f"{token}%"))
        else:
            raise NoteError(400, "INVALID_VIDEO_ID", "Enter a video ID or the start of one.")
    if created_by:
        query = query.filter(EvidenceNote.created_by_username == created_by.strip())
    if camera:
        query = query.filter(Video.camera_id == camera.strip())
    if start_ts is not None:
        query = query.filter(EvidenceNote.timestamp_seconds >= start_ts)
    if end_ts is not None:
        query = query.filter(EvidenceNote.timestamp_seconds <= end_ts)
    if q:
        term = f"%{q.strip()}%"
        query = query.filter(or_(EvidenceNote.title.ilike(term), EvidenceNote.content.ilike(term)))
    rows = query.order_by(EvidenceNote.timestamp_seconds.asc(), EvidenceNote.created_at.asc()).all()
    return [_public(note, video.camera_id, user) for note, video in rows]


def notes_for_video(db: Session, user: User, video_id: str) -> list[dict]:
    return list_notes(db, user, video_id=video_id)


def check_video(db: Session, user: User, video_id: str) -> dict:
    video = video_for_note(db, user, video_id.strip())
    duration = ensure_duration(db, video)
    return {
        "video_id": video.id,
        "camera_id": video.camera_id,
        "status": video.status,
        "duration_seconds": duration,
        "duration_display": None if duration is None else format_timestamp(duration),
    }
