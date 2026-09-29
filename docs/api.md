# API reference

Base URL in the default Compose deployment: `http://localhost:8000`.

Protected routes require:

```text
Authorization: Bearer <jwt>
```

Roles are `admin`, `investigator`, `analyst`, and `viewer`. `viewer` permissions are a strict subset of `analyst`, and `analyst` is a strict subset of `investigator` and `admin`. Upload and library listing require `evidence.upload` and `evidence.library`, which analysts, investigators, and admins hold. Viewers do not. `evidence.reindex` is investigator and admin only. Search, inline clip playback, transcripts, summaries, comparison, saved searches, bookmarks, and private notes require the matching viewer permission within camera and case grants. Observations, watermarked exports, and reports require analyst permissions. User management, audit listing, and scope grants require `admin`. Viewers cannot call observation, export, or report endpoints. `download=true` and `POST /review/export` stay denied. No role can delete evidence or audit rows.

Video IDs in paths are UUID-shaped. Other IDs never reach the upload directory.

## `GET /`

Redirects to the static war-room UI.

## `GET /status`

Unauthenticated health of the data services.

```json
{
  "postgres": "connected",
  "qdrant": "connected",
  "redis": "connected",
  "degraded": false
}
```

`postgres`, `qdrant`, and `redis` may be `connected` or `disconnected`. Degraded operation can also report `degraded (sqlite)` or `degraded (in-memory)`. `degraded` is `true` when the process is not on the full intended stack.

## `POST /videos`

Multipart upload. Roles: `admin`, `investigator`.

| Field | Required | Meaning |
|---|---|---|
| `file` | Yes | Video bytes. Extensions: `.mp4`, `.avi`, `.mov`, `.mkv`, `.webm` |
| `camera_id` | No | Camera identifier stored on the video and on frame payloads |

Processing:

1. Reject unsupported extensions.
2. Allocate a UUID4 `video_id`.
3. Stream in 1 MiB chunks and abort above `MAX_UPLOAD_MB`.
4. Write `uploads/<video_id>.<ext>`.
5. Insert a `videos` row with status `processing` and `uploaded_by` set to the caller.
6. Append an audit row with action `upload`.
7. Enqueue `process_video_task`.

The response returns as soon as the job is queued. Poll `GET /videos` for `processing`, `indexed`, or `failed`.

## `GET /videos`

Returns recent uploads and their status for an authenticated caller.

## `GET /search`

Hybrid retrieval. Required query parameter: `q`.

| Parameter | Meaning |
|---|---|
| `q` | Natural-language text, optionally containing inline filters |
| `camera_id` | Overrides inline `camera:` |
| `start_ts` | Seconds. Overrides inline `after:` |
| `end_ts` | Seconds. Overrides inline `before:` |
| `object_label` | Overrides inline `object:` |
| `limit` | Maximum hits to return |
| `rerank` | `local`, `anthropic`, or disabled |

Inline grammar, parsed out of `q` before embedding:

```text
camera:<id>
object:<label>
after:<seconds|MM:SS|HH:MM:SS>
before:<seconds|MM:SS|HH:MM:SS>
```

Example:

```text
GET /search?q=red%20car%20camera:gate-north%20after:90&limit=5
```

Example with explicit filters, which win over inline tokens:

```text
GET /search?q=person%20in%20red%20shirt%20camera:gate-north&camera_id=gate-south&object_label=person&start_ts=90&limit=5
```

The handler audits action `search`.

### Result contents

A successful payload includes:

- the normalized query text, with filter tokens removed;
- the resolved camera, object, start, and end filters;
- ranked results.

Each result includes:

- `video_id`
- camera ID when present
- timestamp in seconds
- fused score, and rerank score when reranking ran
- supporting object and transcript signals when they contributed
- clip URL `/videos/{video_id}/clip?start={timestamp-5}&end={timestamp+5}`

Fusion weights, the ±2 second object window, and the RRF constant are fixed in the search core. They are not per-request parameters. See [Architecture](architecture.md).

Object filtering drops a visual hit unless PostgreSQL has a matching detection within ±2 seconds of that timestamp.

