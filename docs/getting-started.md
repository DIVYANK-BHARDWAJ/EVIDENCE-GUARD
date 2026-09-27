# Getting started

This guide gets a local EvidenceGuard stack to the first playable search result. Deployment variants are in [Deployment](deployment.md). Environment variables are in [Configuration](configuration.md).

## What you need

For the default Docker path:

- Docker with Compose
- A supported video file: `.mp4`, `.avi`, `.mov`, `.mkv`, or `.webm`
- Enough disk for model weights, the upload, and the clip cache

For the GPU overlay, also provide a Linux host, an NVIDIA GPU, and a Container Toolkit environment that can reserve that GPU. The GPU path is optional. CPU fallback runs the same indexing and search logic.

The local retrieval path does not call the cloud. An Anthropic API key is required only when rerank or summarize is set to the `anthropic` backend.

## Start with Docker

From the implementation repository:

```bash
docker compose up --build
```

Open `http://localhost:8000`.

`GET /status` reports PostgreSQL, Qdrant, and Redis. A healthy response looks like:

```json
{
  "postgres": "connected",
  "qdrant": "connected",
  "redis": "connected",
  "degraded": false
}
```

`disconnected`, `degraded (sqlite)`, and `degraded (in-memory)` mean a dependency fell back or is unreachable. Treat those states as not ready for evidence review.

## Sign in

Compose ships development credentials:

```text
ADMIN_USERNAME=admin
ADMIN_PASSWORD=admin
```

Use them only on a machine that does not hold real footage. Replace `JWT_SECRET`, `ADMIN_USERNAME`, and `ADMIN_PASSWORD` before any other use. See [Security](security.md).

The admin role can upload, search, and manage users. Create an `investigator` for ingestion and a `viewer` for review-only access.

## Upload footage

From the UI, or with the API:

```bash
curl -X POST http://localhost:8000/videos \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@north-gate.mp4" \
  -F "camera_id=gate-north"
```

The response returns immediately with a video ID. Status starts as `processing`. Poll `GET /videos` until the status is `indexed`. `failed` means the worker did not finish indexing; check the Celery logs before searching that file.

Indexing samples frames at about 1 FPS, runs CLIP and YOLOv8, extracts audio, and transcribes with Whisper. The first run also downloads model weights unless they are already cached.

## Search

```text
person in red shirt camera:gate-north object:person after:1:30
```

Or as an explicit request:

```text
GET /search?q=person%20in%20red%20shirt&camera_id=gate-north&object_label=person&start_ts=90&limit=5
```

Each result includes a clip URL. The UI requests that clip with the bearer token and plays the MP4. A direct `<video src>` without the token cannot authenticate.

## Summarize

After the video is indexed:

```text
GET /videos/{video_id}/summarize?chunk_seconds=30&backend=local
```

`backend=local` stays offline. `backend=anthropic` needs `ANTHROPIC_API_KEY`.

## Run the processes yourself

Install dependencies, and run PostgreSQL 15, Qdrant, and Redis where `DATABASE_URL`, `QDRANT_URL`, and `REDIS_URL` point.

```bash
python -m pip install -r requirements.txt
uvicorn api.main:app --host 0.0.0.0 --port 8000
celery -A workers.celery_app worker --loglevel=info -Q celery,vision,audio
```

Apply transcript search support with `scripts/migrate_tsvector.sql` so lexical retrieval has a `tsvector` column and a GIN index.

Optional agent interface, from a host that can import the project:

```bash
python -m mcp_server.server
```

## Tests without the full stack

```bash
pytest tests/ -v
```

CI runs this suite on Python 3.12 with CPU-only PyTorch wheels and Hugging Face network access disabled. Models and databases are substituted so the suite stays offline. That does not replace a Compose upload-to-playback check. See [Testing](testing.md).

## What to do next

- Walk the roles in [Workflow](workflow.md).
- Read how a query becomes a clip in [Architecture](architecture.md).
- Call individual routes from [API reference](api.md).
