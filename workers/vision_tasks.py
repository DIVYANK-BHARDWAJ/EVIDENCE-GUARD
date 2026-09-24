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

model_id = "openai/clip-vit-base-patch32"
device = "cuda" if torch.cuda.is_available() else "cpu"

clip_model = None
yolo_model = None
preprocessor = None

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

def _extract_audio(video_path: str, video_id: str) -> str:
    audio_path = os.path.join(os.path.dirname(video_path), f"audio_{video_id}.wav")
    try:
        print("Extracting audio via ffmpeg...")
        subprocess.run(
            ["ffmpeg", "-i", video_path, "-q:a", "0", "-map", "a", audio_path, "-y"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True
        )
        return audio_path
    except Exception as e:
        print(f"Warning: No audio track found or ffmpeg failed for {video_path}: {e}")
        return None

@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_backoff_max=300, max_retries=3)
def process_video_task(self, video_path: str, video_id: str, camera_id: str = None):
    """Extracts audio, runs zero-copy GPU preprocessing for CLIP and YOLO, upserts embeddings to Qdrant."""
    global clip_model, yolo_model, preprocessor
    try:
        if clip_model is None:
            clip_model = CLIPModel.from_pretrained(model_id).to(device)
            clip_model.eval()
        if yolo_model is None:
            yolo_model = YOLO("yolov8n.pt") # lightweight nano model
        if preprocessor is None:
            preprocessor = GpuPreprocessor(target_fps=1)

        # 1. Extract and schedule audio transcription
        audio_path = _extract_audio(video_path, video_id)
        if audio_path:
            transcribe_audio.delay(audio_path, video_id)

        qdrant = get_qdrant_client()
        db = SessionLocal()
        points = []

        # 2. Iterate through zero-copy tensor frames
        for clip_tensor, yolo_tensor, timestamp in preprocessor.process_video(video_path):
            try:
                # --- YOLOv8 Object Detection ---
                # YOLOv8 supports direct tensor inference
                results = yolo_model(yolo_tensor, verbose=False)
                for result in results:
                    boxes = result.boxes
                    for box in boxes:
                        label = result.names[int(box.cls[0])]
                        confidence = float(box.conf[0])
                        if confidence > 0.3:
                            obj = DetectedObject(
                                video_id=video_id,
                                timestamp=timestamp,
                                label=label,
                                confidence=confidence
                            )
                            db.add(obj)
                
                # --- CLIP Embedding ---
                with torch.no_grad():
                    image_features = clip_model.get_image_features(pixel_values=clip_tensor)

                image_features = image_features / image_features.norm(dim=-1, keepdim=True)
                embedding = image_features.cpu().numpy()[0].tolist()

                point_id = str(uuid.uuid4())
                points.append(
                    PointStruct(
                        id=point_id,
                        vector=embedding,
                        payload={
                            "video_id": video_id,
                            "camera_id": camera_id,
                            "timestamp": timestamp
                        }
                    )
                )
            except Exception as e:
                print(f"Error processing frame at {timestamp}s: {e}")
                
        # Commit DB YOLO detections
        db.commit()
        db.close()

        # 3. Upsert Qdrant points
        if points:
            print(f"Upserting {len(points)} vectors to Qdrant...")
            qdrant.upsert(
                collection_name="video_frames",
                points=points
            )

        _set_video_status(video_id, "indexed")
        return {"status": "success", "processed_frames": len(points)}
    except Exception:
        # Mark failed only once retries are exhausted; otherwise let autoretry kick in.
        if self.request.retries >= self.max_retries:
            _set_video_status(video_id, "failed")
        raise
