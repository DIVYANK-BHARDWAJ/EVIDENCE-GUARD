# Architecture

EvidenceGuard v0.4 is a local video-evidence retrieval system. One shared search core serves the HTTP API and the MCP server. Indexing is asynchronous and modality-specific. PostgreSQL and Qdrant store different kinds of evidence and are queried together at search time.

The broader KSP crime-intelligence platform is a later layer around this core. It is drawn at the end of this page and is not implemented in v0.4.

## System context

```mermaid
flowchart TB
  subgraph clients [Clients]
    UI["Operator browser<br/>Forensic war-room UI"]
    Agent["MCP host<br/>IDE or local agent"]
  end

  subgraph services [On one Docker host by default]
    API["FastAPI<br/>auth, upload, search, clip,<br/>transcript, summarize, status"]
    Core["core/<br/>embedding, search, rerank, summarizer"]
    Worker["Celery workers<br/>vision + audio"]
    Redis[("Redis broker")]
    PG[("PostgreSQL 15")]
    QD[("Qdrant")]
    Disk["uploads/ and uploads/cache/"]
  end

  UI -->|"HTTP + JWT"| API
  Agent -->|"stdio"| Core
  API --> Core
  API --> PG
  API --> Disk
  API --> Redis
  Redis --> Worker
  Worker --> PG
  Worker --> QD
  Worker --> Disk
  Core --> PG
  Core --> QD
```

Default query execution stays on this host. Optional Anthropic calls happen only when rerank or summarize is explicitly set to that backend.

## Component responsibilities

| Path | Responsibility |
|---|---|
| `api/main.py` | FastAPI app, routes, upload, clip generation, status |
| `api/auth.py` | JWT login, roles, password checks, audit writes |
| `api/dependencies.py` | Shared request dependencies |
| `api/query_parser.py` | Inline query grammar, time parsing, RRF helpers |
| `core/embedding.py` | Lazy CLIP text embedding |
| `core/search.py` | Hybrid retrieval and fusion |
| `core/reranker.py` | Post-fusion local or Anthropic scoring |
| `core/summarizer.py` | Windowed captions and timeline summary |
| `common/models.py` | SQLAlchemy schema |
| `common/database.py` | Engine, session, Qdrant client setup |
| `workers/celery_app.py` | Celery application and queues |
| `workers/vision_tasks.py` | CLIP and YOLO indexing |
| `workers/audio_tasks.py` | Whisper transcription |
| `workers/gpu_preprocessor.py` | CUDA or CPU frame preprocessing |
| `ingestion/chunker.py` | Standalone frame and audio extraction |
| `mcp_server/server.py` | MCP tool surface |
| `static/index.html` | War-room UI |
| `scripts/migrate_tsvector.sql` | Transcript FTS column and GIN index |
| `scripts/e2e_smoke.py` | End-to-end smoke helper |

## Ingestion

`POST /videos` never runs the models inline.

1. Validate extension (`.mp4`, `.avi`, `.mov`, `.mkv`, `.webm`).
2. Allocate a UUID4 video ID.
3. Stream to disk in 1 MiB chunks under `MAX_UPLOAD_MB`.
4. Insert `videos.status = processing`.
5. Audit the upload.
6. Dispatch `process_video_task`.

The vision worker lazily loads CLIP and YOLOv8n, builds a frame preprocessor, extracts audio, and dispatches Whisper. It samples frames around 1 FPS, writes detections to PostgreSQL, and upserts normalized CLIP vectors to Qdrant.

Qdrant collection `video_frames`:

| Setting | Value |
|---|---|
| Vector size | 512 |
| Distance | Cosine |
| Payload | `video_id`, `camera_id`, `timestamp` |
| Payload indexes | `camera_id`, `timestamp` |

Whisper loads the `base` model and stores segments as `video_id`, `start_time`, `end_time`, and `text`. Lexical search uses `text_search_vector`.

### Preprocessing

`workers/gpu_preprocessor.py` selects CUDA when it is available and CPU otherwise. The GPU path is a speed path over the same records: CUDA tensors, optional CV-CUDA, 224×224 tensors for CLIP, and 640×640 tensors for YOLO. It is not a second data model. Benchmark it on the target GPU before treating it as production capacity.

The GPU Compose overlay sets `CUDA_VISIBLE_DEVICES=0`, reserves one NVIDIA device, and runs Celery at `--concurrency=1`.

## Search core

`core/search.py` is the only retrieval implementation. HTTP handlers and MCP tools both call it.

```mermaid
flowchart TD
  Q[User query] --> P[parse_query]
  P --> T[Normalized text]
  P --> F[Camera, object, start, end]
  T --> E[CLIP text embedding]
  E --> V[Qdrant visual top-K]
  F --> V
  V --> O[Batched object check ±2 s]
  T --> L[PostgreSQL transcript FTS]
  V --> RRF[Weighted RRF]
  O --> RRF
  L --> RRF
  RRF --> RR[Optional rerank]
  RR --> OUT[Hit + clip URL]
```

### Stage detail

**Embed.** `core/embedding.py` loads `openai/clip-vit-base-patch32` on first use, prefers CUDA, and returns a normalized text vector. `CLIP_MODEL_ID` can point at another compatible checkpoint. `transformers` is constrained to `>=4.35.0,<5.0.0` because Transformers 5.x previously broke CLIP feature handling.

