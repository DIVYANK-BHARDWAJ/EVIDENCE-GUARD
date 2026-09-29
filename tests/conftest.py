import os
import pytest

# 1. Set environment variables before importing app
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["JWT_SECRET"] = "test-secret-at-least-32-characters-long-key"
os.environ["EMAIL_OTP_ENABLED"] = "false"
os.environ["FACE_LOGIN_REQUIRED"] = "false"
os.environ["REQUIRE_ADMIN_ACCOUNT_APPROVAL"] = "false"
# Keep model loading offline+deterministic — never reach for a HuggingFace download
# during collection (api.main loads CLIP at import time).
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

from qdrant_client import QdrantClient
from fastapi.testclient import TestClient

# 2. Mock qdrant client constructor in common.database
import common.database
common.database.get_qdrant_client = lambda: QdrantClient(location=":memory:")

from common.models import Base
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker

# Postgres-specific column types can't render on SQLite, so Base.metadata.create_all
# blows up at setup with a CompileError. Prod uses Postgres; the suite uses in-memory
# SQLite and swallows the lexical (tsquery) branch, so render TSVECTOR as TEXT here.
# Test-only: registering the sqlite dialect compiler never affects the Postgres path.
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, TSVECTOR


@compiles(TSVECTOR, "sqlite")
def _compile_tsvector_sqlite(element, compiler, **kw):
    return "TEXT"


@compiles(PG_ARRAY, "sqlite")
def _compile_pg_array_sqlite(element, compiler, **kw):
    return "TEXT"

# 3. Replace the engine BEFORE importing the app. A plain sqlite :memory: URL
# gives every connection its own empty database, and TestClient drives the app
# from a different thread — so we need one shared connection via StaticPool.
engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
common.database.engine = engine
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
common.database.SessionLocal = TestingSessionLocal

import api.main
from api.main import app
from api.dependencies import get_db, get_qdrant
from api.auth import get_db as auth_get_db

# The TestClient lifespan runs ensure_default_admin(), which opens its own
# SessionLocal and commits a default admin row. On the shared StaticPool
# connection that commit finalizes the outer transaction and leaks the row
# across tests, making the suite order-dependent. Neutralize the seed so each
# test controls its own users table via db_session.
api.main.ensure_default_admin = lambda: None

@pytest.fixture(autouse=True)
def _reset_auth_rate_limits():
    from api.face_rate_limit import reset_rate_limits

    reset_rate_limits()


@pytest.fixture(scope="session", autouse=True)
def init_db():
    Base.metadata.create_all(bind=engine)
    yield

@pytest.fixture
def db_session():
    connection = engine.connect()
    transaction = connection.begin()
    session = TestingSessionLocal(bind=connection)
    
    yield session
    
    session.close()
    transaction.rollback()
    connection.close()

@pytest.fixture
def mock_qdrant():
    return common.database.get_qdrant_client()

@pytest.fixture
def auth_headers(db_session):
    from api.auth import hash_password, create_access_token
    from common.models import User
    # Seed a test user
    test_user = User(username="testuser", hashed_password=hash_password("password"), role="admin")
    db_session.add(test_user)
    db_session.commit()
    token = create_access_token("testuser", "admin")
    return {"Authorization": f"Bearer {token}"}

@pytest.fixture
def client(db_session, mock_qdrant):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    def override_get_qdrant():
        return mock_qdrant

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[auth_get_db] = override_get_db
    app.dependency_overrides[get_qdrant] = override_get_qdrant
    
    with TestClient(app) as c:
        yield c
        
    app.dependency_overrides.clear()
