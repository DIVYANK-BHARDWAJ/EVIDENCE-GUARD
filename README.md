# EvidenceGuard

**Ask the footage. Get the evidence. Keep the analyst in charge.**

EvidenceGuard is an on-premise, AI-assisted evidence platform for recorded CCTV and bodycam video. An authorized operator uploads footage once. Background workers index what is seen, detected, and said. Investigators then search in plain language and jump to ranked, timestamped, playable clips.

| | |
|---|---|
| Product | EvidenceGuard |
| Documented version | `0.4.0.0` |
| Team | Binary Titans — Divyank Bhardwaj, Azman Shaikh, Madhuri Jena, Raj Nandini |
| Context | AWS Innovation Challenge 2026 |
| Implementation | [DIVYANK-BHARDWAJ/EvidenceGuard](https://github.com/DIVYANK-BHARDWAJ/EvidenceGuard) |
| Principle | Evidence-first: models surface candidates. Analysts decide. |

A query such as `person in red shirt camera:gate-north object:person after:1:30` is answered from three local signals at once: visual meaning (CLIP), object detections (YOLOv8), and speech (Whisper). Fusion ranks moments where those signals agree. The default search path makes no cloud call.

This repository holds the product and technical documentation for that system. The sections below describe the operator workflow and the core architecture. Deeper references live in [`docs/`](docs/README.md).

---

## What the current release does

Version 0.4 is an evidence-search foundation, already specified as implemented and covered by 46 offline automated tests:

- Upload CCTV or bodycam files and index them asynchronously.
- Embed frames with CLIP, detect objects with YOLOv8n, and transcribe speech with Whisper.
- Search with natural language plus camera, time, and object filters.
- Fuse visual, transcript, and object rankings with weighted Reciprocal Rank Fusion (RRF).
- Optionally rerank the shortlist locally or with Claude.
- Play an authenticated clip centered on each hit, and summarize a video timeline.
- Expose the same retrieval core over HTTP and over MCP.
- Require JWT authentication, role-based access, and an audit record of protected actions.

Incident records, crime dashboards, relationship graphs, modus-operandi analysis, and anomaly alerts are the v1.0 KSP intelligence roadmap. They are specified, and they are not part of the v0.4 implementation.

The system does not perform facial recognition, assign guilt or criminality scores, or make automated enforcement decisions.

---

## Operator workflow

Investigators, analysts, administrators, and MCP clients share one evidence index. People use the war-room web UI. Agents use three MCP tools. Both call the same search core.

```mermaid
flowchart LR
  A[1. Upload] --> B[2. Index]
  B --> C[3. Ask]
  C --> D[4. Filter]
  D --> E[5. Review]
  E --> F[6. Summarize]
```

### 1. Authenticate

The operator signs in and receives a JWT. Roles are `admin`, `investigator`, and `viewer`.

| Role | Upload | Search and review | Manage users |
|---|---|---|---|
| Administrator | Yes | Yes | Yes |
| Investigator | Yes | Yes | No |
| Viewer | No | Yes | No |

Login, upload, search, user creation, and summarization are written to the audit log.

### 2. Upload

An investigator or administrator submits a video (`.mp4`, `.avi`, `.mov`, `.mkv`, `.webm`) and an optional camera ID.

`POST /videos` streams the file in 1 MiB chunks, enforces `MAX_UPLOAD_MB`, stores `uploads/<video_id>.<ext>`, creates a PostgreSQL row with status `processing`, writes an audit event, and returns immediately. Indexing does not block the request.

### 3. Index

A Celery worker on Redis runs the indexing pipeline:

1. Sample frames at about 1 FPS.
2. Run YOLOv8n and store detections in PostgreSQL.
3. Compute normalized 512-dimensional CLIP embeddings and store them in the Qdrant collection `video_frames` (cosine distance), with `video_id`, `camera_id`, and `timestamp` payloads.
4. Extract audio and dispatch Whisper (`base`), which writes timestamped transcript segments.
5. Mark the video `indexed` or `failed`.

CUDA is used when a GPU is present. Otherwise the same pipeline runs on CPU.

### 4. Ask and filter

The operator types a plain-language question. Inline tokens narrow the search; explicit API parameters override them.

| Token | Effect | Example |
|---|---|---|
| `camera:<id>` | Restrict to one camera | `camera:gate-north` |
| `object:<label>` | Require a detection near the hit | `object:person` |
| `after:<time>` | Lower time bound | `after:1:30` |
| `before:<time>` | Upper time bound | `before:5:00` |

Accepted time forms are seconds (`90`), `MM:SS` (`1:30`), and `HH:MM:SS` (`0:01:30`).

```text
person in red shirt camera:gate-north object:person after:1:30
```

resolves to query text `person in red shirt`, camera `gate-north`, object `person`, and start time `90` seconds.

### 5. Review ranked clips

Each hit includes the video, camera, timestamp, fused score, supporting object and transcript signals, and a clip URL spanning about five seconds before and after the hit. The browser fetches that MP4 with the bearer token and plays it. FFmpeg encodes H.264/AAC, writes a temporary `.part` file, and renames it into `uploads/cache/` only after success. Clips are capped at 60 seconds, and the cache keeps at most 100 files.

### 6. Summarize

`GET /videos/{video_id}/summarize` builds a timeline from indexed detections and transcripts in fixed windows (default 30 seconds). The local backend is deterministic and offline. The Anthropic backend asks Claude for a short factual narrative and is instructed to stay inside the supplied captions.

### Agentic path

An MCP host starts `python -m mcp_server.server` (`video-search` over stdio) and calls `search_videos`, `list_cameras`, or `summarize_video`. Those tools delegate to `core.search` and `core.summarizer`.

A recommended review pattern: state the hypothesis, inspect which signals matched, watch more than one clip, check transcript and object evidence, keep the source timestamps, and record the analyst's conclusion separately from the model ranking.

---

## Core architecture

The default deployment is one Docker host: API, worker, Redis, PostgreSQL, Qdrant, and local upload storage. Query execution for the local pipeline does not require cloud access. An optional Compose overlay gives the worker one NVIDIA GPU and sets Celery concurrency to 1.

```mermaid
flowchart TB
  subgraph clients [Clients]
    UI["War-room UI<br/>static HTML"]
    Agent["MCP client<br/>stdio, 3 tools"]
  end

  subgraph app [Application]
    API["FastAPI<br/>auth, upload, search, clip,<br/>transcript, summarize, status"]
    Core["Shared core<br/>embed, hybrid search, rerank, summarize"]
  end

  subgraph data [Data]
    PG[("PostgreSQL 15<br/>videos, detections, transcripts,<br/>users, audit")]
    QD[("Qdrant<br/>512-d CLIP vectors")]
    FS["Local uploads and clip cache"]
  end

  subgraph async [Indexing]
    Redis[("Redis")]
    Worker["Celery worker"]
    CLIP["CLIP ViT-B/32"]
    YOLO["YOLOv8n"]
    Whisper["Whisper base"]
  end

  UI -->|"HTTP + JWT"| API
  Agent --> Core
  API --> Core
  API --> PG
  API --> FS
  Core --> PG
  Core --> QD
  API --> Redis
  Redis --> Worker
  Worker --> CLIP
  Worker --> YOLO
  Worker --> Whisper
  Worker --> PG
  Worker --> QD
  Worker --> FS
```

### Technology stack

| Layer | Choice |
|---|---|
| API | FastAPI, Uvicorn, SQLAlchemy 2 |
| Web UI | Server-served static HTML war room |
| Relational store | PostgreSQL 15 |
| Vector store | Qdrant, cosine similarity |
| Queue | Redis + Celery |
| Vision | OpenAI CLIP ViT-B/32 |
| Detection | YOLOv8n (Ultralytics) |
| Speech | OpenAI Whisper base |
| Media | FFmpeg, OpenCV; Pillow / torchvision on CPU; optional CUDA / CV-CUDA |
| Auth | JWT (PyJWT), PBKDF2 password hashes |
| Agents | MCP Python SDK |
| Optional LLM | Anthropic SDK, used only for rerank and summarize |
| Tests | pytest, pytest-asyncio, httpx |
| Deploy | Docker Compose, optional GPU overlay |

### Repository layout

```text
EvidenceGuard/
├── api/                 # FastAPI app, JWT/RBAC, query parser
├── common/              # SQLAlchemy models and DB/Qdrant setup
├── core/                # CLIP embedding, hybrid search, rerank, summarize
├── ingestion/           # Standalone frame and audio extraction
├── mcp_server/          # MCP tools over the shared core
├── scripts/             # E2E smoke helper, tsvector migration
├── static/              # War-room UI
├── tests/               # Offline pytest suite
├── workers/             # Celery app, vision, audio, GPU/CPU preprocess
├── Dockerfile
├── docker-compose.yml
└── docker-compose.gpu.yml
```

Ownership of the v0.4 layers: Divyank Bhardwaj (`api/`, `common/`), Azman Shaikh (`static/`, Docker, CI), Madhuri Jena (`workers/`), Raj Nandini (`core/`, `mcp_server/`).

### Seven-stage retrieval

Search is hybrid. Modalities are retrieved separately, then fused. Reranking refines the shortlist and does not replace retrieval.

```text
score(hit) = Σ  weight / (k + rank + 1)     k = 60
```

Hits are keyed by `(video_id, rounded timestamp)`, so CLIP, a YOLO detection, and a spoken phrase on the same second reinforce one result.

| Stage | What happens | Weight |
|---|---|---|
| 1. Embed | CLIP encodes the normalized query as a 512-d vector | — |
| 2. Visual | Qdrant cosine top-K, filtered by camera and time. Over-fetches when an object filter or rerank is on | visual `1.0` |
| 3. Object | One batched PostgreSQL lookup; a hit survives `object:<label>` only with a matching detection within ±2 seconds | object `0.6` |
| 4. Speech | PostgreSQL full-text search on `text_search_vector` (GIN index) | lexical `0.8` |
| 5. Fuse | Weighted RRF across the three ranked lists | — |
| 6. Rerank | Off, local token-overlap, or Claude `0–1` score | — |
| 7. Clip | Each result gets `/videos/{id}/clip?start={t-5}&end={t+5}` | — |

### Main HTTP surface

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | War-room UI |
| `GET` | `/status` | PostgreSQL, Qdrant, and Redis health |
| `POST` | `/videos` | Upload and enqueue indexing |
| `GET` | `/videos` | Recent uploads and status |
| `GET` | `/search` | Hybrid search |
| `GET` | `/videos/{video_id}/clip` | Authenticated MP4 clip |
| `GET` | `/videos/{video_id}/transcripts` | Ordered transcript segments |
| `GET` | `/videos/{video_id}/summarize` | Timeline summary |
| `GET` | `/events/track` | Prototype visual/lexical events and camera transitions |

Protected routes require a bearer token. Video IDs are checked as UUID-shaped values before any filesystem access.

### Run the stack

```bash
docker compose up --build
```

Open `http://localhost:8000`.

GPU overlay, on a Linux host with an NVIDIA GPU and the NVIDIA Container Toolkit:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up --build
```

Without Docker, install `requirements.txt`, run PostgreSQL, Qdrant, and Redis, then:

```bash
uvicorn api.main:app --host 0.0.0.0 --port 8000
celery -A workers.celery_app worker --loglevel=info -Q celery,vision,audio
python -m mcp_server.server
pytest tests/ -v
```

Compose defaults include `JWT_SECRET=dev-secret-change-me` and `ADMIN_USERNAME` / `ADMIN_PASSWORD` of `admin` / `admin`. Override them before any deployment that holds real footage. Fail-closed rejection of those defaults is a v0.5 hardening item, not current behavior.

Full Docker end-to-end verification and production latency benchmarks are still pending. The search-latency target is under 3 seconds on a warm indexed set; that figure is a target, not a measured result.

---

## Facial authentication — demo feature

Operators can sign in with a password or, after an administrator enrolls them, with Face ID. The camera path uses a local FaceNet model (`facenet-pytorch`: MTCNN and InceptionResnetV1). Templates are stored in PostgreSQL `face_profiles`. The same JWT issued by password login is issued after a face match.

Face authentication is used only for authenticating consenting enrolled EvidenceGuard operators. It is not used to identify people in uploaded evidence.

Set `FACE_AUTH_ENABLED=false` to turn the feature off without affecting password login. Enrollment, thresholds, and limits are documented in [docs/face-auth.md](docs/face-auth.md).

---

## Documentation

| Guide | Contents |
|---|---|
| [Documentation index](docs/README.md) | Map of every guide |
| [Getting started](docs/getting-started.md) | Install, first upload, first search |
| [Workflow](docs/workflow.md) | Operator, admin, and agent journeys |
| [Architecture](docs/architecture.md) | Components, indexing, retrieval, UI |
| [API reference](docs/api.md) | HTTP endpoints and response shapes |
| [MCP](docs/mcp.md) | Agent tools |
| [Data model](docs/data-model.md) | PostgreSQL tables and Qdrant payloads |
| [Configuration](docs/configuration.md) | Environment variables |
| [Deployment](docs/deployment.md) | Compose, GPU overlay, process model |
| [Security](docs/security.md) | Auth, audit, guardrails, hardening |
| [Development](docs/development.md) | Layout, local run, conventions |
| [Testing](docs/testing.md) | pytest, CI, end-to-end smoke |
| [Roadmap](docs/roadmap.md) | v0.4 through the KSP platform |
| [Glossary](docs/glossary.md) | Terms used in the product |
| [Contributing](docs/contributing.md) | How to propose changes |

Source documents in this repository:

- [Product requirements](EvidenceGuard_PRD.md)
- [Technical documentation](EvidenceGuard_Technical_Documentation.md)
