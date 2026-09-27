# Development

Work happens in the implementation repository: [DIVYANK-BHARDWAJ/EvidenceGuard](https://github.com/DIVYANK-BHARDWAJ/EvidenceGuard). This documentation repository describes that tree at version `0.4.0.0`.

## Layout

```text
api/            HTTP, auth, query parsing
common/         SQLAlchemy models, engine, Qdrant init
core/           Embedding, search, rerank, summarize
ingestion/      Standalone chunk extraction
mcp_server/     MCP tools
scripts/        migrate_tsvector.sql, e2e_smoke.py
static/         War-room UI (index.html)
tests/          Offline pytest suite
workers/        Celery, vision, audio, preprocessor
```

| Area | Primary owner on Team Binary Titans |
|---|---|
| `api/`, `common/` | Divyank Bhardwaj — backend and system architecture |
| `static/`, Docker, CI | Azman Shaikh — frontend and DevOps |
| `workers/` | Madhuri Jena — indexing models |
| `core/`, `mcp_server/` | Raj Nandini — search and retrieval |

## Local processes

Install `requirements.txt`, export the variables in [Configuration](configuration.md), and run the datastores.

```bash
uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
celery -A workers.celery_app worker --loglevel=info -Q celery,vision,audio
pytest tests/ -v
```

Queues are `celery`, `vision`, and `audio`. A worker that does not listen on `vision` and `audio` will accept the upload and never index it.

CLIP loads on first use inside `core/embedding.py` and inside the vision worker. Unit tests replace that load. Do not add a test that downloads weights; CI disables Hugging Face network access.

## Where to change behavior

| Change | Edit | Also update |
|---|---|---|
| Route, upload, or clip rules | `api/main.py` | `tests/test_api.py`, [API reference](api.md) |
| Login, roles, audit | `api/auth.py` | `tests/test_auth.py`, [Security](security.md) |
| Inline query syntax | `api/query_parser.py` | `tests/test_query_parser.py` |
| Fusion, filters, ranking | `core/search.py` | `tests/test_search.py`, `tests/test_fusion.py`, MCP tests |
| Rerank scores | `core/reranker.py` | `tests/test_reranker.py` |
| Timeline text | `core/summarizer.py` | `tests/test_summarizer.py` |
| Tables | `common/models.py` | [Data model](data-model.md), migration notes |
| Indexing | `workers/vision_tasks.py`, `workers/audio_tasks.py` | Worker behavior in [Architecture](architecture.md) |
| Agent tools | `mcp_server/server.py` only as a thin wrapper | `tests/test_mcp_server.py` |

Keep retrieval in `core/search.py`. API and MCP should call it, not duplicate it.

## Conventions already in the code

- Stream uploads; do not buffer the whole file before the size check.
- Publish clip files by renaming a completed `.part` file.
- Validate video IDs as UUIDs before joining them onto `uploads/`.
- Batch detection lookups for a candidate set.
- Prefer the local rerank and summary backends in tests and in offline demos.
- HTML-escape any search field the UI inserts into the page.

`requirements.txt` pins an upper bound on Transformers (`<5.0.0`) and leaves other packages more open. A full lockfile is planned. Until it exists, do not bump Transformers to 5.x, and record any other deliberate upgrade in the pull request.

## UI

The interface is one static document, `static/index.html`, served by the API. It is a dense dark layout: health, search, filters, results, tracking path, playback. Match that operational tone when adding controls. Verify upload, search, and clip playback in a browser after UI changes; a screenshot of the shell is not enough.

## Documentation in this repo

Product behavior that operators and reviewers rely on is duplicated into `docs/` from:

- `EvidenceGuard_PRD.md`
- `EvidenceGuard_Technical_Documentation.md`

If you change implemented behavior, update the relevant guide and the source document that stated the old behavior. Mark unfinished work as planned, with the release that owns it, using [Roadmap](roadmap.md).
