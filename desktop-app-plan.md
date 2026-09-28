# Rust Intelligence Overlay for CCTV

## Overview
A high-performance AI intelligence layer (written in Rust) designed to integrate with existing NVRs (e.g., Frigate, ZoneMinder) and process live CCTV footage for actionable insights. It avoids reinventing video chunking/storage by deferring to mature VMS platforms.

## Core Requirements
- Headless or thin-client intelligence overlay
- Integration with existing NVRs (Frigate API, RTSP streams)
- ML analytics (anomaly detection, natural language suspect search, tracking)
- High-throughput asynchronous pipeline (Rust) with strict CPU/IO isolation

## Technology Stack & Architecture
- **Language**: Rust
- **Concurrency Model**: `tokio` for network/API I/O. Dedicated OS thread pools (`rayon` or standard threads) for blocking compute (video decoding, ML inference). Connected via bounded MPMC channels (e.g., `flume` or `crossbeam`).
- **Video Source**: RTSP / NVR APIs with exponential backoff and connection supervision.
- **AI Processing**: Multi-tier pipeline. Lightweight edge detection (e.g. YOLO/ByteTrack via ONNX) runs locally in real-time. Heavy semantic inference is dispatched asynchronously only on keyframes.
- **API / Data**: `axum` for API. Helix DB for unified graph relationships (metadata) and vector embeddings.\n- **Testing**: Unit tests + integration tests against a mock RTSP feed and Helix DB.\n- **Distribution**: Container Image (Docker/OCI) deployed via Compose/K8s.

## Key Features & Hardening Guarantees
1. **Intelligent Ingestion & Backpressure**: Connect to NVR feeds securely. Explicit bounded queues handle backpressure. If inference lags, frames are systematically dropped according to a defined loss policy (at-most-once vs at-least-once).
2. **AI Analytics & Circuit Breaking**: Perform object detection and semantic search. Remote inference requests have strict timeouts, retry budgets, and circuit breakers to prevent retry storms.
3. **Evidence Integrity & Timestamps**: Record events using chained hashes or a Merkle tree to prove append-only provenance. Standardize timestamps using source PTS/DTS and stream epochs rather than just wall-clock time.
4. **Degraded Mode**: If the AI pipeline fails, the system gracefully degrades to a pass-through logger or pixel-motion heuristics, ensuring zero evidentiary loss.
5. **Consistency**: Using Helix DB provides a unified persistence layer for both graph metadata and vector embeddings, eliminating the risk of dual-write failures between separate systems.

## Open Questions
- Which NVR should we target first for seamless integration (e.g., Frigate)?
- What specific ML models will be used for the natural language search?

## GSTACK REVIEW REPORT
- CEO Strategy Review: Passed (Pivoted to Intelligence Overlay)
- Engineering Review: Passed (Hardened concurrency, backpressure, and data models)
- UI/UX Review: Skipped (Headless/Thin API)
- Developer Experience: Skipped
