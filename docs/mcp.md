# MCP

The Model Context Protocol server lets a local agent search and summarize indexed footage through the same Python core as the HTTP API. It does not scrape the war-room UI and does not keep a second fusion implementation.

## Run

From the project environment, with PostgreSQL, Qdrant, and the indexed data reachable through the same environment variables as the API:

```bash
python -m mcp_server.server
```

| Setting | Value |
|---|---|
| Server name | `video-search` |
| Transport | stdio |
| Module | `mcp_server/server.py` |

Point the MCP host at that command. The process speaks MCP on standard input and output.

## Tools

### `search_videos`

Runs hybrid retrieval in `core/search.py`.

| Argument | Meaning |
|---|---|
| `query` | Natural-language text. Inline `camera:`, `object:`, `after:`, and `before:` tokens are parsed the same way as `GET /search` |
| `camera_id` | Optional camera filter; overrides an inline camera token |
| `start_ts` | Optional start time in seconds |
| `end_ts` | Optional end time in seconds |
| `object_label` | Optional detection label |
| `limit` | Maximum results |

The return value matches the core search structure used by the API: normalized text, resolved filters, and ranked hits with video ID, timestamp, score, supporting signals, and a clip URL.

Clip bytes are still fetched over HTTP with a user JWT. The tool returns the URL; it does not bypass authentication on `GET /videos/{id}/clip`.

### `list_cameras`

Returns a sorted list of distinct `camera_id` values stored on uploaded videos. Use it to discover legal values for `camera_id` before searching.

### `summarize_video`

Runs `core/summarizer.py`.

| Argument | Meaning |
|---|---|
| `video_id` | Indexed video |
| `chunk_seconds` | Window size; default 30 |
| `backend` | `local` or `anthropic` |

`local` needs no network. `anthropic` needs `ANTHROPIC_API_KEY` and stays inside the indexed captions.

## How this stays aligned with the API

```text
MCP tool  ──►  core.search / core.summarizer  ◄──  FastAPI handler
```

Change ranking, fusion weights, or summary chunking in `core/`. Both front doors pick up that change. Do not fork retrieval logic inside `mcp_server/`.

## Expectations for the caller

- Call tools only against footage the operator is allowed to review.
- Present hits as candidates with camera, timestamp, and score.
- Leave identity, intent, and investigative conclusions to the analyst.
- Prefer `backend=local` when the host must stay offline.

Tool coverage in CI lives in `tests/test_mcp_server.py`. See [Testing](testing.md).
