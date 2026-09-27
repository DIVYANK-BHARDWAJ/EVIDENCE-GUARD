# Features

## 1. Video Ingestion & Indexing
- Support for uploading/streaming videos (RTSP, CCTV exports, MP4 uploads, bodycam files).
- Shot detection and fixed-interval chunking.
- Frame sampling (e.g., 1 FPS) and audio extraction.
- Task queue integration for asynchronous processing.

## 2. AI Processing Pipeline
- **Object Detection**: Tag objects (persons, vehicles, bags) using YOLO/DETR.
- **Vision-Language Models (VLM)**: Frame captioning via BLIP-2 or LLaVA.
- **Semantic Embeddings**: Compute embeddings for image/text using CLIP or SigLIP.
- **Audio Transcription**: Produce time-coded text transcripts using Whisper.

## 3. Databases
- **Vector Database**: Store dense embeddings (Qdrant, Milvus, or Weaviate).
- **Metadata Database**: Store structured metadata (camera ID, timestamps, user data) in PostgreSQL.

## 4. Search Interface
- **Backend APIs**: Convert natural language queries to embeddings, perform vector search, and apply filters (time, camera, object).
- **REST Endpoints**: Return top-N results containing clip start/end times, thumbnails, and similarity scores.

## 5. Playback & Export
- Play retrieved clips using HTTP range requests from video storage.
- Export segments as evidence files, supporting optional watermarking.

## 6. Authentication & Security
- User login and Role-Based Access Control (RBAC).
- Per-user camera access limits.
- Comprehensive audit logging of search queries, video access, and downloads.
- Data encryption at rest and in transit.

## 7. Privacy Controls
- Optional face-blurring during indexing or playback (GDPR/PDPA compliance).
- Mechanisms to mark specific cameras or time intervals as private.
- Automatic deletion of footage based on retention schedules.
