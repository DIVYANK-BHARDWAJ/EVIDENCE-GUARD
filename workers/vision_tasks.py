import os
import uuid
import torch
import subprocess
from transformers import CLIPModel
from qdrant_client.models import PointStruct
from ultralytics import YOLO

from .celery_app import celery_app
from common.database import get_qdrant_client, SessionLocal
from common.models import DetectedObject, Video
from workers.audio_tasks import transcribe_audio
from workers.gpu_preprocessor import GpuPreprocessor
from core.media_probe import probe_media
from core.pipeline_status import overall_video_status, record_stage

model_id = "openai/clip-vit-base-patch32"
device = "cuda" if torch.cuda.is_available() else "cpu"

clip_model = None
yolo_model = None
preprocessor = None

def _save_debug_frame(video_id: str, result) -> None:
    folder = os.path.join("debug", "yolo", video_id)
    os.makedirs(folder, exist_ok=True)
    plotted = result.plot()
    target = os.path.join(folder, "frame.jpg")
    try:
        import cv2
        cv2.imwrite(target, plotted)
        print(f"[VIDEO {video_id}] [YOLO] debug_frame={target}")
    except Exception as exc:
        print(f"[VIDEO {video_id}] [YOLO] debug_frame_failed {type(exc).__name__}")


def _set_video_status(video_id: str, status: str):
    db = SessionLocal()
    try:
        video = db.query(Video).filter(Video.id == video_id).first()
        if video:
            video.status = status
            db.commit()
    except Exception as e:
        db.rollback()
        print(f"Failed to update status for video {video_id}: {e}")
    finally:
        db.close()

