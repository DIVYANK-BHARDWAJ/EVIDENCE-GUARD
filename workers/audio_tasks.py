import whisper
from .celery_app import celery_app
from common.database import SessionLocal
from common.models import AudioTranscript

model = None

@celery_app.task(autoretry_for=(Exception,), retry_backoff=True, retry_backoff_max=300, max_retries=3)
def transcribe_audio(audio_path: str, video_id: str):
    """Transcribe audio using Whisper and save to Postgres."""
    if not audio_path:
        print("No audio path provided.")
        return

    global model
    if model is None:
        print("Loading Whisper model (base)...")
        model = whisper.load_model("base")

    print(f"Transcribing audio for video {video_id}: {audio_path}")
    result = model.transcribe(audio_path)

    # result["segments"] contains start, end, text
    db = SessionLocal()
    try:
        for segment in result.get("segments", []):
            transcript = AudioTranscript(
                video_id=video_id,
                start_time=segment["start"],
                end_time=segment["end"],
                text=segment["text"].strip()
            )
            db.add(transcript)
        db.commit()
        print(f"Saved transcript for video {video_id}")
    except Exception as e:
        db.rollback()
        print(f"Error saving transcript to DB: {e}")
        raise
    finally:
        db.close()
