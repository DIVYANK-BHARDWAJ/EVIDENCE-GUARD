from common.database import get_qdrant_client, SessionLocal

def get_db():
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

def get_qdrant():
    return get_qdrant_client()
