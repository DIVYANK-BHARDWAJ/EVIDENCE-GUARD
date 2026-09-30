import os
import re
import uuid
import torch
import redis
from contextlib import asynccontextmanager
from typing import Optional

import glob
import asyncio
from fastapi import FastAPI, Depends, Query, UploadFile, File, Form, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse, FileResponse
from transformers import CLIPProcessor, CLIPModel
from qdrant_client.models import Filter, FieldCondition, MatchValue, Range
from sqlalchemy.orm import Session

from workers.vision_tasks import process_video_task
from api.dependencies import get_qdrant, get_db
from api.auth import router as auth_router, get_current_user, log_action, require_admin, ensure_default_admin, ensure_configured_admin_email
from api.face_auth import router as face_auth_router
from api.accounts import router as accounts_router
from api.admin_center import router as admin_center_router
from api.face_requests import router as face_requests_router
from api.review import router as review_router
from api.casework import router as casework_router
from api.reconstruction import router as reconstruction_router
from api.evidence_notes import router as evidence_notes_router
from api.permissions import require_permission
from api.access import camera_ids_for_user, camera_is_authorized, filter_hits_by_scope, require_video_readable
from api.query_parser import parse_query, reciprocal_rank_fusion
from core.search import search_segments
from core.pipeline_status import build_ai_status
from core.summarizer import summarize_video, SummarizerError
from sqlalchemy import text
from common.database import init_db
from common.models import Video, DetectedObject, User, AudioTranscript
from services.admin_ops import delete_indexed_videos

ALLOWED_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".webm"}
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "1024")) * 1024 * 1024
UPLOAD_CHUNK_SIZE = 1024 * 1024
# video_id is always a server-generated UUID4 (see upload_video). Enforcing the
# shape before it reaches the filesystem blocks path-traversal via the {video_id}
# path segment (e.g. "../../etc/passwd" reaching the clip glob/ffmpeg input).
VIDEO_ID_PATTERN = re.compile(r"^[0-9a-fA-F-]{36}$")

