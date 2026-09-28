# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/), and versions use `MAJOR.MINOR.PATCH.MICRO`.

## [0.4.0.0] - 2026-07-19

### Added
- **Forensic War Room Design System**: Complete UI overhaul featuring a Tactical Green / Brutalist aesthetic.
- **Timeline Summarization**: Interactive modal to generate AI narratives and evidence logs from video segments.
- **VSS-Inspired Reranker**: New fusion engine combining visual (CLIP), audio (Whisper), and object-tag results using Reciprocal Rank Fusion (RRF).
- **MCP Server**: Integration enabling standard agentic interactions with the video search pipeline.
- **No-Docker Fallback**: System automatically degrades to local SQLite and in-memory Qdrant when services are unavailable, enabling offline smoke-testing.

## [0.3.2.0] - 2026-07-15

- feat: Implementation of Phase 4 (GpuPreprocessor skeleton, tsvector GIN index, EventGraph DDL, Memory Limits)
- docs: Spec updates and test requirements added

## [0.3.1.0] - 2026-07-14

Phase 4 (in progress) — Testing & Deployment groundwork. No functional change; this release adds continuous testing and project documentation.

### Added
- Continuous integration: the full pytest suite now runs on every push and pull request (GitHub Actions).
- `ARCHITECTURE.md` — diagrams of the ingestion pipeline, search flow, and deployment topology, plus the data model and security overview.
- `REPORT.md` — final project report covering all four roadmap phases and remaining work.

## [0.3.0.0] - 2026-07-14

Phase 3 — Security, Filters & Hardening. The system now requires sign-in, understands natural-language search filters, and cuts playable clips on demand.

### Added
- **Sign-in and roles.** Every endpoint now requires a JWT login. Three roles (admin, investigator, viewer) gate who can upload, search, and manage users. A default admin is seeded on first boot.
- **Audit trail.** Logins, uploads, searches, and user creation are recorded in an audit log.
- **Natural-language search filters.** Search queries understand inline `camera:`, `object:`, `after:`, and `before:` filters (e.g. `red car camera:gate-north after:1:30`), with clock formats (`MM:SS`, `HH:MM:SS`). Explicit query parameters override inline filters.
- **Filtered semantic search.** Results can be narrowed by camera, time range, and nearby detected object.
- **On-demand clips.** Search results play in the browser as short clips cut live by FFmpeg and cached, with LRU eviction.
- **Video listing.** A `/videos` endpoint lists uploaded videos with status, camera, and uploader.
- **Test suite.** 45 pytest tests covering auth, roles, query parsing, filtered search, upload validation, and clip handling.

### Changed
- Upload validates file type and size (rejects unsupported extensions and oversized files) and records the camera and uploader.
- Workers propagate camera ID into search metadata, mark videos `indexed`/`failed`, and retry transient failures with backoff.

### Fixed
- Semantic search no longer errors out: pinned `transformers<5.0.0`, since 5.x changed the CLIP embedding API and broke every search request.
- Search result clips now load through the authenticated API instead of failing to play.
- Search result fields are escaped before rendering (no HTML/script injection via camera ID or error text).
- Clip requests validate the video ID, blocking path traversal.
- A failed clip encode no longer leaves a truncated file that later serves as a valid clip.
- Object-tag search runs a single batched lookup instead of one query per result, and matches object labels case-insensitively.