**Visual retrieval.** Qdrant applies camera equality and timestamp bounds when those filters are set. If an object filter or reranking is active, the engine over-fetches so later filters do not collapse recall.

**Object validation.** For `object_label`, candidate video IDs are checked in one PostgreSQL query. A visual hit remains only when a matching detection falls within ±2 seconds. Those surviving hits form the object ranking list.

**Lexical retrieval.** PostgreSQL full-text search runs on `audio_transcripts.text_search_vector`. `scripts/migrate_tsvector.sql` creates and backfills that column and its GIN index.

**Fusion.** `fuse_modalities()` combines the lists:

```text
score(hit) = Σ weight / (k + rank + 1)
```

Default weights are visual `1.0`, lexical `0.8`, object `0.6`. `k` defaults to `60`. The fusion key is `(video_id, round(timestamp))`, so nearby evidence from different modalities supports one moment.

**Rerank.** Off, `local`, or `anthropic`, chosen per request or by `RERANK_BACKEND`. Local scoring is deterministic token overlap with a small RRF tie-break, using camera ID, object labels, path basename, transcript text, and the prior RRF score. The Anthropic backend sends candidate descriptions to a small Claude model and expects a `0–1` relevance score. Rerank never performs the initial retrieval.

**Clip URL.** Each ranked hit links to:

```text
/videos/{video_id}/clip?start={timestamp-5}&end={timestamp+5}
```

Clip generation itself is separate: UUID check, database lookup, file lookup, non-negative start, 60-second cap, FFmpeg (`libx264`, AAC, `superfast`), write to a `.part` file, atomic rename into `uploads/cache/`, prune to 100 MP4 files.

## Summarization

`core/summarizer.py` reads indexed detections and transcripts only. It does not re-decode the video.

```text
detections + transcripts
        │
        ▼
fixed windows (default 30 s)
        │
        ▼
chunk captions: bounds, object counts, transcript text
        │
        ▼
local template, or Claude narrative
        │
        ▼
timeline summary
```

Local mode reports the activity span, an object tally, and a chronological timeline. Anthropic mode is instructed not to add facts beyond the captions. `GET /videos/{video_id}/summarize` accepts `chunk_seconds` and `backend`.

## API process

FastAPI on Uvicorn terminates browser and API traffic. `GET /` redirects to the static UI. Protected routes depend on `api/auth.py`.

Roles:

| Role | Access |
|---|---|
| `admin` | Investigator access, plus users, scopes, audit view, and service health |
| `investigator` | Analyst access, plus `evidence.reindex` |
| `analyst` | Viewer access, plus observations, upload, library, watermarked export, and case reports |
| `viewer` | Search, authorized clip review, comparison, saved context |

Passwords are stored as PBKDF2 hashes. Audit actions recorded today: login, upload, search, clip view, comparison session, bookmark, saved search, review note, user creation, summarize.

`/status` checks PostgreSQL, Qdrant, and Redis and sets `degraded` when a dependency is down or replaced (`degraded (sqlite)`, `degraded (in-memory)`). Handlers should return clear HTTP errors when an optional dependency is missing.

## UI

`static/index.html` is a server-served, dark, dense operational screen: session header, health strip, navigation rail, search bar, filter rail, result grid, tracking-path panel, and clip playback. Styling is industrial, with sharp borders, a green accent, and monospace metadata. Rendered search fields are HTML-escaped.

## MCP

`mcp_server/server.py` registers `search_videos`, `list_cameras`, and `summarize_video` on the `video-search` stdio server. It imports the core modules. It does not reimplement fusion. See [MCP](mcp.md).

## Data stores

| Store | Holds |
|---|---|
| PostgreSQL | Videos, detections, transcripts, users, audit logs; planned `video_events` and `camera_transitions` |
| Qdrant | Frame embeddings and filter payloads |
| Redis | Celery broker |
| Filesystem | Original uploads and cached clips |

Table columns are listed in [Data model](data-model.md).

## Deployment shape

One Compose project runs the API, worker, Redis, PostgreSQL, and Qdrant. Uploads stay on local disk. Splitting workers onto more hosts is compatible with the queue design and is not how the default Compose file is arranged.

See [Deployment](deployment.md) and [Configuration](configuration.md).

## Planned intelligence layer

v1.0 would sit beside the video core:

```text
Incident / person / victim / location / station records
                    │
                    ▼
          normalized, validated records
                    │
        ┌───────────┼───────────┐
        ▼           ▼           ▼
     spatial     temporal     graph
                    │
                    ▼
        MO analysis, anomaly alerts, evidence links
                    │
                    ▼
            this video search core
```

That layer is specified in the PRD. Corresponding ingestion, dashboards, and graph code are not in the v0.4 tree. Build it as an additional records layer that links to searchable video, and keep analyst review in front of any alert.

## Design constraints that are already binding

- Lazy model load: CLIP is constructed on first embed or index, not at process import.
- Batch object lookup: one detection query for the candidate set.
- Atomic clip publish: readers see a cache file only after FFmpeg succeeds.
- UUID gate: video IDs are constrained before path joins.
- Shared core: a retrieval change lands in `core/search.py` once.
