# EvidenceGuard — Final Project Report

**Natural-language semantic search over recorded video, running fully on-premise.**

Version 0.3.0.0 · Last updated 2026-07-14

---

## 1. What it does

EvidenceGuard lets an operator upload recorded footage and later find moments by
describing them in plain language — "person in a red shirt near the north gate
after 1:30" — instead of scrubbing timelines by hand. It combines three signals:
visual similarity (CLIP), detected objects (YOLO), and speech (Whisper), all
indexed locally with no cloud dependency at query time. Each result is a short,
playable clip cut on demand.

## 2. Delivery against the roadmap

| Month | Scope | Status |
|-------|-------|--------|
| 1 — Core pipeline | Ingestion, frame sampling, CLIP embeddings, search API | Done |
| 2 — AI + production DBs | Whisper transcription, YOLO detection, Qdrant, PostgreSQL, minimal UI | Done |
| 3 — Security, filters, hardening | JWT auth + RBAC, audit log, inline query filters, error handling + retries, Docker | Done (v0.3.0.0) |
| 4 — Testing & deployment | Test suite + CI, perf tuning, deploy, docs | In progress (this report + diagrams + CI done; deploy/tuning pending an environment) |

## 3. Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full diagrams. In brief:

- **API** (FastAPI) handles auth, upload, search, and on-demand clip extraction, and serves the single-page UI.
- **Workers** (Celery) run the heavy pipeline: ffmpeg frame sampling → CLIP embeddings → Qdrant, plus YOLO object detection and Whisper transcription → PostgreSQL.
- **Qdrant** stores 512-d frame vectors with payload-indexed `camera_id` and `timestamp` for filtered search.
- **PostgreSQL** stores video metadata, detections, transcripts, users, and the audit log.
- **Redis** brokers work between the API and the workers.
- Everything runs under Docker Compose on one host; model weights live in a cached volume so nothing downloads at runtime. An optional GPU overlay accelerates inference.

## 4. Search behavior

A query is parsed for inline filters (`camera:`, `object:`, `after:`, `before:`;
explicit query params override inline ones), embedded with CLIP, and matched in
Qdrant with camera/time filtering. Object-label filters prune hits that lack a
matching detection within ±2 seconds. Results carry a `clip_url`; the UI fetches
each clip with its auth token and plays it from a `blob:` URL.

## 5. Quality & testing

- **46 automated tests** (pytest) cover auth and role paths, natural-language query parsing, filtered search and its error paths, upload validation, and clip cache/failure/traversal handling.
- **CI** runs the full suite on every push and PR ([.github/workflows/test.yml](.github/workflows/test.yml)).
- A multi-specialist pre-landing review (security, performance, testing, API contract, maintainability, design) ran on the Phase 3 diff; findings were fixed before merge — including a broken clip-playback path, an XSS vector, a path-traversal hole, an ffmpeg partial-cache bug, and an N+1 in search.
- **/qa** on the running app caught and fixed a critical bug: transformers 5.x changed the CLIP embedding API and broke every search; pinned `transformers<5.0.0`.

## 6. Security posture

- JWT (HS256) auth on all endpoints; PBKDF2-hashed passwords.
- Roles: `admin`, `investigator` (upload + search), `viewer` (search only).
- Audit log for login, upload, search, and user creation.
- Upload type/size validation, UUID-validated clip IDs (path-traversal safe), HTML-escaped result rendering.

## 7. Known gaps & deferred work

Tracked in [TODOS.md](TODOS.md). The notable ones:

- **Audio-transcript search (P1).** Whisper transcripts are ingested but not yet queried at search time — the design's cross-modal "search on sound" capability is not wired up.
- **Fail-closed on default credentials (P1).** A stock deploy still uses `dev-secret-change-me` / `admin`/`admin` (env-overridable, but exploitable if unset).
- **Docker end-to-end verification (P1).** The unit suite proves code logic; the full stack (compose boot, <3s latency, in-browser playback, GPU overlay) has not been run and verified.
- **Dependency lockfile (P2)** and **test isolation from the shared `uploads/` dir (P2)**.

## 8. Remaining Phase 4 work

- **Live integration tests** against the running Compose stack (needs Docker).
- **Performance tuning** — GPU worker throughput, indexing speed, search latency benchmarks (needs the stack).
- **Deployment** of the demo environment (needs a target host or cloud account).

These are prepared but not executed here because this environment has neither
Docker nor a deploy target. With an environment available, the path is: `docker
compose up`, run the integration/latency checks against it, then deploy the same
compose stack to the chosen host.
