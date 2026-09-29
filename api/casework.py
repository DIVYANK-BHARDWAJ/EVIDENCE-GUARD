from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.auth import get_current_user, get_db, log_action
from api.permissions import require_permission
from common.models import User
from services.casework import (
    CaseworkError,
    attach_timeline_clip,
    authorization_snapshot,
    build_match_signals,
    create_case_note,
    create_export,
    create_observation,
    download_export,
    download_report,
    generate_report,
    grant_permission,
    list_observations,
    propose_metadata_revision,
    review_observation,
)
from api.access import camera_is_authorized
from common.models import Video

router = APIRouter(prefix="/review", tags=["casework"])


class ObservationIn(BaseModel):
    video_id: str
    case_id: str
    start_ts: float = Field(..., ge=0)
    end_ts: float
    body: str
    status: str = "unreviewed"


class ObservationStatusIn(BaseModel):
    status: str


class CaseNoteIn(BaseModel):
    body: str
    video_id: Optional[str] = None
    timestamp: Optional[float] = None


class TimelineIn(BaseModel):
    video_id: str
    start_ts: float = Field(..., ge=0)
    end_ts: float
    source_ts: float = Field(..., ge=0)


class ExportIn(BaseModel):
    video_id: str
    case_id: str
    reason: str
    start_ts: float = Field(..., ge=0)
    end_ts: float
    source_ts: float = Field(..., ge=0)
    export_original: bool = False
    expires_in_hours: int = 24


class ReportIn(BaseModel):
    case_id: str
    video_ids: list[str] = []
    expires_in_hours: int = 24


class RevisionIn(BaseModel):
    video_id: str
    field_name: str
    proposed_value: str
    reason: str


class PermissionGrantIn(BaseModel):
    username: str
    permission: str


def _call(fn):
    try:
        return fn()
    except CaseworkError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/authorization")
def read_authorization(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return authorization_snapshot(db, user)


@router.get("/match-signals")
def match_signals(
    video_id: str,
    timestamp: float = Query(0.0, ge=0),
    duration: float = Query(0.0, ge=0),
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    video = db.query(Video).filter(Video.id == video_id).first()
    if video is None:
        raise HTTPException(status_code=404, detail="Video not found")
    if not camera_is_authorized(db, user, video.camera_id):
        raise HTTPException(status_code=403, detail="Not authorized for this camera")
    return build_match_signals(db, user, video, timestamp, duration)


@router.post("/observations", status_code=201)
def post_observation(
    body: ObservationIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call(lambda: create_observation(db, user, body.model_dump()))


@router.get("/observations")
def get_observations(
    case_id: Optional[str] = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call(lambda: list_observations(db, user, case_id))


@router.patch("/observations/{observation_id}")
def patch_observation(
    observation_id: int,
    body: ObservationStatusIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call(lambda: review_observation(db, user, observation_id, body.status))


@router.delete("/observations/{observation_id}")
def delete_observation(
    observation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    log_action(db, user.username, "delete_denied", f"observation id={observation_id}")
    raise HTTPException(status_code=403, detail="Observations cannot be deleted")


@router.post("/cases/{case_id}/notes", status_code=201)
def post_case_note(
    case_id: str,
    body: CaseNoteIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call(lambda: create_case_note(db, user, case_id, body.model_dump()))


@router.post("/cases/{case_id}/timeline", status_code=201)
def post_timeline(
    case_id: str,
    body: TimelineIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call(lambda: attach_timeline_clip(db, user, case_id, body.model_dump()))


@router.delete("/cases/{case_id}")
def delete_case(
    case_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    log_action(db, user.username, "delete_denied", f"case={case_id}")
    raise HTTPException(status_code=403, detail="Cases cannot be deleted")


@router.post("/exports", status_code=201)
def post_export(
    body: ExportIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call(lambda: create_export(db, user, body.model_dump()))


@router.get("/exports/{export_id}/download")
def get_export_download(
    export_id: int,
    token: str = "",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    path = _call(lambda: download_export(db, user, export_id, token))
    return FileResponse(path, media_type="application/zip", filename=f"evidence-export-{export_id}.zip")


@router.delete("/exports/{export_id}")
def delete_export(
    export_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    log_action(db, user.username, "delete_denied", f"export id={export_id}")
    raise HTTPException(status_code=403, detail="Exports cannot be deleted")


@router.post("/reports", status_code=201)
def post_report(
    body: ReportIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call(lambda: generate_report(db, user, body.model_dump()))


@router.get("/reports/{report_id}/download")
def get_report_download(
    report_id: int,
    token: str = "",
    format: str = Query("pdf", alias="format"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    payload, media, filename = _call(lambda: download_report(db, user, report_id, token, format))
    return Response(content=payload, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.delete("/reports/{report_id}")
def delete_report(
    report_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    log_action(db, user.username, "delete_denied", f"report id={report_id}")
    raise HTTPException(status_code=403, detail="Reports cannot be deleted")


@router.post("/metadata-revisions", status_code=201)
def post_revision(
    body: RevisionIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call(lambda: propose_metadata_revision(db, user, body.model_dump()))


@router.post("/permission-grants", status_code=201)
def post_grant(
    body: PermissionGrantIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _call(lambda: grant_permission(db, user, body.username, body.permission))
