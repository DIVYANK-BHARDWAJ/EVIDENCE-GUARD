"""Reconstruction jobs, file retention, and export. Geometry is not an identity."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
from sqlalchemy.orm import Session

from common.models import AuditLog, FaceReconstructionJob, Video
from core.media_probe import find_upload
from services import deca_runtime, face_mesh_runtime
from services.reconstruction_mesh import (
    build_head_mesh,
    combine_quality,
    consistency_label,
    glb_is_valid,
    pose_coverage,
    quality_label,
    render_preview,
    shape_consistency,
    validate_mesh,
    write_glb,
    write_obj,
    write_texture,
)

def output_root() -> Path:
    return Path(os.getenv("RECONSTRUCTION_DIR", "private/reconstructions"))
CODE_PREFIX = "FG-3D-"
MIN_GOOD_FRAMES = 3


def retention_days() -> int:
    try:
        return max(1, int(os.getenv("DECA_OUTPUT_RETENTION_DAYS", "7")))
    except ValueError:
        return 7


def min_good_frames() -> int:
    try:
        return max(1, int(os.getenv("DECA_MIN_GOOD_FRAMES", str(MIN_GOOD_FRAMES))))
    except ValueError:
        return MIN_GOOD_FRAMES


def job_dir(job: FaceReconstructionJob) -> Path:
    return output_root() / job.id


def new_code(db: Session) -> str:
    for _ in range(8):
        code = CODE_PREFIX + secrets.token_hex(2).upper()
        if db.query(FaceReconstructionJob).filter(FaceReconstructionJob.public_code == code).first() is None:
            return code
    return CODE_PREFIX + uuid.uuid4().hex[:8].upper()


def create_job(db: Session, video: Video, username: str) -> FaceReconstructionJob:
    now = datetime.utcnow()
    job = FaceReconstructionJob(
        id=str(uuid.uuid4()),
        public_code=new_code(db),
        video_id=video.id,
        track_label="01",
        status="queued",
        stage="queued",
        requested_by=username,
        created_at=now,
        expires_at=now + timedelta(days=retention_days()),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def launch(job_id: str, db: Session | None = None) -> None:
    if os.getenv("RECONSTRUCTION_INLINE", "").strip().lower() in {"1", "true", "yes", "on"} and db is not None:
        execute_job(db, job_id)
        return
    threading.Thread(target=_execute, args=(job_id,), daemon=True).start()


def _execute(job_id: str) -> None:
    from common.database import SessionLocal

    db = SessionLocal()
    try:
        execute_job(db, job_id)
    finally:
        db.close()


def execute_job(db: Session, job_id: str) -> FaceReconstructionJob:
    job = db.query(FaceReconstructionJob).filter(FaceReconstructionJob.id == job_id).one()
    started = datetime.utcnow()
    job.started_at = started
    job.status = "running"
    timings: dict[str, float] = {}
    try:
        _stage(db, job, "detecting")
        path = find_upload(job.video_id)
        if not path:
            _fail(db, job, "VIDEO_FILE_MISSING", "The source video file is no longer available.")
            return job
        detect_started = datetime.utcnow()
        frames = _sample_frames(path)
        timings["face_scan_seconds"] = _seconds(detect_started)
        _stage(db, job, "tracking")
        track_started = datetime.utcnow()
        tracked = [frame for frame in frames if frame["detected"]]
        timings["tracking_seconds"] = _seconds(track_started)
        _stage(db, job, "selecting")
        select_started = datetime.utcnow()
        chosen = _select(tracked)
        timings["frame_selection_seconds"] = _seconds(select_started)
        presentation = None
        if len(chosen) < min_good_frames():
            presentation = face_mesh_runtime.reconstruct_video(path)
            if presentation is None:
                _fail(
                    db,
                    job,
                    "INSUFFICIENT_GOOD_FRAMES",
                    "Not enough clear face frames were available. Try footage with a larger visible face, less blur, better lighting, and less occlusion.",
                )
                return job
            chosen = presentation["frames"]
        _stage(db, job, "reconstructing")
        recon_started = datetime.utcnow()
        texture = chosen[0]["crop"]
        fit = None if presentation else (deca_runtime.reconstruct([frame["crop"] for frame in chosen]) if deca_runtime.ready() else None)
        if fit:
            for frame, yaw in zip(chosen, fit["yaws"]):
                frame["yaw"] = yaw
                frame["role"] = "left" if yaw <= -20 else "right" if yaw >= 20 else "frontal"
            if chosen and chosen[-1]["role"] == "frontal":
                chosen[-1]["role"] = "final"
            vectors = fit["shape_codes"]
        else:
            vectors = [frame["vector"] for frame in chosen]
        consistency = shape_consistency(vectors)
        coverage = pose_coverage([float(frame["yaw"]) for frame in chosen])
        parts = {
            "sharpness": float(np.mean([frame["sharpness"] for frame in chosen])),
            "face_size": float(np.mean([frame["face_size"] for frame in chosen])),
            "exposure": float(np.mean([frame["exposure"] for frame in chosen])),
            "pose_coverage": 1.0 if coverage == "GOOD" else 0.45,
            "occlusion_quality": float(np.mean([frame["occlusion_quality"] for frame in chosen])),
            "detector_confidence": float(np.mean([frame["detector_confidence"] for frame in chosen])),
            "shape_consistency": 0.5 if consistency is None else consistency,
        }
        score = combine_quality(parts)
        timings["reconstruction_seconds"] = _seconds(recon_started)
        _stage(db, job, "generating_mesh")
        export_started = datetime.utcnow()
        if presentation:
            mesh = presentation["mesh"]
            texture = presentation["texture"]
        elif fit:
            mesh = fit["canonical_mesh"]
            texture = fit["texture"]
        else:
            mesh = build_head_mesh(texture)
        validate_mesh(mesh)
        directory = job_dir(job)
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True, exist_ok=True)
        write_texture(directory, texture)
        png = (directory / "texture.png").read_bytes()
        write_obj(directory, mesh)
        write_glb(directory, mesh, png)
        if fit:
            validate_mesh(fit["source_mesh"])
            write_glb(directory, fit["source_mesh"], png, name="mesh_source.glb")
        timings["export_seconds"] = _seconds(export_started)
        _stage(db, job, "rendering")
        render_started = datetime.utcnow()
        render_preview(mesh, texture, 0).save(directory / "preview_front.png")
        render_preview(mesh, texture, 40).save(directory / "preview_left.png")
        render_preview(mesh, texture, -40).save(directory / "preview_right.png")
        for index, frame in enumerate(chosen):
            cv2.imwrite(str(directory / f"frame_{index}.jpg"), cv2.cvtColor(frame["crop"], cv2.COLOR_RGB2BGR))
        timings["render_seconds"] = _seconds(render_started)
        if not glb_is_valid(directory / "mesh.glb") or (directory / "mesh.obj").stat().st_size < 32:
            _fail(db, job, "EXPORT_INVALID", "The reconstruction export was incomplete and was not published.")
            shutil.rmtree(directory, ignore_errors=True)
            return job
        device = "cpu"
        try:
            import torch

            device = "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            device = "cpu"
        summary = _summary(job, chosen, mesh, score, consistency, coverage, device, timings, started, fit, presentation)
        (directory / "metadata.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        job.status = "complete"
        job.stage = "complete"
        job.quality_score = score
        job.quality_label = quality_label(score)
        job.shape_consistency = consistency
        job.shape_consistency_label = consistency_label(consistency)
        job.pose_coverage = coverage
        job.summary_json = json.dumps(summary)
        job.completed_at = datetime.utcnow()
        job.error_code = None
        job.error_message = None
        _audit(db, job, "deca_reconstruction_completed", f"job={job.public_code} engine={summary['engine']}")
        db.commit()
        return job
    except Exception:
        db.rollback()
        job = db.query(FaceReconstructionJob).filter(FaceReconstructionJob.id == job_id).one()
        _fail(db, job, "RECONSTRUCTION_FAILED", "The 3D reconstruction could not be completed.")
        return job


def delete_outputs(db: Session, job: FaceReconstructionJob) -> None:
    shutil.rmtree(job_dir(job), ignore_errors=True)
    job.status = "deleted"
    job.stage = "deleted"
    job.summary_json = None
    db.commit()


def expire_if_needed(db: Session, job: FaceReconstructionJob) -> FaceReconstructionJob:
    if job.status == "complete" and job.expires_at and job.expires_at < datetime.utcnow():
        shutil.rmtree(job_dir(job), ignore_errors=True)
        job.status = "expired"
        job.stage = "expired"
        db.commit()
    return job


def public_view(job: FaceReconstructionJob) -> dict:
    summary = json.loads(job.summary_json) if job.summary_json else {}
    return {
        "job_id": job.public_code,
        "video_id": job.video_id,
        "track_id": job.track_label,
        "status": job.status,
        "stage": job.stage,
        "quality_score": job.quality_score,
        "quality_label": job.quality_label,
        "shape_consistency": job.shape_consistency,
        "shape_consistency_label": job.shape_consistency_label,
        "pose_coverage": job.pose_coverage,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "created_at": _iso(job.created_at),
        "completed_at": _iso(job.completed_at),
        "expires_at": _iso(job.expires_at),
        "summary": summary,
    }


def _summary(job, chosen, mesh, score, consistency, coverage, device, timings, started, fit=None, presentation=None) -> dict:
    finished = datetime.utcnow()
    timings["total_seconds"] = round((finished - started).total_seconds(), 3)
    for key, value in list(timings.items()):
        timings[key] = round(float(value), 3)
    source_meta = (presentation or fit or {}).get("meta", {}) if (presentation or fit) else {}
    return {
        "job_id": job.public_code,
        "video_id": job.video_id,
        "track_id": job.track_label,
        "engine": source_meta.get("engine", "monocular-relief"),
        "deca_version": None if presentation else source_meta.get("deca_version"),
        "engine_note": source_meta.get("engine_note") or deca_runtime.engine_note(),
        "identity_recognition": False,
        "device": device,
        "selected_frame_count": len(chosen),
        "reconstruction_quality": round(score, 4),
        "reconstruction_quality_label": quality_label(score),
        "quality_basis": "input sharpness, face size, exposure, pose coverage, occlusion, detector confidence, and frame agreement",
        "shape_consistency": None if consistency is None else round(consistency, 4),
        "shape_consistency_basis": source_meta.get(
            "shape_consistency_basis",
            "mean absolute difference of selected face-crop measurements",
        ),
        "pose_coverage": coverage,
        "texture_available": True,
        "texture_source": source_meta.get("texture_source", "selected face crop"),
        "expression_available": bool(source_meta.get("expression_available")),
        "pose_parameters_available": bool(source_meta.get("pose_parameters_available")),
        "yaw_basis": source_meta.get(
            "yaw_basis",
            "face position in the frame when a detector finds a face; not a DECA pose parameter",
        ),
        "camera_parameters_available": bool(source_meta.get("camera_parameters_available")),
        "deca_camera": None if not fit else fit.get("camera"),
        "vertex_count": int(len(mesh["positions"])),
        "face_count": int(len(mesh["indices"])),
        "processing_seconds": timings["total_seconds"],
        "timings": timings,
        "profiles": {
            "balanced": {"selected_frames": len(chosen), "processing_seconds": timings["total_seconds"]},
            "note": "FAST and MAX QUALITY were not run as separate reconstructions for this job.",
        },
        "limitations": "Monocular imagery cannot recover a forensic ground-truth scan.",
        "frames": [
            {
                "frame_id": index,
                "frame_index": frame["index"],
                "timestamp": round(frame["timestamp"], 3),
                "quality_score": round(frame["quality"], 4),
                "detector_confidence": round(frame["detector_confidence"], 4),
                "blur_score": round(1.0 - frame["sharpness"], 4),
                "yaw": frame["yaw"],
                "pitch": None,
                "role": frame["role"],
            }
            for index, frame in enumerate(chosen)
        ],
        "timeline": _timeline(chosen),
    }


def _timeline(chosen) -> list[dict]:
    ordered = sorted(chosen, key=lambda frame: frame["timestamp"])
    events = [{"label": "first detected", "timestamp": ordered[0]["timestamp"]}]
    for frame in ordered:
        events.append({"label": f"best {frame['role']} frame", "timestamp": frame["timestamp"], "frame_id": frame.get("stored_id")})
    events.append({"label": "last detected", "timestamp": ordered[-1]["timestamp"]})
    return events


def _sample_frames(path: str) -> list[dict]:
    capture = cv2.VideoCapture(path)
    if not capture.isOpened():
        return []
    fps = capture.get(cv2.CAP_PROP_FPS) or 1.0
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, int(round(fps)))
    cascade = _cascade()
    frames = []
    index = 0
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        if index % step == 0:
            frames.append(_measure(frame, index, index / fps, cascade))
        index += 1
        if total and index >= total:
            break
    capture.release()
    return frames


def _cascade():
    filename = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
    if not os.path.exists(filename):
        return None
    cascade = cv2.CascadeClassifier(filename)
    return cascade if not cascade.empty() else None


def _measure(frame, index: int, timestamp: float, cascade) -> dict:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    detected = False
    confidence = 0.35
    box = None
    yaw = 0.0
    if cascade is not None:
        faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(48, 48))
        if len(faces):
            box = max(faces, key=lambda item: item[2] * item[3])
            detected = True
            confidence = 0.9
            center = (box[0] + box[2] / 2) / max(frame.shape[1], 1)
            yaw = float((center - 0.5) * 50.0)
    if box is None:
        height, width = gray.shape
        side = int(min(height, width) * 0.6)
        x = max(0, (width - side) // 2)
        y = max(0, (height - side) // 2)
        box = (x, y, side, side)
    x, y, w, h = [int(value) for value in box]
    crop = frame[max(0, y) : y + h, max(0, x) : x + w]
    if crop.size == 0:
        crop = frame
    crop = cv2.resize(crop, (128, 128))
    crop_gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    sharpness = float(min(1.0, cv2.Laplacian(crop_gray, cv2.CV_32F).var() / 400.0))
    mean = float(crop_gray.mean())
    exposure = float(max(0.0, 1.0 - abs(mean - 128.0) / 128.0))
    face_size = float(min(1.0, (w * h) / max(frame.shape[0] * frame.shape[1], 1) / 0.08))
    edges = float(np.mean(crop_gray < 25) + np.mean(crop_gray > 235))
    occlusion = float(max(0.0, 1.0 - edges))
    vector = np.array([sharpness, face_size, exposure, occlusion], dtype=np.float32)
    quality = float(np.mean(vector))
    role = "frontal"
    if yaw <= -20:
        role = "left"
    elif yaw >= 20:
        role = "right"
    return {
        "index": index,
        "timestamp": timestamp,
        "detected": detected,
        "detector_confidence": confidence,
        "sharpness": sharpness,
        "exposure": exposure,
        "face_size": face_size,
        "occlusion_quality": occlusion,
        "yaw": round(yaw, 2),
        "quality": quality,
        "vector": vector,
        "crop": cv2.cvtColor(crop, cv2.COLOR_BGR2RGB),
        "role": role,
    }


def _select(frames: list[dict]) -> list[dict]:
    ranked = [frame for frame in sorted(frames, key=lambda frame: frame["quality"], reverse=True) if frame["quality"] >= 0.35]
    chosen = ranked[:5]
    for index, frame in enumerate(chosen):
        frame["stored_id"] = index
        if index == len(chosen) - 1 and frame["role"] == "frontal":
            frame["role"] = "final"
    return chosen


def _stage(db: Session, job: FaceReconstructionJob, stage: str) -> None:
    job.stage = stage
    job.status = "running"
    db.commit()


def _fail(db: Session, job: FaceReconstructionJob, code: str, message: str) -> None:
    job.status = "failed"
    job.stage = "failed"
    job.error_code = code
    job.error_message = message
    job.completed_at = datetime.utcnow()
    _audit(db, job, "deca_reconstruction_failed", f"job={job.public_code} code={code}")
    db.commit()


def _audit(db: Session, job: FaceReconstructionJob, action: str, detail: str) -> None:
    db.add(AuditLog(username=job.requested_by, action=action, detail=detail))


def _seconds(started: datetime) -> float:
    return (datetime.utcnow() - started).total_seconds()


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
