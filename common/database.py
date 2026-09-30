import os
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, TSVECTOR
from .models import Base

@compiles(TSVECTOR, "sqlite")
def _tsvector(el, comp, **kw):  # noqa
    return "TEXT"

@compiles(PG_ARRAY, "sqlite")
def _array(el, comp, **kw):  # noqa
    return "TEXT"

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://user:password@postgres:5432/ctrlf_db")
if DATABASE_URL.startswith("sqlite"):
    from sqlalchemy.pool import StaticPool
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False}, poolclass=StaticPool)
else:
    connect_args = {}
    if "neon.tech" in DATABASE_URL and "sslmode=" not in DATABASE_URL:
        connect_args["sslmode"] = "require"
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        connect_args=connect_args,
    )
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def ensure_account_columns():
    """Add operator-account columns to an existing users table without dropping data."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if "users" not in inspector.get_table_names():
        return
    present = {column["name"] for column in inspector.get_columns("users")}
    statements = []
    additions = [
        ("email", "VARCHAR"),
        ("full_name", "VARCHAR"),
        ("account_status", "VARCHAR DEFAULT 'active'"),
        ("email_verified", "BOOLEAN DEFAULT 1"),
        ("email_verified_at", "TIMESTAMP"),
        ("created_at", "TIMESTAMP"),
        ("updated_at", "TIMESTAMP"),
        ("last_login_at", "TIMESTAMP"),
        ("failed_login_attempts", "INTEGER DEFAULT 0"),
        ("locked_until", "TIMESTAMP"),
        ("is_active", "BOOLEAN DEFAULT 1"),
        ("suspended_at", "TIMESTAMP"),
        ("suspended_by_admin_id", "INTEGER"),
        ("requested_role", "VARCHAR"),
        ("approved_at", "TIMESTAMP"),
        ("approved_by_admin_id", "INTEGER"),
        ("rejection_reason", "TEXT"),
    ]
    if engine.dialect.name == "postgresql":
        additions = [
            ("email", "VARCHAR"),
            ("full_name", "VARCHAR"),
            ("account_status", "VARCHAR DEFAULT 'active'"),
            ("email_verified", "BOOLEAN DEFAULT TRUE"),
            ("email_verified_at", "TIMESTAMP"),
            ("created_at", "TIMESTAMP"),
            ("updated_at", "TIMESTAMP"),
            ("last_login_at", "TIMESTAMP"),
            ("failed_login_attempts", "INTEGER DEFAULT 0"),
            ("locked_until", "TIMESTAMP"),
            ("is_active", "BOOLEAN DEFAULT TRUE"),
            ("suspended_at", "TIMESTAMP"),
            ("suspended_by_admin_id", "INTEGER"),
            ("requested_role", "VARCHAR"),
            ("approved_at", "TIMESTAMP"),
            ("approved_by_admin_id", "INTEGER"),
            ("rejection_reason", "TEXT"),
        ]
    for name, ddl in additions:
        if name not in present:
            statements.append(f"ALTER TABLE users ADD COLUMN {name} {ddl}")
    index_statements = []
    if engine.dialect.name == "postgresql":
        index_statements = [
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email)",
            "CREATE INDEX IF NOT EXISTS ix_users_account_status ON users (account_status)",
        ]
    if not statements and not index_statements:
        return
    with engine.begin() as connection:
        for statement in statements + index_statements:
            connection.execute(text(statement))


def ensure_admin_schema():
    """Add admin-control columns to databases created before the camera registry."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "face_profiles" not in tables:
        return
    present = {column["name"] for column in inspector.get_columns("face_profiles")}
    statements = []
    if "enrolled_by_admin_id" not in present:
        statements.append("ALTER TABLE face_profiles ADD COLUMN enrolled_by_admin_id INTEGER")
    if "source_request_id" not in present:
        statements.append("ALTER TABLE face_profiles ADD COLUMN source_request_id VARCHAR")
    if not statements:
        return
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def get_qdrant_client():
    qdrant_url = os.getenv("QDRANT_URL", "http://qdrant:6333")
    if qdrant_url == ":memory:":
        return QdrantClient(location=":memory:")
    return QdrantClient(url=qdrant_url)

def ensure_video_duration_column():
    """Store probed duration once so note checks do not run ffprobe every time."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if "videos" not in inspector.get_table_names():
        return
    present = {column["name"] for column in inspector.get_columns("videos")}
    if "duration_seconds" in present:
        return
    ddl = "DOUBLE PRECISION" if engine.dialect.name == "postgresql" else "FLOAT"
    with engine.begin() as connection:
        connection.execute(text(f"ALTER TABLE videos ADD COLUMN duration_seconds {ddl}"))


def ensure_saved_search_columns():
    """Add public search id and filter fields without dropping saved searches."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if "saved_searches" not in inspector.get_table_names():
        return
    present = {column["name"] for column in inspector.get_columns("saved_searches")}
    additions = [
        ("search_id", "VARCHAR"),
        ("user_id", "INTEGER"),
        ("name", "VARCHAR"),
        ("reranker_backend", "VARCHAR"),
        ("updated_at", "TIMESTAMP"),
    ]
    statements = [f"ALTER TABLE saved_searches ADD COLUMN {name} {ddl}" for name, ddl in additions if name not in present]
    indexes = [
        "CREATE INDEX IF NOT EXISTS ix_saved_searches_search_id ON saved_searches (search_id)",
        "CREATE INDEX IF NOT EXISTS ix_saved_searches_user_id ON saved_searches (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_saved_searches_created_at ON saved_searches (created_at)",
    ]
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))
        for statement in indexes:
            connection.execute(text(statement))


def init_db():
    """Initialize Postgres schema and Qdrant collections."""
    print("Initializing Postgres schema...")
    try:
        Base.metadata.create_all(bind=engine)
        ensure_account_columns()
        ensure_admin_schema()
        ensure_video_duration_column()
        ensure_saved_search_columns()
    except Exception as e:
        print("Failed to initialize Postgres.")
        print(type(e).__name__)
        
    client = get_qdrant_client()
    collection_name = "video_frames"
    
    try:
        collections = client.get_collections().collections
        if not any(c.name == collection_name for c in collections):
            print(f"Creating Qdrant collection: {collection_name}")
            client.create_collection(
                collection_name=collection_name,
                vectors_config=VectorParams(size=512, distance=Distance.COSINE),
            )
        else:
            print(f"Qdrant collection {collection_name} already exists.")

        # Payload indexes speed up filtered search (camera + time range).
        for field, schema in (("camera_id", "keyword"), ("timestamp", "float")):
            try:
                client.create_payload_index(
                    collection_name=collection_name,
                    field_name=field,
                    field_schema=schema,
                )
            except Exception:
                pass  # already exists
    except Exception as e:
        print(f"Failed to initialize Qdrant: {e}")
