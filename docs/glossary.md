# Glossary

Terms used in EvidenceGuard docs and in the v0.4 implementation.

| Term | Meaning |
|---|---|
| Analyst | Role between viewer and investigator. Includes every viewer capability plus observations, video upload, library access, watermarked clip export, and case reports. Cannot delete evidence, re-index, or export raw original footage |
| Audit log | PostgreSQL row recording username, action, detail, and time for login, upload, search, user creation, or summarize |
| Bodycam / CCTV export | A video file the investigator uploads. Supported extensions: `.mp4`, `.avi`, `.mov`, `.mkv`, `.webm` |
| CLIP | The vision-language model (`openai/clip-vit-base-patch32` by default) that embeds frames and query text into a shared 512-dimensional space |
| Clip | A short MP4 cut around a hit, produced by FFmpeg on demand and cached under `uploads/cache/` |
| Evidence-first | Product rule: the model returns candidates and signals; a person makes the investigative judgment |
| Fusion key | `(video_id, rounded timestamp)`. Modalities that land on the same second of the same video add their RRF contributions |
| GIN index | PostgreSQL index on `text_search_vector` used by transcript full-text search |
| Hybrid search | Retrieval that runs visual, object, and lexical queries separately, then fuses the ranked lists |
| Investigator | Role allowed to upload and to search |
| JWT | Bearer token required on protected HTTP routes |
| KSP | Karnataka State Police. The longer-term crime-intelligence product family around this video core |
| Lexical retrieval | Full-text search over Whisper transcript text |
| MCP | Model Context Protocol. The stdio server `video-search` that exposes search, cameras, and summarize |
| Object label | A YOLO class name used as a filter or as a fusion signal, for example `person` or `car` |
| Payload | JSON stored beside a Qdrant vector: `video_id`, `camera_id`, `timestamp` |
| RRF | Reciprocal Rank Fusion. `score = Σ weight / (k + rank + 1)` with `k = 60` |
| Rerank | Optional rescoring of an already fused shortlist. Values: off, `local`, `anthropic` |
| War room | The dark, dense web UI in `static/index.html` |
| Whisper | Speech model (`base`) that writes timestamped transcript segments |
| YOLOv8n | The Ultralytics detection model used at index time |

## Weights

| Modality | Default RRF weight |
|---|---|
| Visual (CLIP via Qdrant) | 1.0 |
| Lexical (transcript FTS) | 0.8 |
| Object (YOLO detections) | 0.6 |

## Status values

| Video status | Meaning |
|---|---|
| `processing` | Upload is stored and the worker has not finished |
| `indexed` | Embeddings, detections, and transcripts are queryable |
| `failed` | The worker stopped before a complete index |
