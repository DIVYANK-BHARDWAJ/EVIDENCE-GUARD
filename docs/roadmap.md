# Roadmap

Version `0.4.0.0` is the evidence-search foundation. Later releases add operational hardening, then case-management features, then the KSP intelligence layer. Items below the 0.4 list are not in the implementation.

## v0.4 — Evidence search foundation (current)

Implemented and covered by the offline pytest suite:

- Hybrid visual, object, and transcript search
- Weighted RRF and optional local or Anthropic reranking
- Timeline summaries
- Dynamic clips and cache
- MCP tools: `search_videos`, `list_cameras`, `summarize_video`
- JWT, RBAC (`admin`, `investigator`, `viewer`), and audit logs
- Docker Compose and a GPU overlay file

Still open against the 0.4 definition of done:

- Full Docker end-to-end verification
- Production performance numbers (the under-3-second warm search figure is a target)
- Deployment hardening of default secrets (implemented as configuration, not as fail-closed startup)

## v0.5 — Reliability and security

- Fail closed on the default JWT secret and default admin password
- Login rate limiting
- Idempotent worker retries
- Dependency lockfile
- GPU memory controls
- Docker end-to-end validation on the real stack
- Camera-scoped authorization

## v0.6 — Evidence workspace

- Evidence collections
- Saved searches
- Annotations
- Evidence exports
- Provenance and chain-of-custody metadata

## v1.0 — KSP intelligence platform

- Ingest incidents, persons, victims, locations, and stations
- District and station drill-down, hotspot and temporal analytics
- Incident–person–location graphs and repeat-entity discovery
- Explainable modus-operandi similarity
- Anomaly alerts that show source records and signals
- Links from a record to searchable video evidence
- Analyst-reviewed intelligence reports
- Retention, privacy markers, and deletion

v1.0 reads and links to the v0.4 video core. It does not replace CLIP, YOLO, Whisper, or RRF.

## Success measures

These are the metrics the product should be judged on once benchmarks exist. They are not published results for 0.4.

| Area | Measure |
|---|---|
| Retrieval | Recall@K, Precision@K, median and p95 search latency on a labeled query set |
| Indexing | Frames per second, videos per hour, retry rate, GPU memory |
| Clips | Generation success rate, median latency, cache hit rate |
| Model quality | Detection precision and recall, transcript word error rate, reranker agreement with human judgments, summary factuality |
| Safety | Authenticated protected actions, complete audit events, no path-traversal passes, no default-credential deployments |

## Risks to keep in view

| Risk | What to do about it |
|---|---|
| A clip can look relevant and still be the wrong moment | Show camera, time, and which modality contributed; require analyst review |
| The query may need a signal the index does not have | Keep visual, object, and speech results visible rather than hiding the fusion |
| Models and video can exhaust CPU, GPU, or disk | Async workers, GPU concurrency of 1, clip cache cap, capacity planning from benchmarks |
| Footage is sensitive | Local deployment, RBAC, audit, secrets, and the hardening list in [Security](security.md) |
| Later analytics could be read as a judgment of a person | Evidence-first output, explainability, and the prohibition on guilt scoring |

## Hackathon sequence

The implementation plan from the team materials, starting from the existing 0.4 tree:

1. Boot the stack, upload, index, search, and play a clip end to end.
2. Apply the v0.5 secret, rate-limit, and retry work that fits the event.
3. Measure latency and Recall@K on curated queries, and try the NVIDIA overlay.
4. Demo upload, natural-language search, clip playback, a timeline summary, and one MCP call.
