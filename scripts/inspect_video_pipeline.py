"""Print stored YOLO, Whisper, and CLIP evidence for one video.

Usage:
    python scripts/inspect_video_pipeline.py <video_id>
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.database import SessionLocal, get_qdrant_client
from common.models import AudioTranscript, DetectedObject, Video
from core.pipeline_status import build_ai_status
from core.summarizer import summarize_video


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python scripts/inspect_video_pipeline.py <video_id>")
        return 2
    video_id = sys.argv[1]
    db = SessionLocal()
    try:
        video = db.query(Video).filter(Video.id == video_id).first()
        print("VIDEO")
        print(f"id: {video_id}")
        print(f"status: {video.status if video else 'MISSING'}")
        detections = db.query(DetectedObject).filter(DetectedObject.video_id == video_id).count()
        transcripts = db.query(AudioTranscript).filter(AudioTranscript.video_id == video_id).all()
        print("\nPOSTGRES")
        print(f"detected_objects: {detections}")
        print(f"audio_transcripts: {len(transcripts)}")
        for row in transcripts[:8]:
            print(f"  {row.start_time:.2f} -> {row.end_time:.2f} {row.text}")
        qdrant = get_qdrant_client()
        status = build_ai_status(db, video_id, qdrant)
        print("\nQDRANT")
        print(f"frame_vectors: {status['clip']['vectors']}")
        summary = summarize_video(video_id, db=db, backend="local")
        print("\nSUMMARY")
        print(f"segments: {len(summary['chunks'])}")
        print(summary["speech_state"] or "speech present")
        print("\nMODEL HEALTH")
        print(f"YOLO {status['yolo']['status'].upper()} detections={status['yolo']['detections']}")
        print(f"WHISPER {status['whisper']['status'].upper()} segments={status['whisper']['segments']}")
        print(f"CLIP {status['clip']['status'].upper()} vectors={status['clip']['vectors']}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
