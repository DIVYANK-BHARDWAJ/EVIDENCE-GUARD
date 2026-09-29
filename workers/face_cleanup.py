"""Delete expired Face ID request images. This task does not inspect evidence video."""

from common.database import SessionLocal
from services.face_enrollment import expire_due_requests
from workers.celery_app import celery_app


@celery_app.task
def cleanup_expired_face_enrollment_requests():
    db = SessionLocal()
    try:
        return expire_due_requests(db)
    finally:
        db.close()
