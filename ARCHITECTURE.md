# Architecture

The current KSP foundation includes a local-first semantic video-evidence module. Operators upload recorded
footage; the system indexes it by visual content, detected objects, and speech,
then answers natural-language queries with playable clips. Everything runs
on-premise with no cloud dependency at query time.

Crime-record ingestion, geospatial intelligence, and relationship analysis will
be added around this evidence module according to `KSP_SCOPE.md`.

## Components

| Component | Role | Tech |
|-----------|------|------|
| API | Auth, upload, search, clip extraction, static UI | FastAPI |
| Vision worker | Frame sampling, CLIP embeddings, YOLO object detection | Celery, ffmpeg, transformers, ultralytics |
| Audio worker | Speech transcription | Celery, openai-whisper |
| Vector DB | Frame embeddings + metadata filtering | Qdrant |
| Metadata DB | Videos, detected objects, transcripts, users, audit log | PostgreSQL |
| Broker | Task queue between API and workers | Redis |
| UI | Single-page login + search + clip playback | Static HTML/JS |

## Ingestion pipeline

An upload kicks off an asynchronous pipeline. The API returns immediately after
persisting the file and dispatching the task; all heavy work happens in workers.

```mermaid
flowchart TD
    U[Operator] -->|POST /videos + JWT| API[FastAPI]
    API -->|save file| FS[(uploads/)]
    API -->|Video row status=processing| PG[(PostgreSQL)]
    API -->|process_video_task camera_id| RQ[(Redis broker)]
    RQ --> VW[Vision worker]

    VW -->|ffmpeg sample 1 fps| FR[Frames]
    FR -->|CLIP image embeddings| QD[(Qdrant: video_frames<br/>payload: video_id, camera_id, timestamp)]
    VW -->|dispatch| DET[detect_objects: YOLOv8n]
    VW -->|dispatch| TR[transcribe_audio: Whisper]
    DET -->|labels + timestamps| PG
    TR -->|transcript segments| PG
    VW -->|status=indexed / failed after retries| PG
```

Workers retry transient failures with exponential backoff and only mark a video
`failed` once retries are exhausted; otherwise it becomes `indexed`.

## Search & retrieval flow

Search fuses a semantic vector query with structured metadata filters, then cuts
a clip on demand for each hit.

```mermaid
flowchart TD
    Q[Operator query<br/>'red car camera:gate-1 after:1:30'] -->|GET /search + JWT| API[FastAPI]
    API -->|require auth| AUTH{Valid token?}
    AUTH -->|no| E401[401]
    AUTH -->|yes| PARSE[parse_query:<br/>inline camera/object/after/before]
    PARSE -->|CLIP text embedding| VEC[Query vector]
    VEC -->|query_points + camera/time filter| QD[(Qdrant)]
    QD -->|top-k hits| PRUNE[Object-label prune:<br/>DetectedObject within ±2s]
    PRUNE -->|batched lookup| PG[(PostgreSQL)]
    PRUNE --> R[Results + clip_url]
    R --> UI[Browser]

    UI -->|GET /videos/{id}/clip + JWT| CLIP[ffmpeg cut segment]
    CLIP -->|LRU cache| CACHE[(uploads/cache)]
    CLIP -->|blob via authenticated fetch| UI
```

Clips are fetched with the auth header and played from a `blob:` URL, since a
bare `<video src>` cannot send `Authorization`.

## Deployment topology

All services run under Docker Compose on a single host. Model weights are cached
in a named volume so nothing is downloaded at runtime.

```mermaid
flowchart LR
    subgraph host[Docker host]
        API[api :8000]
        VW[worker<br/>-Q celery,vision,audio]
        PG[(postgres)]
        QD[(qdrant)]
        RD[(redis)]
        MC[[hf_cache volume<br/>CLIP / YOLO / Whisper]]
    end
    API --- PG
    API --- QD
    API --- RD
    VW --- PG
    VW --- QD
    VW --- RD
    API -.model load.- MC
    VW -.model load.- MC
    Browser[Operator browser] -->|HTTP| API
```

An optional `docker-compose.gpu.yml` overlay grants the worker NVIDIA GPU access
for faster CLIP/YOLO/Whisper inference on capable hosts.

## Data model (PostgreSQL)

| Table | Key columns |
|-------|-------------|
| `videos` | id (uuid), filename, camera_id, status, uploaded_by, uploaded_at |
| `detected_objects` | video_id, timestamp, label, confidence |
| `audio_transcripts` | video_id, start_time, end_time, text |
| `users` | username (unique), hashed_password (PBKDF2), role |
| `audit_logs` | username, action, detail, created_at |

Qdrant holds the `video_frames` collection: 512-d CLIP vectors with
payload-indexed `camera_id` (keyword) and `timestamp` (float) for filtered search.

## Security

- JWT auth (HS256) on every endpoint; PBKDF2-hashed passwords.
- Three roles: `admin` (full), `investigator` (upload + search), `viewer` (search only).
- Audit log records login, upload, search, and user-creation events.
- Upload validates file type and size; clip IDs are UUID-validated to block path traversal; result rendering is HTML-escaped.
