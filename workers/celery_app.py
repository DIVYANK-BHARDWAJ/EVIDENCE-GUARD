import os
from celery import Celery

redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
celery_app = Celery(
    "ctrlf_workers",
    broker=redis_url,
    backend=redis_url,
    include=["workers.vision_tasks", "workers.audio_tasks", "workers.face_cleanup"],
)

celery_app.conf.task_routes = {
    "workers.vision_tasks.*": {"queue": "vision"},
    "workers.audio_tasks.*": {"queue": "audio"},
}
