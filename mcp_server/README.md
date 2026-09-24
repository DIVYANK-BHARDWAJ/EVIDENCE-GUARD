# Video Search MCP Server

Exposes the video-search system as [Model Context Protocol](https://modelcontextprotocol.io)
tools, so agent hosts (Claude Desktop, IDE agents, custom MCP clients) can search
indexed video segments directly. This mirrors NVIDIA's VSS blueprint, which
exposes its search agent over MCP.

The server is a thin wrapper: it opens a DB session + Qdrant client using the
same `common.database` accessors the HTTP API uses, and delegates the actual
retrieval to `core.search.search_segments`.

## Running

From the repository root, using the project venv:

```bash
python -m mcp_server.server
```

This starts the server named **`video-search`** over the **stdio** transport
(the default MCP transport for local agent hosts). It reads the same environment
variables as the rest of the app:

- `DATABASE_URL` — Postgres connection string (default `postgresql://user:password@postgres:5432/ctrlf_db`)
- `QDRANT_URL` — Qdrant endpoint (default `http://qdrant:6333`)

## Tools

### `search_videos`

Hybrid semantic + lexical video-segment search.

| Argument       | Type            | Default | Description |
|----------------|-----------------|---------|-------------|
| `query`        | `str`           | —       | Natural-language search text. May embed inline filters like `camera:front object:person after:100 before:200`. |
| `camera_id`    | `str \| None`   | `None`  | Restrict to a single camera. |
| `start_ts`     | `float \| None` | `None`  | Match segments at/after this timestamp (seconds). |
| `end_ts`       | `float \| None` | `None`  | Match segments at/before this timestamp (seconds). |
| `object_label` | `str \| None`   | `None`  | Require a detected object of this label near the hit. |
| `limit`        | `int`           | `5`     | Max number of fused results. |

Returns a dict: `{"query", "parsed_text", "filters", "results": [...]}`.

### `list_cameras`

Returns a sorted list of the distinct `camera_id` values known to the system
(from ingested videos).

### `summarize_video`

Summarizes a video's indexed activity into a timeline narrative — chunks the
video's transcripts + object detections into per-segment captions and aggregates
them (the summarization half, mirroring NVIDIA VSS). Args: `video_id`,
`chunk_seconds` (default 30), `backend` (`local` offline default, or `anthropic`
with `ANTHROPIC_API_KEY`; falls back to the `SUMMARIZE_BACKEND` env var). Returns
`video_id`, `chunk_seconds`, `backend`, `chunks`, and a `summary` string.

## Example MCP client config

Agent hosts that read an `mcpServers` config block (e.g. Claude Desktop's
`claude_desktop_config.json`) can register this server like so:

```json
{
  "mcpServers": {
    "video-search": {
      "command": "python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "/absolute/path/to/video-search-mvp",
      "env": {
        "DATABASE_URL": "postgresql://user:password@localhost:5432/ctrlf_db",
        "QDRANT_URL": "http://localhost:6333"
      }
    }
  }
}
```

To use the project virtualenv explicitly, point `command` at the venv
interpreter instead:

```json
{
  "mcpServers": {
    "video-search": {
      "command": "/absolute/path/to/video-search-mvp/.venv/bin/python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "/absolute/path/to/video-search-mvp"
    }
  }
}
```

## Dependency

Requires the official MCP Python SDK: `mcp` (developed/tested against `1.28.1`).
Add it to `requirements.txt`.
