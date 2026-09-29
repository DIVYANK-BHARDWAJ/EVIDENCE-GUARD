import whisper
from .celery_app import celery_app
from common.database import SessionLocal
from common.models import AudioTranscript, VideoProcessingStage
from core.pipeline_status import overall_video_status, record_stage

model = None

@celery_app.task(autoretry_for=(Exception,), retry_backoff=True, retry_backoff_max=300, max_retries=3)
def transcribe_audio(audio_path: str, video_id: str):
    """Transcribe audio using Whisper and save to Postgres."""
    if not audio_path:
        print("No audio path provided.")
        return

    global model
    try:
        whisper_name = os.getenv("WHISPER_MODEL", "base")
        if model is None:
            print(f"Loading Whisper model ({whisper_name})...")
            model = whisper.load_model(whisper_name)
        print(f"[VIDEO {video_id}] [WHISPER] model={whisper_name} device={getattr(model, 'device', 'cpu')} file={audio_path}")
        result = model.transcribe(audio_path)
    except Exception:
        db = SessionLocal()
        try:
            code = "WHISPER_MODEL_LOAD_FAILED" if model is None else "WHISPER_TRANSCRIPTION_FAILED"
            record_stage(db, video_id, "audio_whisper", "failed", error_code=code)
            _finish_video(db, video_id)
        finally:
            db.close()
        raise
    segments = [segment for segment in result.get("segments", []) if (segment.get("text") or "").strip()]

    db = SessionLocal()
    try:
        for segment in segments:
            db.add(AudioTranscript(
                video_id=video_id,
                start_time=segment["start"],
                end_time=segment["end"],
                text=segment["text"].strip(),
            ))
        db.commit()
        status = "complete" if segments else "no_speech"
        record_stage(db, video_id, "audio_whisper", status, metric_count=len(segments))
        _finish_video(db, video_id)
        print(f"[VIDEO {video_id}] [WHISPER] segments={len(segments)} status={status}")
    except Exception as exc:
        db.rollback()
        print(f"[VIDEO {video_id}] [WHISPER] status=failed error={type(exc).__name__}")
        record_stage(db, video_id, "audio_whisper", "failed", error_code="TRANSCRIPT_DB_WRITE_FAILED")
        _finish_video(db, video_id)
        raise
    finally:
        db.close()


def _finish_video(db, video_id: str) -> None:
    from common.models import Video

    stages = {
        row.stage: row.status
        for row in db.query(VideoProcessingStage).filter(VideoProcessingStage.video_id == video_id).all()
    }
    status = overall_video_status(
        stages.get("vision_yolo", "pending"),
        stages.get("vision_clip", "pending"),
        stages.get("audio_whisper", "pending"),
    )
    video = db.query(Video).filter(Video.id == video_id).first()
    if video is not None:
        video.status = status
        db.commit()