def _extract_audio(video_path: str, video_id: str) -> tuple[str | None, str]:
    """Return (wav path, outcome). outcome is ready, not_applicable, or failed."""
    probed = probe_media(video_path)
    if probed.get("ok") and not probed.get("audio_present"):
        print(f"[VIDEO {video_id}] [WHISPER] audio=false status=not_applicable reason=no_audio_stream")
        return None, "not_applicable"
    audio_path = os.path.join(os.path.dirname(video_path), f"audio_{video_id}.wav")
    print(f"[VIDEO {video_id}] [WHISPER] extracting audio")
    completed = subprocess.run(
        ["ffmpeg", "-i", video_path, "-vn", "-ac", "1", "-ar", "16000", audio_path, "-y"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0 or not os.path.isfile(audio_path) or os.path.getsize(audio_path) <= 0:
        detail = (completed.stderr or b"").decode("utf-8", errors="replace")[-400:]
        print(f"[VIDEO {video_id}] [WHISPER] audio_extraction_failed ffmpeg={detail}")
        return None, "failed"
    print(f"[VIDEO {video_id}] [WHISPER] audio_file_bytes={os.path.getsize(audio_path)}")
    return audio_path, "ready"

@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_backoff_max=300, max_retries=3)
def process_video_task(self, video_path: str, video_id: str, camera_id: str = None):
    """Extracts audio, runs zero-copy GPU preprocessing for CLIP and YOLO, upserts embeddings to Qdrant."""
    global clip_model, yolo_model, preprocessor
    try:
        yolo_name = os.getenv("OBJECT_MODEL_ID", "yolov8n.pt")
        sample_fps = float(os.getenv("VISION_SAMPLE_FPS", "1") or "1")
        if clip_model is None:
            clip_model = CLIPModel.from_pretrained(model_id).to(device)
            clip_model.eval()
        if yolo_model is None:
            yolo_model = YOLO(yolo_name)
        if preprocessor is None:
            preprocessor = GpuPreprocessor(target_fps=sample_fps)
        print(f"[VIDEO {video_id}] [MODELS] yolo={yolo_name} clip={model_id} fps={sample_fps} device={device}")

        audio_path, audio_outcome = _extract_audio(video_path, video_id)
        stage_db = SessionLocal()
        try:
            if audio_outcome == "not_applicable":
                record_stage(stage_db, video_id, "audio_whisper", "not_applicable", metric_count=0)
            elif audio_outcome == "failed":
                record_stage(stage_db, video_id, "audio_whisper", "failed", error_code="AUDIO_EXTRACTION_FAILED", metric_count=0)
            else:
                record_stage(stage_db, video_id, "audio_whisper", "running", metric_count=0)
                transcribe_audio.delay(audio_path, video_id)
        finally:
            stage_db.close()

        qdrant = get_qdrant_client()
        db = SessionLocal()
        points = []
        detection_count = 0
        frames_seen = 0
        frame_errors = 0
        debug_saved = False
        debug_enabled = os.getenv("AI_DEBUG_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}

        for clip_tensor, yolo_tensor, timestamp in preprocessor.process_video(video_path):
            frames_seen += 1
            try:
                results = yolo_model(yolo_tensor, verbose=False)
                for result in results:
                    if debug_enabled and not debug_saved:
                        _save_debug_frame(video_id, result)
                        debug_saved = True
                    boxes = result.boxes
                    for box in boxes:
                        label = result.names[int(box.cls[0])]
                        confidence = float(box.conf[0])
                        threshold = float(os.getenv("YOLO_CONFIDENCE_THRESHOLD", "0.3"))
                        if confidence > threshold:
                            db.add(DetectedObject(
                                video_id=video_id,
                                timestamp=timestamp,
                                label=label,
                                confidence=confidence,
                            ))
                            detection_count += 1

                with torch.no_grad():
                    image_features = clip_model.get_image_features(pixel_values=clip_tensor)
                image_features = image_features / image_features.norm(dim=-1, keepdim=True)
                embedding = image_features.cpu().numpy()[0].tolist()
                if len(embedding) != 512:
                    raise RuntimeError(f"unexpected clip dimension {len(embedding)}")
                points.append(PointStruct(
                    id=str(uuid.uuid4()),
                    vector=embedding,
                    payload={"video_id": video_id, "camera_id": camera_id, "timestamp": timestamp},
                ))
            except Exception as exc:
                frame_errors += 1
                print(f"[VIDEO {video_id}] frame_error t={timestamp} {type(exc).__name__}")

        db.commit()
        db.close()
        print(f"[VIDEO {video_id}] [YOLO] frames={frames_seen} detections={detection_count} status=complete device={device}")

        if not frames_seen or frame_errors == frames_seen:
            clip_status = "failed"
            yolo_status = "failed"
            print(f"[VIDEO {video_id}] [CLIP] vectors=0 status=failed")
        else:
            yolo_status = "complete"
            clip_status = "complete" if points else "failed"
            if points:
                qdrant.upsert(collection_name="video_frames", points=points)
                print(f"[VIDEO {video_id}] [CLIP] vectors={len(points)} dimension=512 qdrant_points={len(points)} status=complete device={device}")
        whisper_status = {"not_applicable": "not_applicable", "failed": "failed"}.get(audio_outcome, "pending")
        final_status = overall_video_status(yolo_status, clip_status, whisper_status)
        stage_db = SessionLocal()
        try:
            record_stage(
                stage_db, video_id, "vision_yolo", yolo_status,
                metric_count=detection_count,
                error_code=None if yolo_status == "complete" else "YOLO_INFERENCE_FAILED",
            )
            record_stage(
                stage_db, video_id, "vision_clip", clip_status,
                metric_count=len(points),
                error_code=None if clip_status == "complete" else "CLIP_EMBEDDING_FAILED",
            )
        finally:
            stage_db.close()
        _set_video_status(video_id, final_status)
        return {"status": final_status, "processed_frames": len(points), "detections": detection_count}
    except Exception:
        # Mark failed only once retries are exhausted; otherwise let autoretry kick in.
        if self.request.retries >= self.max_retries:
            _set_video_status(video_id, "failed")
        raise
