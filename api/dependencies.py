from common.database import get_qdrant_client, SessionLocal

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_qdrant():
    return get_qdrant_client()
