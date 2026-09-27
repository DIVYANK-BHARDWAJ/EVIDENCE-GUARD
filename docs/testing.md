# Testing

Automated tests cover the evidence-search core offline. They do not replace a Docker upload-to-playback run. Both layers are described here.

## Unit and API suite

```bash
pytest tests/ -v
```

The reviewed tree reports 46 tests. They substitute models and use lightweight database and vector-store stand-ins so the suite never downloads CLIP, YOLO, or Whisper and never needs a live Qdrant.

| File | Covers |
|---|---|
| `tests/conftest.py` | Shared fixtures |
| `tests/test_api.py` | HTTP behavior, including clips and search routes |
| `tests/test_auth.py` | Login, roles, access checks |
| `tests/test_deps.py` | Dependency wiring |
| `tests/test_query_parser.py` | Inline filters and time formats |
| `tests/test_search.py` | Hybrid retrieval orchestration |
| `tests/test_fusion.py` | RRF weights, keying by video and second |
| `tests/test_reranker.py` | Local and Anthropic rerank adapters |
| `tests/test_summarizer.py` | Chunk captions and local summary |
| `tests/test_mcp_server.py` | MCP tool delegation |

## Continuous integration

The workflow runs on Ubuntu with Python 3.12. It installs CPU-only PyTorch wheels, disables Hugging Face network access, sets a fixed CI JWT secret, and runs the full pytest suite.

A green CI run means the offline tests passed. It does not mean Compose, FFmpeg clips, or GPU preprocessing were exercised.

## Behaviors the suite should keep true

- A supported upload from an investigator creates a `processing` record and a video ID.
- `object:<label>` drops hits that lack a detection within ±2 seconds.
- A transcript term can produce a lexical hit that participates in fusion.
- Malformed video IDs never reach the filesystem.
- Local summarization works with no network.
- MCP search, list-cameras, and summarize call the shared core.
- Login, upload, search, and summarize write audit actions.

Acceptance language for these cases is in the PRD, section 16.

## End-to-end

`scripts/e2e_smoke.py` is the in-repo helper for a real stack. The intended sequence:

1. Start Compose.
2. Confirm PostgreSQL, Qdrant, and Redis.
3. Upload a sample video.
4. Wait until the worker marks it `indexed`.
5. Run a natural-language search with a camera or time filter.
6. Fetch transcripts.
7. Request a clip and confirm the MP4 plays.
8. Note search and clip latency.

The reviewed documentation states that this full Docker verification was still pending in the environment that produced v0.4. Run it on any machine you plan to demo, and record the result separately from the pytest count.

Additional integration checks called for by the PRD:

- GPU overlay on an NVIDIA host
- Health behavior when one dependency is down
- Latency against the under-3-second warm-search target

## Gaps to close in the tests themselves

- Filesystem isolation for upload and cache directories, so cases do not share `uploads/`.
- Idempotent-retry coverage once worker redelivery is safe.
- A locked-dependency install check once a lockfile exists.

Add tests in the existing files when you change the matching module. See [Development](development.md).