## `GET /videos/{video_id}/clip`

Query parameters: `start`, `end` (seconds).

Checks, in order:

1. `video_id` matches a UUID shape.
2. A `videos` row exists.
3. The raw upload exists on disk.
4. `start` is non-negative.
5. Duration is at most 60 seconds.

On a cache miss, FFmpeg writes H.264 video and AAC audio with the `superfast` preset to a sibling `.part` file, then renames it into `uploads/cache/`. If the cache holds more than 100 MP4 files, the oldest are removed.

The response is the MP4. The browser must send the bearer token; the UI does that and plays a blob URL.

## `GET /videos/{video_id}/transcripts`

Ordered Whisper segments for one video:

```json
{
  "video_id": "uuid",
  "start_time": 90.0,
  "end_time": 95.0,
  "text": "example speech"
}
```

The list is the full segment set, not only segments that matched the last search.

## `GET /videos/{video_id}/summarize`

Builds a timeline from indexed detections and transcripts. Does not re-decode the file.

| Parameter | Default | Meaning |
|---|---|---|
| `chunk_seconds` | `30` | Window size for captions |
| `backend` | deployment default | `local` or `anthropic` |

`local` returns a deterministic summary: activity span, object tally, chronological timeline. `anthropic` calls Claude and requires `ANTHROPIC_API_KEY`. The prompt tells the model to stay within the supplied captions.

The handler audits action `summarize`.

## `GET /events/track`

Prototype tracker. It builds candidate visual and lexical events, groups hits that fall close together, and reports camera transitions. Hits outside the caller's camera grants are dropped.

Clip playback is inline (`Content-Disposition: inline`). `download=true` is rejected.

## Review endpoints

Roles: any authenticated user, scoped to authorized cameras.

| Method | Path | Purpose | Audit action |
|---|---|---|---|
| `POST` | `/review/compare` | Exactly two authorized clips. Returns metadata, clip URLs, and `identity_inference: false` | `comparison_session` |
| `GET`/`POST`/`DELETE` | `/review/saved-searches` | Private saved queries | `saved_search` |
| `GET`/`POST`/`DELETE` | `/review/bookmarks` | Private clip bookmarks | `bookmark` |
| `GET`/`POST`/`DELETE` | `/review/notes` | Private notes with video ID and timestamp | `review_note` |
| `POST` | `/review/export` | Always 403 | denied |
| `POST` | `/review/observations` | Analyst observation linked to a video, camera, and time range | `observation_create` |
| `PATCH` | `/review/observations/{id}` | Set `unreviewed`, `confirmed_observation`, or `rejected` | `observation_review` |
| `POST` | `/review/exports` | Watermarked clip export with case reference, reason, hash, and expiry | `export_requested`, `export_approved`, `export_generated`, `export_denied` |
| `GET` | `/review/exports/{id}/download` | One-time download of an authorized export package | `export_downloaded` or `export_expired` |
| `POST` | `/review/reports` | Watermarked case report for authorized videos only | `report_generated` |
| `GET` | `/review/reports/{id}/download` | PDF, or `format=json` / `format=csv` manifest | `report_downloaded` |
| `POST` | `/review/metadata-revisions` | Append-only metadata proposal. Does not overwrite the video row | `metadata_revision` |
| `POST` | `/review/scopes` | Admin-only camera/case grant | `scope_grant` |

Private notes do not update `videos` or other evidence tables.

## Authentication endpoints

Login issues a JWT. Passwords are checked against PBKDF2 hashes. Successful login is audited.

Administrators create users with a unique username, a password, and a role of `admin`, `investigator`, `analyst`, or `viewer`. User creation is audited.

Exact login and user-creation paths follow `api/auth.py` in the implementation repository. Protected evidence routes all share the same bearer-token dependency.

## Errors

The API should answer with HTTP error statuses and a clear message when authentication fails, a role is insufficient, a video ID is malformed, a video is missing, or a dependency needed for that operation is down. Internal exception text should not be returned to the client.

## Related surfaces

The same search and summary behavior is available as MCP tools without these URLs. See [MCP](mcp.md).
