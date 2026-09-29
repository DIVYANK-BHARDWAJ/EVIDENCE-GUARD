# Configuration

Runtime settings come from the environment. The local search path needs database URLs and a JWT secret. Model backends and the optional Claude key change only rerank and summarization.

## Core services

| Variable | Example | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql://user:password@localhost:5432/ctrlf_db` | SQLAlchemy connection for metadata, detections, transcripts, users, and audit logs |
| `QDRANT_URL` | `http://localhost:6333` | Vector database for CLIP frame embeddings |
| `REDIS_URL` | `redis://localhost:6379/0` | Celery broker |
| `ENVIRONMENT` | `development` | Deployment label used by the process |

If PostgreSQL or Qdrant is unreachable, `/status` reports the dependency disconnected or degraded. Do not review evidence against a degraded status.

## Authentication

| Variable | Compose default | Purpose |
|---|---|---|
| `JWT_SECRET` | `dev-secret-change-me` | Signs access tokens |
| `API_SECRET_KEY` | unset in some docs; set a strong value | Application secret |
| `ADMIN_USERNAME` | `admin` | Bootstrap administrator |
| `ADMIN_PASSWORD` | `admin` | Bootstrap administrator password |

Override all three identity settings anywhere the host can see real footage. v0.4 still boots if the defaults are left in place. Rejecting those defaults at startup is scheduled for v0.5, so configuration has to change before then. See [Security](security.md).

## Operator face login

Face authentication is a separate login option for consenting enrolled operators. It does not identify people in uploaded evidence. Details and limits are in [Facial authentication](face-auth.md).

| Variable | Default | Purpose |
|---|---|---|
| `FACE_AUTH_ENABLED` | `true` | `false` hides the camera login and rejects biometric endpoints. Password login stays available |
| `FACE_MATCH_THRESHOLD` | `0.65` | Minimum FaceNet cosine similarity. Calibrate on the enrolled team |
| `FACE_MATCH_MARGIN` | `0.08` | Required gap between the best and second-best candidate |
| `FACE_MAX_IMAGE_MB` | `5` | Maximum upload for one capture |
| `FACE_LIVENESS_ENABLED` | `false` | When `true`, login also requires a head-turn challenge. This is not spoof detection |
| `FACE_EMBEDDING_ENCRYPTION_KEY` | unset | Optional Fernet key for templates at rest. Do not commit a real key |
| `TORCH_HOME` | container `/models` | FaceNet weight cache, shared with the model volume |
| `PUBLIC_APP_URL` | `http://127.0.0.1:8000` | Base URL used in the admin Face ID review link |
| `FACE_ENROLLMENT_ADMIN_NOTIFICATION_ENABLED` | `true` | Send the Brevo review notice. The mail has no photographs |
| `FACE_ENROLLMENT_REQUEST_TTL_HOURS` | `24` | Pending request lifetime. Expired images are deleted |
| `FACE_ENROLLMENT_MAX_IMAGE_MB` | `5` | Maximum size of one enrollment capture |
| `FACE_ENROLLMENT_REQUIRED_SAMPLES` | `5` | Enrollment always requires five captures |
| `FACE_ENROLLMENT_ADMIN_EMAIL` | unset | Comma-separated review recipients. Empty uses active admin accounts |

## Ingestion and models

| Variable | Purpose |
|---|---|
| `MAX_UPLOAD_MB` | Reject uploads larger than this size while streaming |
| `CLIP_MODEL_ID` | Hugging Face ID for the CLIP checkpoint. Default behavior loads `openai/clip-vit-base-patch32` |
| `HF_HOME` | Hugging Face cache directory |
| `XDG_CACHE_HOME` | General cache directory for model files |
| `CUDA_VISIBLE_DEVICES` | GPU overlay sets this to `0` |

Whisper uses the `base` checkpoint inside the audio worker. YOLOv8n is loaded by the vision worker. Those choices are code defaults, not environment switches in the reviewed configuration.

`transformers` must stay on the 4.x line (`>=4.35.0,<5.0.0`). A 5.x install has broken CLIP features in this project before.

## Rerank and summary backends

| Variable | Values | Purpose |
|---|---|---|
| `RERANK_BACKEND` | off, `local`, `anthropic` | Default post-fusion reranker. A request can still pass `rerank` |
| `SUMMARIZE_BACKEND` | `local`, `anthropic` | Default timeline summarizer |
| `ANTHROPIC_API_KEY` | API key | Required only for the `anthropic` backend |

`local` performs no network call. Leave the Anthropic key unset on hosts that must stay offline, and keep both backends on `local`.

## GPU overlay

`docker-compose.gpu.yml` is combined with the base file. It reserves one NVIDIA GPU for the worker and sets Celery concurrency to 1 so a single model stack occupies the device. The preprocessor still falls back to CPU when CUDA is missing, including when only the base Compose file is used.

## Transcript search

Lexical retrieval depends on a generated column, not only on an environment variable. After PostgreSQL is up, apply:

```text
scripts/migrate_tsvector.sql
scripts/migrate_accounts.sql
```

`scripts/migrate_accounts.sql` adds operator email, account status, and the email-verification and login-challenge tables. It does not drop `users`. The API also adds missing user columns on startup.

## Operator accounts and Neon

`DATABASE_URL` selects the PostgreSQL server. A local URL and a Neon pooled URL (`sslmode=require`, host containing `-pooler`) use the same SQLAlchemy models. CLIP frame vectors stay in Qdrant.

Set `ADMIN_EMAIL` before turning on `EMAIL_OTP_ENABLED` for the seeded administrator. Existing operators with no email cannot receive a login code until an administrator assigns one. Public registration always creates a `viewer` in `pending_email_verification`. With `REQUIRE_ADMIN_ACCOUNT_APPROVAL=false`, email verification makes the account active. With `true`, an administrator must approve it.

Brevo receives only the operator name, username, email, and one-time code. It does not receive FaceNet templates or evidence. Leave `BREVO_API_KEY` and `DATABASE_URL` out of the browser and out of git.

## CI-only behavior

The GitHub Actions workflow uses Python 3.12, installs CPU PyTorch wheels, disables Hugging Face network access, and injects a deterministic JWT secret. Those constraints are for `pytest`. They are not a production configuration.

## What is not configurable yet

- RRF weights (`1.0` / `0.8` / `0.6`) and `k = 60`
- Object match window (±2 seconds)
- Clip window (timestamp ±5 seconds) and 60-second maximum
- Clip cache cap (100 files)
- Frame sample rate (about 1 FPS)
- Summary chunk default (30 seconds), except by query parameter `chunk_seconds`

Changing those means a code change in `core/` or the clip handler, plus tests. See [Contributing](contributing.md).
