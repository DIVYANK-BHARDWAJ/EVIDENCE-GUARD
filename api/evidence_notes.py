"""Authenticated evidence notes. The author always comes from the JWT."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.auth import get_db, log_action
from api.permissions import require_permission
from common.models import User
from services.evidence_notes import (
    NoteError,
    check_video,
    create_note,
    delete_note,
    list_notes,
    notes_for_video,
    update_note,
    _load,
)

router = APIRouter(tags=["evidence-notes"])


class NoteIn(BaseModel):
    video_id: str
    timestamp: str | float | int
    title: Optional[str] = None
    content: str


class NotePatch(BaseModel):
    timestamp: str | float | int | None = None
    title: Optional[str] = None
    content: Optional[str] = None
    video_id: Optional[str] = None


def _call(action):
    try:
        return action()
    except NoteError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc


@router.get("/notes")
def get_notes(
    video_id: Optional[str] = None,
    created_by: Optional[str] = None,
    camera: Optional[str] = None,
    start_ts: Optional[float] = None,
    end_ts: Optional[float] = None,
    q: Optional[str] = Query(None, max_length=200),
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    notes = _call(lambda: list_notes(
        db,
        user,
        video_id=video_id,
        created_by=created_by,
        camera=camera,
        start_ts=start_ts,
        end_ts=end_ts,
        q=q,
    ))
    return {"notes": notes, "label": "ANALYST NOTES"}


@router.post("/notes", status_code=201)
def post_note(
    body: NoteIn,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    saved = _call(lambda: create_note(db, user, body.model_dump()))
    log_action(
        db,
        user.username,
        "note_created",
        f"note={saved['note_id']} video={saved['video_id']} ts={saved['timestamp_seconds']}",
    )
    return saved


@router.patch("/notes/{note_id}")
def patch_note(
    note_id: str,
    body: NotePatch,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    payload = body.model_dump(exclude_unset=True)
    saved = _call(lambda: update_note(db, user, note_id, payload))
    log_action(
        db,
        user.username,
        "note_updated",
        f"note={saved['note_id']} video={saved['video_id']} ts={saved['timestamp_seconds']}",
    )
    return saved


@router.delete("/notes/{note_id}")
def remove_note(
    note_id: str,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    result = _call(lambda: delete_note(db, user, note_id))
    log_action(db, user.username, "note_deleted", f"note={result['note_id']} video={result['video_id']}")
    return result


@router.post("/notes/{note_id}/opened")
def open_note(
    note_id: str,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    note, _video = _call(lambda: _load(db, user, note_id))
    log_action(db, user.username, "note_opened", f"note={note.note_id} video={note.video_id} ts={note.timestamp_seconds}")
    return {"note_id": note.note_id, "video_id": note.video_id, "timestamp_seconds": note.timestamp_seconds}


@router.get("/videos/{video_id}/notes")
def get_video_notes(
    video_id: str,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    notes = _call(lambda: notes_for_video(db, user, video_id))
    return {"video_id": video_id, "notes": notes, "label": "ANALYST NOTES"}


@router.get("/videos/{video_id}/note-check")
def get_note_check(
    video_id: str,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    return _call(lambda: check_video(db, user, video_id))
