# Workflow

EvidenceGuard is an evidence-review workspace. Models rank candidate moments. A person decides what those moments mean. This page is the operational path for each kind of user. Component internals are in [Architecture](architecture.md).

## Who uses it

| User | Needs | Does not do |
|---|---|---|
| Investigator | Upload exports, set camera IDs, search, constrain results, play clips, read transcripts, summarize | Manage accounts |
| Viewer / analyst | Search, inspect metadata, play clips, read transcripts and summaries | Upload evidence |
| Administrator | Create users, read audit events, watch service health, set deployment secrets | Treat a model score as a finding |
| MCP client | `search_videos`, `list_cameras`, `summarize_video` | Keep a second copy of retrieval logic |

## Manual review, and what replaces it

Recorded-video review usually means locating a camera, scrubbing the timeline, correlating clocks by hand, checking picture, objects, and speech as separate passes, and cutting clips manually. A new hypothesis starts that loop again.

EvidenceGuard indexes each file once. Later hypotheses are new queries over the same index.

```mermaid
flowchart TD
  login[Sign in] --> upload[Upload video and camera ID]
  upload --> wait[Wait until status is indexed]
  wait --> ask[Ask in plain language]
  ask --> filters[Apply camera, time, and object filters]
  filters --> results[Read ranked hits and their signals]
  results --> play[Play the authenticated clip]
  play --> more{Another hypothesis?}
  more -->|yes| ask
  more -->|no| summary[Optional timeline summary]
  summary --> record[Record the analyst conclusion separately]
```

## Investigator path

### Sign in

Authenticate and keep the JWT for later API and clip requests. The UI attaches it to clip fetches and plays a blob URL, because a plain video element cannot send `Authorization`.

### Upload

Provide the export and, when known, the camera ID. The API:

1. Checks the extension.
2. Assigns a UUID video ID.
3. Streams the body in 1 MiB chunks, stopping at `MAX_UPLOAD_MB`.
4. Writes `uploads/<video_id>.<ext>`.
5. Inserts a `videos` row with status `processing`.
6. Audits the upload.
7. Enqueues `process_video_task`.

The caller gets the ID without waiting for CLIP, YOLO, or Whisper.

### Wait for indexing

`GET /videos` lists recent uploads and status. Search a video after it is `indexed`. While it is `processing`, embeddings and transcripts for that file are incomplete. `failed` needs worker logs before a retry.

### Ask

Type the scene in ordinary language, then add filters either inline or as separate fields.

```text
person in red shirt camera:gate-north object:person after:1:30
```

| Piece | Resolved value |
|---|---|
| Text sent to CLIP and to transcript search | `person in red shirt` |
| Camera | `gate-north` |
| Required object | `person` |
| Start | 90 seconds |

`before:` sets the end bound the same way. Explicit query parameters win over inline tokens when both are present.

### Review

A successful search returns the normalized text, the resolved filters, and ranked hits. Each hit carries video ID, camera, timestamp, score, and a clip URL from five seconds before the hit to five seconds after it.

Review more than the first card. Check the object label and any transcript span that supported the rank. Similarity means the indexed signals agreed with the query. It is not a conclusion about identity or intent.

### Summarize when you need the shape of the file

Request a timeline summary to see activity windows before scrubbing. Local mode lists the span, object tallies, and a chronological timeline from 30-second chunks. Use it as a map of indexed activity, then open the clips that matter.

### Keep an investigation record

Preserve source video IDs and timestamps. Write the analyst interpretation outside the model output. The audit log already records that the search happened; it does not record what the analyst concluded.

## Viewer path

A viewer searches, plays, and compares authorized clips, and can save searches, bookmarks, and private notes. A viewer cannot upload, export, generate reports, create observations, or change evidence.

## Analyst path

An analyst has every viewer capability and can also upload video, open the library, record timestamped observations, attach authorized clips to a case timeline, export a watermarked clip from a detection result, and generate a case report. Export asks for a case or incident reference and a reason, shows the watermark, and records the hash and audit trail. The interface hides export, report, and upload from viewers. The API still returns 403 if a viewer calls them. Analysts cannot delete evidence, observations, reports, or audit data, cannot request a re-index, and cannot download raw original footage unless an administrator grants `evidence.export_original`.

Comparison and match signals are review aids. They do not identify a person.

`GET /events/track` is a prototype that groups nearby visual and lexical hits and reports camera transitions. Treat it as an aid for moving between cameras, and confirm each transition against the underlying clips.

## Administrator path

1. Confirm `/status` shows PostgreSQL, Qdrant, and Redis connected.
2. Replace default JWT and admin secrets before the host stores real evidence.
3. Create named users and assign `investigator` or `viewer`. Avoid shared admin use for daily search.
4. Review audit rows for login, upload, search, user creation, and summarize.
5. Watch disk for `uploads/` and `uploads/cache/`. The clip cache drops the oldest files after 100 MP4s.

Camera-level authorization — limiting a user to specific cameras — is specified and not fully enforced in the current relational model. Until that ships, network and account controls are the boundary.

## Agent path

```bash
python -m mcp_server.server
```

The server name is `video-search`. Transport is stdio.

| Tool | Use |
|---|---|
| `search_videos` | Same hybrid search as `GET /search` |
| `list_cameras` | Distinct camera IDs already stored on videos |
| `summarize_video` | Timeline summary for one video ID |

The agent should show the operator the clip and the signals, and leave the finding to the operator. Tool arguments and return shape are in [MCP](mcp.md).

## Indexing workflow inside the worker

Once `process_video_task` runs:

```mermaid
flowchart TD
  task[process_video_task] --> models[Load CLIP and YOLOv8 if needed]
  models --> audio[Extract audio and enqueue Whisper]
  models --> frames[Sample frames at about 1 FPS]
  frames --> yolo[Detect objects and insert detections]
  frames --> clip[Embed frames and upsert Qdrant points]
  audio --> whisper[Write transcript segments]
  yolo --> status[Set video status indexed or failed]
  clip --> status
  whisper --> status
```

Frame preprocessing uses CUDA when it is available, including optional CV-CUDA transforms and separate 224×224 CLIP and 640×640 YOLO inputs. On CPU the path is OpenCV decode, RGB, PIL, and torchvision transforms. Both paths write the same database and vector records.

Transient worker failures retry with exponential backoff. Making those retries fully idempotent — stable Qdrant point IDs and guarded child-task dispatch — is a v0.5 item. Re-running a failed video on 0.4 can duplicate index rows if a previous attempt partially wrote them.

## Clip workflow

```text
Authenticated GET /videos/{id}/clip
        │
        ▼
UUID-shaped ID, then database lookup, then raw file on disk
        │
        ▼
start >= 0 and duration <= 60 seconds
        │
        ▼
cache hit ─────────────► return MP4
        │
        miss
        ▼
FFmpeg H.264 + AAC, preset superfast, write *.part
        │
        ▼
atomic rename into uploads/cache/
```

Invalid IDs stop before filesystem access. A missing upload or a missing database row does not produce a clip.

## Review checklist

1. State the hypothesis in the query text.
2. Constrain camera and time when they are known.
3. Add `object:<label>` when a detector class should corroborate the visual hit.
4. Open several clips, not only rank 1.
5. Read the transcript segment and detection label for that timestamp.
6. Keep `video_id` and timestamp with any note you write.
7. Use the summary as a timeline, and use the clip as the evidence.
