# Deployment

v0.4 is designed to run on one host: API, worker, Redis, PostgreSQL, Qdrant, and local disk. That host can be CPU-only. A GPU is an overlay for indexing throughput, not a different application.

Full Compose verification in a production-like environment is still an open milestone. Treat the commands below as the intended runbook from the reviewed repository, and confirm `/status`, an upload, indexing, search, and clip playback on the target machine before anyone depends on them.

## Docker Compose

From the implementation repository:

```bash
docker compose up --build
```

The UI and API listen on port 8000:

```text
http://localhost:8000
```

Services started by the base file:

| Service | Role |
|---|---|
| API | Uvicorn serving FastAPI and `static/` |
| Worker | `celery -A workers.celery_app worker` on queues `celery`, `vision`, and `audio` |
| Redis | Broker |
| PostgreSQL 15 | Relational store |
| Qdrant | `video_frames` collection |

Uploads and the clip cache live on a volume mounted as the application `uploads/` directory. Back that volume up with the database if the footage must survive a recreate. Qdrant must be backed up as well, or videos have to be re-indexed.

## GPU overlay

Requirements:

- Linux host
- NVIDIA GPU
- NVIDIA Container Toolkit available to Docker

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up --build
```

The overlay sets `CUDA_VISIBLE_DEVICES=0`, reserves one GPU, and starts Celery with `--concurrency=1`. One worker process owns the GPU so CLIP, YOLO, and Whisper are not scheduled on top of each other.

If CUDA is not visible, preprocessing uses the CPU path and still writes the same PostgreSQL and Qdrant records.

## Process-by-process install

Use this when Compose is not the run environment.

1. Provision PostgreSQL 15, Qdrant, and Redis.
2. Export `DATABASE_URL`, `QDRANT_URL`, `REDIS_URL`, `JWT_SECRET`, `ADMIN_USERNAME`, and `ADMIN_PASSWORD`. See [Configuration](configuration.md).
3. Install FFmpeg on the API host. Clip routes shell out to it.
4. Install Python dependencies:

```bash
python -m pip install -r requirements.txt
```

5. Apply `scripts/migrate_tsvector.sql`.
6. Start the API:

```bash
uvicorn api.main:app --host 0.0.0.0 --port 8000
```

7. Start the worker:

```bash
celery -A workers.celery_app worker --loglevel=info -Q celery,vision,audio
```

8. Optionally start MCP on an operator workstation that can reach the same databases:

```bash
python -m mcp_server.server
```

The first indexing job downloads CLIP, YOLOv8n, and Whisper weights into `HF_HOME` / `XDG_CACHE_HOME` unless those files are already present. Prefetch them on an online build network if the runtime network is closed.

## Health

```text
GET /status
```

Expect `postgres`, `qdrant`, and `redis` to be `connected` and `degraded` to be `false`. A degraded SQLite or in-memory fallback is a development convenience, not a deployment.

## What to change before real evidence

1. Set a unique `JWT_SECRET` and non-default admin credentials.
2. Put TLS in front of port 8000.
3. Restrict which hosts can reach PostgreSQL, Qdrant, Redis, and the API.
4. Keep uploads, database volumes, and Qdrant storage on encrypted disks appropriate to the site.
5. Do not enable the Anthropic backend unless that outbound call is explicitly allowed.
6. Plan capacity from a benchmark: frames per second, videos per hour, GPU memory, and search latency. The product target is under 3 seconds for a warm search. That number is not a measured result for this build.

Login rate limits, startup refusal of default secrets, idempotent retries, a lockfile, and GPU memory limits are v0.5 work. Deploying v0.4 means applying the operational controls above yourself.

## Smoke sequence

After the stack is up, `scripts/e2e_smoke.py` is the helper intended to exercise it. A manual pass that matches the acceptance criteria:

1. `GET /status` is healthy.
2. An investigator uploads a short sample.
3. The video reaches `indexed`.
4. A filtered natural-language search returns hits.
5. `GET /videos/{id}/transcripts` returns segments when speech is present.
6. An authenticated clip request returns a playable MP4.
7. `GET /videos/{id}/summarize?backend=local` returns a timeline.
8. An audit row exists for the upload and the search.

Demo and hackathon data should be synthetic or otherwise non-production footage.
