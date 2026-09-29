"""Per-model stage records and the video AI status report."""

from __future__ import annotations

import os
from datetime import datetime

from sqlalchemy.orm import Session

from common.models import AudioTranscript, DetectedObject, VideoProcessingStage
from core.media_probe import find_upload, probe_media

WHISPER_DONE = {"complete", "not_applicable", "no_speech"}


def record_stage(
    db: Session,
    video_id: str,
    stage: str,
    status: str,
    *,
    error_code: str | None = None,
    metric_count: int | None = None,
) -> None:
    now = datetime.utcnow()
    row = (
        db.query(VideoProcessingStage)
        .filter(VideoProcessingStage.video_id == video_id, VideoProcessingStage.stage == stage)
        .first()
    )
    if row is None:
        row = VideoProcessingStage(video_id=video_id, stage=stage, status=status, started_at=now)
        db.add(row)
    row.status = status
    row.error_code = error_code
    row.metric_count = metric_count
    if status in {"complete", "failed", "not_applicable", "no_speech"}:
        row.completed_at = now
    db.commit()


def overall_video_status(yolo: str, clip: str, whisper: str) -> str:
    if yolo == "complete" and clip == "complete" and whisper in WHISPER_DONE:
        return "indexed"
    if "failed" in {yolo, clip, whisper}:
        if yolo == "complete" or clip == "complete" or whisper in WHISPER_DONE:
            return "partially_indexed"
        return "failed"
    return "processing"


def _stage_map(db: Session, video_id: str) -> dict[str, VideoProcessingStage]:
    rows = db.query(VideoProcessingStage).filter(VideoProcessingStage.video_id == video_id).all()
    return {row.stage: row for row in rows}


def _clip_points(qdrant, video_id: str) -> int | None:
    if qdrant is None:
        return None
    try:
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        points, _ = qdrant.scroll(
            collection_name="video_frames",
            scroll_filter=Filter(must=[FieldCondition(key="video_id", match=MatchValue(value=video_id))]),
            limit=256,
            with_payload=False,
            with_vectors=False,
        )
        return len(points)
    except Exception:
        return None


def speech_explanation(db: Session, video_id: str, transcript_count: int) -> str:
    if transcript_count:
        return ""
    stage = _stage_map(db, video_id).get("audio_whisper")
    if stage is not None:
        if stage.status == "not_applicable":
            return "No audio stream in the source video."
        if stage.status == "no_speech":
            return "No speech detected."
        if stage.status == "failed":
            return "Transcription failed."
    path = find_upload(video_id)
    if path:
        probed = probe_media(path)
        if probed.get("ok") and not probed.get("audio_present"):
            return "No audio stream in the source video."
        if probed.get("ok") and probed.get("audio_present"):
            return "No speech transcript available."
    return "No speech transcript available."


def build_ai_status(db: Session, video_id: str, qdrant=None) -> dict:
    stages = _stage_map(db, video_id)
    detections = db.query(DetectedObject).filter(DetectedObject.video_id == video_id).all()
    transcripts = db.query(AudioTranscript).filter(AudioTranscript.video_id == video_id).count()
    frames_with_detections = len({round(row.timestamp or 0, 3) for row in detections})
    vectors = _clip_points(qdrant, video_id)
    yolo_stage = stages.get("vision_yolo")
    clip_stage = stages.get("vision_clip")
    whisper_stage = stages.get("audio_whisper")

    if yolo_stage and yolo_stage.status == "failed":
        yolo_status = "failed"
    elif detections or (yolo_stage and yolo_stage.status == "complete"):
        yolo_status = "complete"
    elif yolo_stage:
        yolo_status = yolo_stage.status
    else:
        yolo_status = "pending"

    if clip_stage and clip_stage.status == "failed":
        clip_status = "failed"
    elif (vectors or 0) > 0 or (clip_stage and clip_stage.status == "complete"):
        clip_status = "complete"
    elif clip_stage:
        clip_status = clip_stage.status
    else:
        clip_status = "pending"

    if whisper_stage:
        whisper_status = whisper_stage.status
    elif transcripts:
        whisper_status = "complete"
    else:
        path = find_upload(video_id)
        probed = probe_media(path) if path else {}
        if probed.get("ok") and not probed.get("audio_present"):
            whisper_status = "not_applicable"
        else:
            whisper_status = "pending"

    audio_present = None
    if whisper_status == "not_applicable":
        audio_present = False
    elif whisper_status in {"complete", "no_speech"}:
        audio_present = True

    return {
        "video_id": video_id,
        "debug_enabled": os.getenv("AI_DEBUG_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"},
        "yolo": {
            "status": yolo_status,
            "detections": len(detections),
            "frames_with_detections": frames_with_detections,
            "error_code": yolo_stage.error_code if yolo_stage else None,
        },
        "whisper": {
            "status": whisper_status,
            "audio_present": audio_present,
            "segments": transcripts,
            "error_code": whisper_stage.error_code if whisper_stage else None,
        },
        "clip": {
            "status": clip_status,
            "vectors": vectors if vectors is not None else (clip_stage.metric_count if clip_stage else None),
            "dimension": 512 if clip_status == "complete" else None,
            "error_code": clip_stage.error_code if clip_stage else None,
        },
    }
