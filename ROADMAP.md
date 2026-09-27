# Project Roadmap

This roadmap outlines the 4-month development plan for the Video Search MVP.

## Month 1: Core Pipeline & Prototype
- Design and prototype the core data pipeline.
- Set up basic video ingestion (split, frames).
- Integrate CLIP embeddings and a FAISS index.
- Build a simple search API.
- Test end-to-end functionality with sample CCTV footage.

## Month 2: AI Enhancements & Production DBs
- Add audio transcription using Whisper.
- Implement basic object detection (YOLO, etc.).
- Switch from FAISS to production-grade Vector DB (Qdrant or Milvus).
- Introduce a relational Metadata Database (PostgreSQL).
- Build a minimal User Interface (UI).
- Benchmark performance (throughput, latency).

## Month 3: Security, Filters & Hardening
- Implement authentication, logging, and user roles (RBAC).
- Add advanced query filters (time range, camera ID, object tags).
- Improve query parsing.
- System hardening: error handling, retries, and Docker containerization.
- Draft technical documentation (PRD/TRD updates).

## Month 4: Testing & Deployment
- Conduct comprehensive unit and integration testing.
- Perform performance tuning (e.g., optimizing GPU workers, indexing speed).
- Deploy the demo environment (on-premise or cloud).
- Prepare final project report and architecture diagrams.
