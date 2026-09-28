# TODOS

## Search

### Audio transcript search
**What:** Query Whisper transcripts at search time and merge the hits with visual (CLIP) and object-tag results.

**Why:** The approved design's flagship capability is multi-modal search — e.g. "screaming near the north gate" should match on sound. Transcripts are already ingested into `audio_transcripts` but nothing ever reads them, so audio queries silently match on nothing today.

**Context:** Ingestion (`workers/audio_tasks.py`) writes `AudioTranscript` rows (video_id, start/end, text). `/search` in `api/main.py` only queries Qdrant (visual) + `DetectedObject` (object tags). Add a transcript search path (Postgres full-text or a separate embedding) and a result-merging/ranking strategy. Deferred from Phase 3 during `/ship` on 2026-07-14.

**Effort:** L
**Priority:** P1
**Depends on:** None

## Security

### Fail closed on default credentials
**What:** Refuse to start (or force a random password) when `JWT_SECRET` or `ADMIN_PASSWORD` are unset, and reject the literal default values.

**Why:** A stock deploy currently signs JWTs with `dev-secret-change-me` and seeds `admin`/`admin`, both env-overridable but exploitable if someone deploys without setting them — anyone can forge an admin token or log in with known creds. For a surveillance-footage system that's a real risk.

**Context:** `api/auth.py:15` (`JWT_SECRET` default) and `api/auth.py:102` (`ADMIN_PASSWORD` default); `docker-compose.yml` bakes the same fallbacks. Fix: raise at startup if unset/default, or generate and print a random admin password once. Note this changes the out-of-the-box `docker compose up` experience, which is why it was deferred rather than applied during Phase 3 `/ship` on 2026-07-14.

**Effort:** S
**Priority:** P1
**Depends on:** None

### Rate-limit the login endpoint
**What:** Add per-username/per-IP rate limiting and backoff on `/auth/token`.

**Why:** No lockout today means unlimited online password brute-force; PBKDF2's slowness also makes repeated calls a mild DoS amplifier.

**Context:** `api/auth.py` `login()`. Deferred from Phase 3 `/ship`.

**Effort:** S
**Priority:** P2
**Depends on:** None

## Deployment

### Run the Docker end-to-end verification
**What:** Boot the full compose stack and verify the un-run success criteria: stack comes up, search returns in <3s, clips play in the browser, GPU overlay works on an NVIDIA host.

**Why:** The 45-test unit suite proves code logic but nothing has exercised the real stack (Postgres + Qdrant + Redis + Celery workers + model downloads) since Phase 3 was written; the original Docker build was interrupted.

**Context:** `docker-compose.yml` + `docker-compose.gpu.yml`; test scenarios in `test-plan.md`. Run after this PR lands. Deferred from Phase 3 `/ship` on 2026-07-14.

**Effort:** M
**Priority:** P1
**Depends on:** None

## Search — hardening (from review)

### Idempotent worker retries
**What:** Make `process_video_task` retries idempotent — deterministic Qdrant point IDs and guarded child-task dispatch — so a retry doesn't re-embed frames and duplicate vectors / transcript / detection rows.

**Why:** `autoretry_for=(Exception,)` currently re-runs the whole pipeline with fresh `uuid4` point IDs, so any transient failure duplicates index and DB data, degrading search quality over time.

**Context:** `workers/vision_tasks.py`. Use `uuid5(namespace, f"{video_id}:{frame_index}")` for point IDs; delete or upsert existing rows for the video before re-dispatching. Flagged in Phase 3 `/ship` review.

**Effort:** M
**Priority:** P2
**Depends on:** None

## Testing

### Isolate upload/clip tests from the real uploads/ dir
**What:** Make `test_upload_oversize_rejected_413` and the clip tests use a `tmp_path`-backed upload dir instead of writing to and globbing the repo's real `uploads/`.

**Why:** These tests read/write the shared `uploads/` directory, so a stray `.mp4` (left by manual/local testing) makes them fail spuriously — /qa hit exactly this on 2026-07-14 after a local upload. Also unsafe under parallel test runs (fixed filenames collide). Flagged by the testing specialist during the ship review and confirmed live during /qa.

**Context:** Requires an `UPLOAD_DIR` constant in `api/main.py` (paths are hardcoded `uploads/...` f-strings today) that tests can monkeypatch to `tmp_path`, as `test_prune_clip_cache_removes_oldest` already does for `CACHE_DIR`.

**Effort:** S
**Priority:** P2
**Depends on:** None

## Infrastructure

### Pin dependencies with a lockfile
**What:** Add a lockfile or fully-pinned constraints (e.g. `pip freeze > requirements.lock`, or move to `uv`/`pip-tools`) so `>=` ranges can't silently jump a major version.

**Why:** `transformers>=4.35.0` silently resolved to 5.x, whose changed CLIP API broke every search request (ISSUE-QA-001, found by /qa 2026-07-14). Other unpinned deps (`torch`, `qdrant-client`, `ultralytics`) carry the same risk — a fresh `docker build` months from now could pull an incompatible major.

**Context:** Fixed the immediate break by pinning `transformers<5.0.0`; a lockfile prevents the whole class. `requirements.txt` has several open-ended `>=` ranges.

**Effort:** S
**Priority:** P2
**Depends on:** None

## Phase 4 Prerequisites

### Add tsvector GIN index on audio_transcripts
**What:** Create a schema migration that adds a `tsvector` generated column and GIN index on `audio_transcripts.text` for full-text search.

**Why:** The RRF engine needs fast full-text search on transcripts. Without a GIN index, Postgres FTS degrades to full table scans, breaking the 3-second search latency target.

**Context:** `audio_transcripts` table defined in `common/models.py:25-31`. The column is `text = Column(Text)` with no index. Add a `tsvector` generated column and a GIN index. Follows the existing batch query pattern from `api/main.py:286-299` for object detection. Identified during `/plan-eng-review` on 2026-07-14 (D12).

**Effort:** S
**Priority:** P1
**Depends on:** None — can land independently before RRF implementation.

### Add GPU memory management configuration
**What:** Add `CUDA_VISIBLE_DEVICES` per-worker configuration, `cvcuda.set_cache_limit()`, and Celery GPU concurrency limit (1 GPU worker) to the docker-compose and worker configuration.

**Why:** Multiple Celery workers sharing a GPU without memory management will OOM on a T4 (16GB). This is a production failure with no current mitigation.

**Context:** Current `workers/vision_tasks.py:16` uses global `device = 'cuda'`. Celery forks processes that each initialize their own CUDA context. Need `docker-compose.gpu.yml` to set `CUDA_VISIBLE_DEVICES` and Celery `concurrency=1` for GPU workers. Identified during `/plan-eng-review` on 2026-07-14 (D6).

**Effort:** M
**Priority:** P1
**Depends on:** G-1 (GPU pipeline implementation)

## Completed

### Semantic search 500 (CLIP / transformers 5.x)
**What:** `/search` returned 500 because transformers 5.x changed `get_text_features`/`get_image_features` to return a dict-like object, breaking `.norm()`.

**Completed:** v0.3.0.0 (2026-07-14) — pinned `transformers>=4.35.0,<5.0.0`, added a version-guard test. Found and fixed by /qa.
