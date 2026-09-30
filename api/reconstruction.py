"""Authenticated 3D reconstruction review. Outputs are biometric geometry, not identity."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from api.access import require_video_readable
from api.auth import get_db, log_action, require_admin
from api.permissions import require_permission
from common.models import FaceReconstructionJob, User, Video
from services.reconstruction_jobs import create_job, delete_outputs, expire_if_needed, job_dir, launch, public_view

router = APIRouter(prefix="/3d-face", tags=["reconstruction"])
CODE_RE = re.compile(r"^FG-3D-[A-F0-9]{4,8}$")
PREVIEW_VIEWS = {"front": "preview_front.png", "left": "preview_left.png", "right": "preview_right.png"}


class JobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    video_id: str


def _job_or_404(db: Session, code: str) -> FaceReconstructionJob:
    if not CODE_RE.match(code or ""):
        raise HTTPException(status_code=404, detail={"code": "JOB_NOT_FOUND", "message": "Reconstruction job not found."})
    job = db.query(FaceReconstructionJob).filter(FaceReconstructionJob.public_code == code).first()
    if job is None or job.status == "deleted":
        raise HTTPException(status_code=404, detail={"code": "JOB_NOT_FOUND", "message": "Reconstruction job not found."})
    return job


def _authorized_job(db: Session, user: User, code: str) -> FaceReconstructionJob:
    job = _job_or_404(db, code)
    video = db.query(Video).filter(Video.id == job.video_id).first()
    require_video_readable(db, user, video)
    return expire_if_needed(db, job)


def _file(job: FaceReconstructionJob, name: str) -> FileResponse:
    if job.status == "expired":
        raise HTTPException(status_code=410, detail={"code": "RECONSTRUCTION_EXPIRED", "message": "This reconstruction has expired."})
    if job.status != "complete":
        raise HTTPException(status_code=409, detail={"code": "RECONSTRUCTION_NOT_READY", "message": "This reconstruction is not complete."})
    path = job_dir(job) / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail={"code": "OUTPUT_MISSING", "message": "That reconstruction output is not available."})
    media = "model/gltf-binary" if name.endswith(".glb") else "application/octet-stream"
    if name.endswith(".png"):
        media = "image/png"
    elif name.endswith(".jpg"):
        media = "image/jpeg"
    elif name.endswith(".json"):
        media = "application/json"
    elif name.endswith(".obj") or name.endswith(".mtl"):
        media = "text/plain"
    return FileResponse(path, media_type=media, filename=name, headers={"Cache-Control": "private, no-store"})


@router.post("/jobs", status_code=202)
def start_reconstruction(
    body: JobCreate,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    video = db.query(Video).filter(Video.id == body.video_id).first()
    require_video_readable(db, user, video)
    job = create_job(db, video, user.username)
    log_action(db, user.username, "deca_reconstruction_requested", f"job={job.public_code} video={video.id} engine=monocular-relief")
    launch(job.id, db)
    return public_view(job)


@router.get("/jobs/{job_id}")
def read_job(
    job_id: str,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    return public_view(_authorized_job(db, user, job_id))


@router.get("/jobs")
def list_jobs(
    video_id: str | None = None,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    query = db.query(FaceReconstructionJob).filter(FaceReconstructionJob.status != "deleted")
    if video_id:
        video = db.query(Video).filter(Video.id == video_id).first()
        require_video_readable(db, user, video)
        query = query.filter(FaceReconstructionJob.video_id == video_id)
    rows = []
    for job in query.order_by(FaceReconstructionJob.created_at.desc()).limit(50).all():
        video = db.query(Video).filter(Video.id == job.video_id).first()
        try:
            require_video_readable(db, user, video)
        except HTTPException:
            continue
        rows.append(public_view(expire_if_needed(db, job)))
    return rows


@router.get("/jobs/{job_id}/mesh.obj")
def download_obj(job_id: str, user: User = Depends(require_permission("evidence.view")), db: Session = Depends(get_db)):
    job = _authorized_job(db, user, job_id)
    log_action(db, user.username, "deca_output_downloaded", f"job={job.public_code} format=obj")
    return _file(job, "mesh.obj")


@router.get("/jobs/{job_id}/mesh.mtl")
def download_mtl(job_id: str, user: User = Depends(require_permission("evidence.view")), db: Session = Depends(get_db)):
    return _file(_authorized_job(db, user, job_id), "mesh.mtl")


@router.get("/jobs/{job_id}/mesh_source.glb")
def download_source_glb(job_id: str, user: User = Depends(require_permission("evidence.view")), db: Session = Depends(get_db)):
    job = _authorized_job(db, user, job_id)
    log_action(db, user.username, "deca_output_downloaded", f"job={job.public_code} format=glb-source")
    return _file(job, "mesh_source.glb")


@router.get("/jobs/{job_id}/mesh.glb")
def download_glb(job_id: str, user: User = Depends(require_permission("evidence.view")), db: Session = Depends(get_db)):
    job = _authorized_job(db, user, job_id)
    log_action(db, user.username, "deca_output_downloaded", f"job={job.public_code} format=glb")
    return _file(job, "mesh.glb")


@router.get("/jobs/{job_id}/texture.png")
def download_texture(job_id: str, user: User = Depends(require_permission("evidence.view")), db: Session = Depends(get_db)):
    return _file(_authorized_job(db, user, job_id), "texture.png")


@router.get("/jobs/{job_id}/preview")
def download_preview(
    job_id: str,
    view: str = "front",
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    name = PREVIEW_VIEWS.get(view)
    if name is None:
        raise HTTPException(status_code=404, detail={"code": "OUTPUT_MISSING", "message": "That preview is not available."})
    return _file(_authorized_job(db, user, job_id), name)


@router.get("/jobs/{job_id}/metadata")
def download_metadata(job_id: str, user: User = Depends(require_permission("evidence.view")), db: Session = Depends(get_db)):
    return _file(_authorized_job(db, user, job_id), "metadata.json")


@router.get("/jobs/{job_id}/frames/{frame_id}")
def download_frame(
    job_id: str,
    frame_id: int,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    if frame_id < 0 or frame_id > 20:
        raise HTTPException(status_code=404, detail={"code": "OUTPUT_MISSING", "message": "That source frame is not available."})
    return _file(_authorized_job(db, user, job_id), f"frame_{frame_id}.jpg")


@router.delete("/jobs/{job_id}")
def delete_job(
    job_id: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    job = _job_or_404(db, job_id)
    video_id = job.video_id
    delete_outputs(db, job)
    log_action(db, admin.username, "deca_reconstruction_deleted", f"job={job.public_code} video={video_id}")
    video = db.query(Video).filter(Video.id == video_id).first()
    return {"status": "deleted", "job_id": job.public_code, "video_retained": video is not None}