def _warm_face_models() -> None:
    """Load FaceNet in the background so the first enrollment is not a silent wait."""
    if os.getenv("HF_HUB_OFFLINE") == "1" or os.getenv("TRANSFORMERS_OFFLINE") == "1":
        return
    try:
        from core.face_auth import face_auth_enabled, get_face_service

        if not face_auth_enabled():
            return
        get_face_service().load_models()
        print("Face authentication models ready.")
    except Exception as exc:
        print(f"Face authentication models not ready: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("Initializing Qdrant collections and Postgres schemas...")
    init_db()
    ensure_default_admin()
    ensure_configured_admin_email()
    try:
        from common.database import SessionLocal
        from services.face_enrollment import expire_due_requests

        db = SessionLocal()
        try:
            expire_due_requests(db)
        finally:
            db.close()
    except Exception as exc:
        print(f"Face enrollment cleanup skipped: {type(exc).__name__}")
    import threading

    def _expire_face_requests_loop():
        import time

        while True:
            time.sleep(3600)
            try:
                from common.database import SessionLocal
                from services.face_enrollment import expire_due_requests

                db = SessionLocal()
                try:
                    expire_due_requests(db)
                finally:
                    db.close()
            except Exception:
                continue

    threading.Thread(target=_expire_face_requests_loop, daemon=True).start()
    threading.Thread(target=_warm_face_models, daemon=True).start()
    yield

app = FastAPI(title="EvidenceGuard", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(face_auth_router)
app.include_router(accounts_router)
app.include_router(admin_center_router)
app.include_router(face_requests_router)
app.include_router(review_router)
app.include_router(casework_router)
app.include_router(reconstruction_router)
app.include_router(evidence_notes_router)

model_id = "openai/clip-vit-base-patch32"
device = "cuda" if torch.cuda.is_available() else "cpu"

print(f"Loading CLIP text model onto {device}...")
try:
    model = CLIPModel.from_pretrained(model_id).to(device)
    processor = CLIPProcessor.from_pretrained(model_id)
except Exception as e:
    print(f"Warning: Could not load model initially: {e}")
    model, processor = None, None

os.makedirs("uploads", exist_ok=True)

@app.get("/static/index.html")
def index_html():
    """Serve the app shell without caching so timeline UI updates are visible."""
    from fastapi.responses import FileResponse
    return FileResponse(
        "static/index.html",
        headers={"Cache-Control": "no-store"},
    )

app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/")
def read_root():
    return RedirectResponse(url="/static/index.html")

def check_postgres(db: Session):
    try:
        if db.bind.dialect.name == "sqlite":
            return "degraded (sqlite)"
        db.execute(text("SELECT 1"))
        return "connected"
    except Exception:
        return "disconnected"

def check_qdrant(qdrant):
    qdrant_url = os.getenv("QDRANT_URL", "http://qdrant:6333")
    if qdrant_url == ":memory:":
        return "degraded (in-memory)"
    try:
        qdrant.get_collections()
        return "connected"
    except Exception:
        return "disconnected"

def check_redis():
    try:
        redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        r = redis.Redis.from_url(redis_url, socket_timeout=1.0)
        r.ping()
        return "connected"
    except Exception:
        return "disconnected"

@app.get("/status")
def get_system_status(db: Session = Depends(get_db), qdrant = Depends(get_qdrant)):
    pg_status = check_postgres(db)
    qd_status = check_qdrant(qdrant)
    rd_status = check_redis()
    is_degraded = (pg_status == "degraded (sqlite)") or (qd_status == "degraded (in-memory)")
    return {
        "postgres": pg_status,
        "qdrant": qd_status,
        "redis": rd_status,
        "degraded": is_degraded
    }


@app.post("/videos")
async def upload_video(
    file: UploadFile = File(...),
    camera_id: Optional[str] = Form(None),
    user: User = Depends(require_permission("evidence.upload")),
    db: Session = Depends(get_db),
):
    """Uploads a video and triggers the ingestion pipeline."""
    from services.admin_ops import assert_upload_camera

    assert_upload_camera(db, user, camera_id)
    file_extension = os.path.splitext(file.filename or "")[1].lower()
    if file_extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{file_extension}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    video_id = str(uuid.uuid4())
    file_path = f"uploads/{video_id}{file_extension}"

    bytes_written = 0
    with open(file_path, "wb") as buffer:
        while chunk := await file.read(UPLOAD_CHUNK_SIZE):
            bytes_written += len(chunk)
            if bytes_written > MAX_UPLOAD_BYTES:
                buffer.close()
                os.remove(file_path)
                raise HTTPException(
                    status_code=413,
                    detail=f"File exceeds maximum upload size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB",
                )
            buffer.write(chunk)

    video = Video(
        id=video_id,
        filename=file.filename,
        camera_id=camera_id,
        status="processing",
        uploaded_by=user.username,
    )
    db.add(video)
    db.commit()

    log_action(db, user.username, "upload", f"video={video_id} camera={camera_id} file={file.filename}")
    process_video_task.delay(os.path.abspath(file_path), video_id, camera_id)
    return {"message": "Video processing started", "video_id": video_id, "camera_id": camera_id}

@app.get("/videos")
def list_videos(
    user: User = Depends(require_permission("evidence.library")),
    db: Session = Depends(get_db),
):
    """Lists uploaded videos and their processing status. Viewers cannot browse the library."""
    videos = db.query(Video).order_by(Video.uploaded_at.desc()).limit(100).all()
    allowed = camera_ids_for_user(db, user)
    if allowed is not None:
        videos = [v for v in videos if v.camera_id in allowed]
    return {
        "videos": [
            {
                "video_id": v.id,
                "filename": v.filename,
                "camera_id": v.camera_id,
                "status": v.status,
                "uploaded_by": v.uploaded_by,
                "uploaded_at": v.uploaded_at.isoformat() if v.uploaded_at else None,
            }
            for v in videos
        ]
    }

@app.delete("/videos/camera-footage")
def delete_camera_footage(
    camera_id: str = Query(..., min_length=1, max_length=64),
    confirmation: str = Query(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    qdrant=Depends(get_qdrant),
):
    """Admin removal of every indexed file for one camera. The camera registry row stays."""
    expected = f"DELETE {camera_id}"
    if confirmation != expected:
        raise HTTPException(
            status_code=400,
            detail={"code": "DELETE_CONFIRMATION_REQUIRED", "message": f"Type {expected} to remove this camera's footage."},
        )
    videos = db.query(Video).filter(Video.camera_id == camera_id).all()
    result = delete_indexed_videos(db, qdrant, videos, camera_id=camera_id, drop_transitions=True)
    log_action(db, admin.username, "camera_footage_deleted", f"camera={camera_id} videos={result['videos']}")
    return {"camera_id": camera_id, **result}


@app.delete("/videos/{video_id}")
def delete_video(
    video_id: str,
    confirmation: str = Query(""),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    qdrant=Depends(get_qdrant),
):
    status_name = user.account_status or "active"
    if user.role != "admin" or user.is_active is False or status_name != "active":
        log_action(db, user.username, "delete_denied", f"video={video_id}")
        raise HTTPException(status_code=403, detail="Deleting videos or source evidence is not permitted")
    if not VIDEO_ID_PATTERN.match(video_id):
        raise HTTPException(status_code=404, detail="Video not found")
    if confirmation != video_id:
        raise HTTPException(
            status_code=400,
            detail={"code": "DELETE_CONFIRMATION_REQUIRED", "message": "Type the video ID to delete this footage."},
        )
    video = db.query(Video).filter(Video.id == video_id).first()
    if video is None:
        raise HTTPException(status_code=404, detail="Video not found")
    camera_id = video.camera_id
    result = delete_indexed_videos(db, qdrant, [video])
    log_action(db, user.username, "video_deleted", f"video={video_id} camera={camera_id}")
    return {"video_id": video_id, "camera_id": camera_id, "deleted": True, **result}


# Create cache directory
CACHE_DIR = "uploads/cache"
os.makedirs(CACHE_DIR, exist_ok=True)
MAX_CACHE_FILES = 100

def prune_clip_cache():
    """Simple LRU cache pruning by deleting oldest modified files if count exceeds limit."""
    try:
        files = glob.glob(os.path.join(CACHE_DIR, "*.mp4"))
        if len(files) > MAX_CACHE_FILES:
            # Sort files by modification time (oldest first)
            files.sort(key=os.path.getmtime)
            # Delete the oldest files
            for f in files[:-MAX_CACHE_FILES]:
                try:
                    os.remove(f)
                except Exception as e:
                    print(f"Error removing cached clip {f}: {e}")
    except Exception as e:
        print(f"Error pruning cache: {e}")

@app.get("/videos/{video_id}/clip")
async def get_video_clip(
    video_id: str,
    start: float = Query(0.0, ge=0.0),
    end: float = Query(10.0, ge=0.0),
    download: bool = Query(False, description="Attachment download. Forbidden for viewers."),
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db)
):
    """Dynamically cuts a video segment using FFmpeg and caches the result."""
    if not VIDEO_ID_PATTERN.match(video_id):
        raise HTTPException(status_code=404, detail="Video not found")

    video = db.query(Video).filter(Video.id == video_id).first()
    require_video_readable(db, user, video)
    if download:
        raise HTTPException(
            status_code=403,
            detail="Downloading, exporting, sharing, and report generation are not allowed for this role"
            if user.role == "viewer"
            else "Use in-browser playback. File export is not enabled.",
        )

    raw_files = glob.glob(f"uploads/{video_id}.*")
    if not raw_files:
        raise HTTPException(status_code=404, detail="Raw video file not found")
    input_path = raw_files[0]

    start = max(0.0, start)
    duration = max(1.0, end - start)
    if duration > 60.0:
        duration = 60.0

    cache_filename = f"{video_id}_{start:.2f}_{duration:.2f}.mp4"
    cache_path = os.path.join(CACHE_DIR, cache_filename)
    clip_headers = {"Content-Disposition": "inline"}

    if os.path.exists(cache_path):
        os.utime(cache_path, None)
        log_action(db, user.username, "clip_view", f"video={video_id} start={start} duration={duration} cached=1")
        return FileResponse(cache_path, media_type="video/mp4", headers=clip_headers)

    # Encode to a temp file and only rename into the cache on success, so a
    # failed/interrupted ffmpeg run can never leave a truncated clip that the
    # cache-hit fast path above would later serve as a valid 200.
    tmp_path = f"{cache_path}.{uuid.uuid4().hex}.part"
    cmd = [
        "ffmpeg", "-y",
        "-ss", str(start),
        "-i", input_path,
        "-t", str(duration),
        "-c:v", "libx264",
        "-c:a", "aac",
        "-preset", "superfast",
        "-f", "mp4",
        tmp_path
    ]

    try:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            # Log full stderr server-side; don't leak host paths/encoder internals to the client.
            print(f"FFmpeg error: {stderr.decode().strip()}")
            raise HTTPException(status_code=500, detail="Failed to cut video segment")
        os.replace(tmp_path, cache_path)
    except Exception as e:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        if isinstance(e, HTTPException):
            raise
        print(f"FFmpeg invocation failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to cut video segment")

    prune_clip_cache()
    log_action(db, user.username, "clip_view", f"video={video_id} start={start} duration={duration} cached=0")
    return FileResponse(cache_path, media_type="video/mp4", headers=clip_headers)

@app.get("/search")
def search_videos(
    q: str = Query(..., description="Natural language search query; supports inline filters like camera:ID object:person after:1:30 before:5:00"),
    camera_id: Optional[str] = Query(None, description="Filter by camera ID"),
    start_ts: Optional[float] = Query(None, description="Only return matches at or after this timestamp (seconds)"),
    end_ts: Optional[float] = Query(None, description="Only return matches at or before this timestamp (seconds)"),
    object_label: Optional[str] = Query(None, description="Only return matches where this object was detected nearby (e.g. 'person', 'car')"),
    limit: int = Query(5, ge=1, le=50),
    rerank: Optional[str] = Query(None, description="Optional post-fusion re-rank backend: 'local', 'anthropic', or 'none'. Defaults to the RERANK_BACKEND env var (disabled if unset)."),
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
    qdrant = Depends(get_qdrant),
):
    """Searches indexed video segments using semantic embeddings with metadata filters."""
    from services.admin_ops import assert_search_camera

    assert_search_camera(db, user, camera_id)
    if camera_id and not camera_is_authorized(db, user, camera_id):
        raise HTTPException(status_code=403, detail="Not authorized for this camera")
    try:
        response = search_segments(
            q,
            qdrant=qdrant,
            db=db,
            camera_id=camera_id,
            start_ts=start_ts,
            end_ts=end_ts,
            object_label=object_label,
            limit=limit,
            rerank=rerank,
        )
    except RuntimeError as e:
        # Embedding model unavailable — surface as a clean 503.
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Vector search failed: {e}")

    response["results"] = filter_hits_by_scope(db, user, response.get("results") or [])
    f = response["filters"]
    log_action(
        db,
        user.username,
        "search",
        f"q={q!r} camera={f['camera_id']} object={f['object_label']} results={len(response['results'])}",
    )
    return response

@app.get("/videos/{video_id}/summarize")
def summarize_video_endpoint(
    video_id: str,
    chunk_seconds: float = Query(30.0, gt=0, le=600, description="Length of each timeline segment in seconds"),
    backend: Optional[str] = Query(None, description="Summarizer backend: 'local' (offline, default) or 'anthropic' (needs ANTHROPIC_API_KEY). Defaults to the SUMMARIZE_BACKEND env var."),
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    """Summarize a video's indexed activity (transcripts + detections) into a
    timeline narrative — the summarization half of the search+summarize agent."""
    if not VIDEO_ID_PATTERN.match(video_id):
        raise HTTPException(status_code=400, detail="Invalid video_id")
    video = db.query(Video).filter(Video.id == video_id).first()
    require_video_readable(db, user, video)
    try:
        result = summarize_video(video_id, db=db, chunk_seconds=chunk_seconds, backend=backend)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except SummarizerError as e:
        raise HTTPException(status_code=503, detail=str(e))

    log_action(
        db,
        user.username,
        "summarize",
        f"video={video_id} backend={result['backend']} segments={len(result['chunks'])}",
    )
    return result


@app.get("/videos/{video_id}/ai-status")
def video_ai_status(
    video_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    qdrant=Depends(get_qdrant),
):
    """Report YOLO, Whisper, and CLIP progress for one video. No stack traces."""
    if not VIDEO_ID_PATTERN.match(video_id):
        raise HTTPException(status_code=400, detail="Invalid video_id")
    if db.query(Video).filter(Video.id == video_id).first() is None:
        raise HTTPException(status_code=404, detail="Video not found")
    status = build_ai_status(db, video_id, qdrant)
    if user.role != "admin" or not status["debug_enabled"]:
        for stage in ("yolo", "whisper", "clip"):
            status[stage].pop("error_code", None)
        status["debug_enabled"] = False
    return status

@app.get("/videos/{video_id}/transcripts")
def get_video_transcripts(
    video_id: str,
    user: User = Depends(require_permission("evidence.view")),
    db: Session = Depends(get_db),
):
    """Retrieve speech transcripts for a given video, ordered by start time."""
    if not VIDEO_ID_PATTERN.match(video_id):
        raise HTTPException(status_code=400, detail="Invalid video_id")
    video = db.query(Video).filter(Video.id == video_id).first()
    require_video_readable(db, user, video)
    transcripts = (
        db.query(AudioTranscript)
        .filter(AudioTranscript.video_id == video_id)
        .order_by(AudioTranscript.start_time)
        .all()
    )
    return {
        "transcripts": [
            {
                "start_time": t.start_time,
                "end_time": t.end_time,
                "text": t.text,
            }
            for t in transcripts
        ]
    }

@app.get("/events/track")
def track_events(
    query: str = Query(...),
    start_camera: Optional[str] = Query(None),
    user: User = Depends(require_permission("evidence.search")),
    db: Session = Depends(get_db),
    qdrant = Depends(get_qdrant),
):
    """
    Finds visual and lexical matches for a suspect query, clusters them by time/camera, 
    and attempts to build a tracking path.
    """
    # 1. Reuse existing search logic to find candidate hits
    # In a real app we'd refactor this out, but for the MVP we can call search_videos internally
    # Wait, FastAPI dependency injection makes calling route functions internally tricky.
    # We will do a fast RRF search here just like /search.
    
    parsed = parse_query(query)
    query_text = parsed["text"] or query
    
    global model, processor
    if model is None:
        raise HTTPException(status_code=503, detail="Embedding model unavailable")
        
    inputs = processor(text=[query_text], return_tensors="pt", padding=True).to(device)
    with torch.no_grad():
        text_features = model.get_text_features(**inputs)
    text_features = text_features / text_features.norm(dim=-1, keepdim=True)
    query_vector = text_features.cpu().numpy()[0].tolist()

    try:
        search_result = qdrant.query_points(
            collection_name="video_frames",
            query=query_vector,
            limit=50,
        ).points
    except Exception:
        search_result = []

    visual_hits = filter_hits_by_scope(db, user, [
        {
            "video_id": hit.payload.get("video_id"),
            "timestamp": hit.payload.get("timestamp"),
            "camera_id": hit.payload.get("camera_id"),
            "path": hit.payload.get("path")
        } for hit in search_result
    ])
    
    lexical_hits = []
    try:
        lexical_query = text("""
            SELECT video_id, start_time as timestamp, ts_rank(text_search_vector, plainto_tsquery('english', :q)) as rank
            FROM audio_transcripts
            WHERE text_search_vector @@ plainto_tsquery('english', :q)
            ORDER BY rank DESC LIMIT 50
        """)
        rows = db.execute(lexical_query, {"q": query_text}).fetchall()
        for row in rows:
            lexical_hits.append({"video_id": row.video_id, "timestamp": row.timestamp})
    except Exception:
        pass

    valid_video_ids = {row[0] for row in db.query(Video.id).all()}
    visual_hits = [
        hit for hit in visual_hits if hit["video_id"] in valid_video_ids
    ]

    fused_results = reciprocal_rank_fusion(visual_hits, lexical_hits)
    
    # 2. Cluster hits into events
    # We'll cluster hits that share a camera_id and are within 5 seconds of each other.
    events = []
    fused_results.sort(key=lambda x: (x.get("camera_id") or "", x.get("timestamp") or 0))
    
    for hit in fused_results:
        cam = hit.get("camera_id") or "unknown"
        ts = hit.get("timestamp") or 0.0
        vid = hit.get("video_id")
        
        # Try to append to last event
        if events and events[-1]["camera_id"] == cam and (ts - events[-1]["end_time"]) <= 5.0:
            events[-1]["end_time"] = ts
            events[-1]["hits"].append(hit)
        else:
            events.append({
                "camera_id": cam,
                "video_id": vid,
                "start_time": ts,
                "end_time": ts,
                "hits": [hit]
            })
            
    # Sort events chronologically
    events.sort(key=lambda e: e["start_time"])
    
    # Generate mock path transitions if needed
    transitions = []
    for i in range(len(events) - 1):
        if events[i]["camera_id"] != events[i+1]["camera_id"]:
            transitions.append({
                "from": events[i]["camera_id"],
                "to": events[i+1]["camera_id"],
                "time_delta": events[i+1]["start_time"] - events[i]["end_time"]
            })

    return {
        "query": query,
        "events": events,
        "path_transitions": transitions
    }
