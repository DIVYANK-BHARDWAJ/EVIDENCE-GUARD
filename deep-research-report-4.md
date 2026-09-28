# Product Requirements Document (PRD)

## Executive Summary  
This project aims to build a **natural-language video retrieval system** for recorded CCTV and bodycam footage, targeting use cases in security monitoring and forensic investigation. Users such as security operators, incident investigators, and system administrators will be able to search video archives (“surveillance search engine”) by typing queries like “person in red shirt entering north gate” and instantly retrieve matching clips with timestamps. The system ingests long-form videos (from IP cameras, NVR exports, or body-worn cameras), automatically indexes them via frame sampling, audio transcription, object/action analysis and semantic embeddings, and stores these in a **vector database** with rich metadata. Retrieval combines dense (embedding) search with filters (time range, camera ID, objects, etc.) to narrow results. This accelerates investigations: as one security manager notes, “a facility with dozens of cameras and a multi-hour incident window can represent hundreds of camera-hours of footage, making manual search impractical”. Our system shifts from “passive archive” to an “active search” tool, letting operators **describe** what they seek rather than scrubbing video by hand. 

**Core differentiators:** It will support multi-camera archives and bodycam uploads, combine visual and audio processing, include role-based access controls, and adhere to strict privacy (GDPR/PDPA) and audit requirements. By leveraging open-source components (e.g. CLIP/SigLIP for embeddings, Qdrant or Milvus for vector search) and cloud/on-prem infrastructure patterns, we produce a production-grade solution. References such as NVIDIA’s Video Search & Summarization Blueprint and AWS’s Video Semantic Search provide architectural guidance.  

## Goals and Success Metrics  
- **Speed & Efficiency:** Reduce manual video review time by 80–90%. The system should index a 1-hour video in ~10–30 minutes and return search results within 1–2 seconds.  
- **Accuracy:** “Top-5” retrieval accuracy (correct clip in first 5 results) ≥80% on well-defined queries. (E.g. top-1/3/5 accuracy metrics from video retrieval tasks.) This addresses “hit/miss” rates in forensic search.  
- **Usability:** Natural-language queries with minimal training; include filters (camera, time, object) for precision. Provide clear UI with query feedback.  
- **Compliance:** Meet enterprise security/forensics standards: encrypted storage, audit logs, RBAC, data retention policies, and consent/warning banners per GDPR/PDPA guidelines (e.g., “video footage identifying individuals is personal data” and must be securely handled).  
- **Scalability & Reliability:** Handle multiple concurrent users and ingest streams from many cameras. Aim for 99.9% uptime; auto-recovery from faults. Scalable ingestion (parallel processing, queue) to support adding hours of footage per day.  

Success will be measured by performance tests (indexing throughput, query latency), retrieval benchmarks on test datasets (e.g. correct clip rates), and a pilot deployment trial with feedback from security professionals.

## Target Users & Personas  
- **Security Operators:** Patrol staff or CCTV control-room operators who monitor multiple live feeds and review alerts. They need quick search to investigate alarms (e.g. “person leaving bag near entrance”). They appreciate intuitive query interfaces and fast results across all cameras.  
- **Forensic Investigators:** Police or internal investigators analyzing incidents from recorded bodycam or CCTV. They require deep search (e.g. “show every moment officer drew weapon”), clip export, and strict chain-of-custody/audit.  
- **System Administrators/Managers:** IT/security admins who configure cameras, user roles, and data retention. They care about integration (with NVRs/SIEMs), security controls, compliance (encryption, logs, deletion schedules).  

According to industry sources, modern systems are moving to “attribute-driven” search where users simply describe objects or events. Our personas value this shift from time-based scrubbing to semantic search.

## User Stories  
- *As a security operator, I want to type natural language queries about objects or actions (e.g. “red car enters lot after midnight”) and see matching video clips with timestamps across all cameras, so I can quickly investigate incidents.*  
- *As an investigator, I want to upload a bodycam video and search within it (e.g. “weapons drawn”, “silver SUV”), with clips playable and exportable, to gather evidence.*  
- *As a system admin, I want to configure which cameras to index, set user permissions, and enforce retention policies (e.g. auto-delete footage after 30 days) in compliance with privacy laws.*  
- *As any user, I want to filter my search by time range, camera location, object category (person, vehicle), color or attributes, and combine text queries with image/video queries.*  

## Prioritized Feature List  
1. **Video Ingestion & Indexing:** Support upload/stream of video (RTSP/CCTV export, MP4 uploads, bodycam files). Perform shot detection or fixed-interval chunking, sample frames (e.g. 1 FPS), extract audio, and push work tasks to a queue.  
2. **AI Processing Pipeline:** For each chunk/frame: run object detection (persons, vehicles, bags, etc.), generate frame captions (e.g. using BLIP2 or other VLMs), transcribe audio. Compute embeddings (e.g. CLIP/SigLIP/VLM) for image/text and store vectors.  
3. **Databases:** Store embeddings and associated metadata (camera ID, timestamp, objects, text captions) in a vector database (Qdrant/Milvus/Weaviate). Store structured metadata (video info, user data, policies) in a relational DB (PostgreSQL).  
4. **Search Interface:** Backend APIs for text queries: embed query, vector-search in DB, apply filters (time/camera/object). Return top-N results (clip start/end, thumbnail, score). Provide REST API endpoints and web UI (or Streamlit) for demo. Include optional image/clip query.  
5. **Playback & Export:** Play retrieved clips (serve from video storage, via HTTP range requests). Allow exporting segments as evidence files (with watermark if needed).  
6. **Auth & Security:** User login (Cognito/Keycloak or similar), RBAC (e.g. admin vs viewer), and per-user camera access limits. Audit logging of search queries, video access, and downloads. Encrypt data at rest/in transit.  
7. **Privacy Controls:** Provide face-blurring option on playback or indexing (since faces are special data). Allow marking cameras or time intervals as private. Automatic deletion of footage past retention period.  

### MVP Scope (v1)  
For an MVP/hackathon demo:  
- Single video or small set of uploaded videos.  
- Fixed pipeline: simple frame sampling + CLIP embeddings + FAISS/Chroma (if Qdrant/Milvus overhead too high).  
- Text search only (no filter UI), return 5-10 clips with timestamps and simple HTML5 playback.  
- Basic auth (token or simple login), logging to console.  
- Focus on showcasing end-to-end demo (upload, index, search, play).  

### Timeline & Milestones  
A high-level 3–4 month plan:  
- **Month 1:** Design and prototype core pipeline. Set up video ingestion (split, frames), integrate CLIP embedding and FAISS index. Build simple search API. Test with sample CCTV footage.  
- **Month 2:** Add audio transcription and basic object detection (YOLO, etc.). Switch to production-grade components: Qdrant or Milvus, add metadata DB. Build minimal UI. Measure performance (throughput, latency).  
- **Month 3:** Implement authentication, logging, user roles. Add filters (time/camera/object) and improve query parsing. Hardening: error handling, retry, containerization (Docker). Draft documentation and PRD/TRD.  
- **Month 4:** Testing (unit/integration), performance tuning (GPU workers, indexing speed). Deploy demo (on-prem or cloud). Prepare final report and architecture diagrams.  

Milestones can be aligned with above, with weekly sprints. Each milestone adds defined features (indexing complete, search working, security added, demo ready, documentation complete).

# Technical Requirements Document (TRD)

## Tech Stack and Architecture  
- **Backend:** Python services (FastAPI) for ingestion, indexing, and search APIs. GPU servers (with PyTorch/TensorRT models) for inference. Possibly microservices (Docker) orchestrated with Docker Compose or Kubernetes. NVIDIA Blueprints and AWS samples use a similar microservice approach.  
- **AI/Models:**  
  - **Visual embeddings:** CLIP (openAI ViT-B/32) or SigLIP (Google’s variant) for image-text embeddings.  
  - **Vision-Language Models:** A model like BLIP-2 or LLaVA for frame captioning or answering, if budget allows. For MVP, consider simpler: BLIP or OpenAI’s CLIP as multi-modal.  
  - **Object Detection:** YOLOv5 or DETR to tag objects (persons, vehicles, helmets, etc). Pretrained on COCO (to cover common objects).  
  - **Audio transcription:** Whisper or AWS Transcribe (open-source Whisper for offline). Produces time-coded text.  
  - **Language understanding:** May use simple keyword matching or CLIP-text. For advanced, a small LLM could refine queries (NVIDIA uses NeMo Guardrails). For MVP, not needed.  
- **Databases:**  
  - **Vector DB:** Qdrant, Milvus, or Weaviate for storing dense embeddings plus payload metadata. Comparison: Qdrant (Rust, SOC2/HIPAA) is simple and filter-friendly; Milvus (C++/Go) excels at billions of vectors; Weaviate (Go) offers hybrid (BM25+ANN) and knowledge graph integration. (See Table below.)  
  - **Metadata DB:** PostgreSQL to store video records, shot metadata (start/end times), and user/jobs info. DynamoDB or OpenSearch (with vector plugin) were used by AWS sample, but we prefer relational DB for flexibility.  
- **Search Indexing Pipeline:** Asynchronous queue-based architecture. After video upload: send to task queue (RabbitMQ/Celery or AWS SQS/Celery). Workers: Shot detection (Rekognition/FFmpeg), Frame extraction, Object detection/captioning, Embedding generation. Push embeddings (with timestamp/camera info) to vector DB and captions/labels to metadata store. Also start Whisper transcription job in parallel. Step functions or state machines (AWS Step Functions) can coordinate these steps.  
- **API Endpoints (sample):**  
  - `POST /videos` – Upload or register new video (body with file URL and metadata). Triggers indexing job.  
  - `GET /videos` – List ingested videos (with status).  
  - `GET /videos/{id}` – Get video details and timelines.  
  - `POST /search` – Perform semantic search. *Request JSON:* `{"query": "person with red shirt", "filters": {"camera": "cam01", "time_range": ["2026-07-10T10:00","2026-07-10T12:00"]} }`. *Response JSON:* a list of `{video_id, start_time, end_time, thumbnail_url, score}`.  
  - `GET /videos/{id}/clip?start=...&end=...` – Stream or download a video segment.  
  - `POST /users/login` – (or OAuth/Cognito) for authentication.  
  - (Others: /users, /roles, /jobs, etc.)  

  **Example Search Request/Response:**  

  ```json
  // Request
  POST /search
  {
    "query": "white car stopped near gate",
    "filters": {"camera_id": "gatecam", "from": "2026-07-10T18:00:00", "to": "2026-07-10T20:00:00"}
  }
  ```

  ```json
  // Response
  {
    "results": [
      {"video_id": "vid123", "start": "00:14:35", "end": "00:14:50", "thumbnail": "https://...", "score": 0.92},
      {"video_id": "vid456", "start": "00:02:10", "end": "00:02:25", "thumbnail": "https://...", "score": 0.87},
      // ...
    ]
  }
  ```  

## Data Schemas  
- **Vector Payload:** Each indexed “chunk” has an entry of (vector embedding, payload): payload includes `video_id`, `camera_id`, `timestamp_start`, `timestamp_end`, and structured tags (e.g. `objects: ["car","gate"]`, `color: "white"`, any caption text). Qdrant/Milvus allow storing payload JSON per vector.  
- **Relational Tables (Postgres):**  
  - `videos(id, name, source_type, location, upload_time, retention_policy, status, ... )`  
  - `shots(id, video_id, shot_index, start_time, end_time)`  
  - `users(id, role, credentials, ...)`, `jobs(job_id, type, status, video_id, start_ts, end_ts)` for tracking ingestion tasks.  

## Indexing Pipeline (Batch/Stream)  
1. **Ingest Service:** Receives video (file URL or stream). Extract metadata, split into shots (via FFmpeg or AWS Rekognition). For each shot, extract N frames (fixed or adaptive rate) and audio segment.  
2. **Feature Extraction (parallel workers):**  
   - **Vision:** For each frame, run object detection and scene analysis. Run CLIP/SigLIP to get image-text embedding. Also pass frames to a VLM to generate dense caption (if used).  
   - **Audio:** Run Whisper (or AWS Transcribe) on audio chunk to get text transcript.  
3. **Vector & Metadata Storage:** For each processed chunk/shot:  
   - Insert embedding into vector DB with payload (camera, time, object tags, maybe caption text). This supports semantic search (e.g. similar color, concept).  
   - Save captions, transcripts, detected object list in metadata DB (for keyword search or audit).  
4. **Update Index:** Signal completion of video indexing (update `videos.status`). Compute statistics (processing time, etc.) for monitoring.  

Each component logs progress (for observability) and errors trigger retries or alerts. The Nvidia blueprint uses Kafka/Redis to stream metadata, which we simulate with queues. 

## Model Choices & Versions  
- **Embedding Models:** CLIP ViT-B/32 (OpenAI, 2021) for general-purpose embeddings; Google SigLIP-base-patch16 (2023) for improved training efficiency. Both have PyTorch implementations via HuggingFace.  
- **Vision-Language Models:** Salesforce BLIP-2 (2023) for captioning/Q&A, given its SOTA results on captioning and retrieval. Alternatively, simpler BLIP/BLIP2-off-the-shelf checkpoints from HuggingFace. (If using cloud services, Amazon Titan or Hugging Face CLIP-based models via SageMaker could replace these.)  
- **Object Detection:** YOLOv5s (ultralytics) or YOLOv7/Detic, trained on COCO. Use a frozen model like `yolov5s.pt` for speed.  
- **Audio Model:** OpenAI Whisper-large-v2 (fast GPU inference, good accuracy for noisy audio).  
- **Vector DB:** Qdrant 1.2.x (stable Rust release) or Milvus 2.6 (latest at 2026) – both have Kubernetes/Helm support. Weaviate 1.20 (for hybrid search) if needed.  
- **Databases:** PostgreSQL 15 for metadata; Redis (if needed) for caching.  
- **Infrastructure:** Docker containers; optional Kubernetes (EKS/GKE/AKS). AWS-centric setup may use Lambda/Step Functions, SQS/S3. On-prem uses similar services (RabbitMQ, minIO).  

## Non-Functional Requirements  
- **Performance Targets:**  
  - *Indexing throughput:* Process at least 1 hour of 1080p video in under 1 hour (with GPU nodes).  
  - *Query latency:* Average <1s per query (top-K vector search on thousands of vectors in ms-scale).  
  - *Scalability:* Auto-scale workers horizontally. Vector DB should shard/replicate. Aim to support 100 concurrent users and hundreds of cameras.  
- **Throughput:** Handle continuous ingestion of streams: e.g. indexing 24×7 from N cameras should not backlog.  
- **Availability:** 99.9% uptime SLA. Redundancy (multi-AZ deployment or cluster).  
- **Storage:** Video storage (on-prem NVR or S3) plus thumbnail/cache store. Vector DB storage depends on model dims and index (e.g. 512-dim vectors, with 10M vectors ~40 GB + payload).  
- **GPU Requirements:** At least one inference GPU per X cameras. Nvidia recommends 2×A100 for heavy pipelines. For MVP, a single RTX 3090 or RTX 6000 could handle a few streams.  
- **SLOs:** E.g. 95% of search requests <2s, 90% of ingest jobs complete within 1.5× expected time.  

## Security and Compliance  
- **Encryption:** All video and data at rest must be encrypted (AES-256). In transit use TLS for APIs and streaming.  
- **Access Control:** Use standard auth (OAuth 2.0, JWT tokens). Enforce least privilege: e.g. operators can search but cannot delete footage. Admins manage retention/policies.  
- **Audit Logging:** Record every search query, login, video access, download/export with user ID and timestamp. Immutable logs for chain-of-custody.  
- **Privacy:** Per GDPR/PDPA, any stored face or biometrics is special category. We will **mask faces** in stored clips if required (e.g. auto-blur in video pipeline). Store only embeddings/captions, not raw face identities.  
- **Data Retention:** Automate deletion of video and indexes after retention period. Provide admin console to configure retention by camera.  
- **Deployment Zone:** Option for on-prem-only (for highest security) or cloud (with VPC, private subnets).  
- **Third-Party Compliance:** If using cloud, ensure HIPAA/SOC2 compliance (Qdrant Cloud is SOC2/HIPAA-certified).  

## Evaluation and Testing  
- **Metrics:** Measure *Top-K accuracy* on a test corpus of labeled videos. Evaluate recall@1,3,5 for representative queries (people, vehicles, actions). Track false positive rate (irrelevant results) and false negatives (missed events).  
- **Performance Tests:** Load-test indexing (using varied resolutions, durations). Measure latency vs. data size. Stress-test queries with many filters.  
- **Unit/Integration Tests:**  
  - *Indexing pipeline tests:* Given a small video, verify correct number of shots, frames, and non-empty embeddings inserted.  
  - *Search tests:* Preload sample indexed data, run fixed queries, check that expected video IDs appear in results with high similarity.  
  - *API tests:* Endpoints handle auth, input validation, error cases.  
  - *User interface tests:* (if applicable) ensure playback and filter controls work.  
- **User Acceptance:** Pilot with 2-3 security staff, gather feedback on query language support and UI usability.  

# System Design Document

## Executive Summary  
The system is architected as a scalable, distributed **video indexing and search platform** (see **Architecture Diagram** below). Ingested video streams (CCTV, RTSP, bodycam) flow through a processing pipeline (shot detection, frame sampling, AI analysis) into a vector database and metadata store. A RESTful backend exposes search and playback APIs, secured by authentication/authorization. Key components (graphically shown) include: 

- **Ingestion Service:** Accepts video inputs, splits them, and enqueues processing tasks.  
- **Processing Workers:** GPU-enabled services that extract frames, run object detectors, VLMs, and embedding models, then write to Vector DB (Qdrant/Milvus) and SQL DB.  
- **Search Service:** Handles user queries by embedding text (using same model) and performing vector similarity search + filters. Returns ranked video segments with timestamps.  
- **Databases:** A Vector DB (for fast nearest-neighbor search) and a Postgres DB (for structured metadata, jobs, and user info).  
- **Frontend/UI:** Web or standalone client for users to input queries and play results.  
- **Security Layer:** Auth service (e.g. OAuth2), encryption, and audit logging across services.  

Failure modes (e.g. long processing queue, model crash) are mitigated by horizontal workers, retry queues, and monitoring with alerts. CI/CD pipelines (not shown) build Docker images and deploy to clusters (on-prem K8s or cloud EKS/AKS) using Helm charts or Terraform. The system is designed to scale-out: additional GPU nodes and DB shards can be added as demand grows. 

```mermaid
graph LR
  subgraph Ingestion
    CameraStream(CCTV/Bodycam Feeds) -->|RTSP/Upload| IngestSvc[Ingest Service]
    IngestSvc --> Queue((Task Queue))
    IngestSvc --> MetadataDB[(Postgres DB)]
  end

  subgraph Processing
    Queue --> ShotDet[Shot Detection Service]
    ShotDet --> FrameSplitter[Frame Extractor]
    FrameSplitter --> ObjectDet[Object Detector]
    FrameSplitter --> VLM[Vision-Language Model]
    FrameSplitter --> CLIP[CLIP/SigLIP Embedding]
    ObjectDet --> MetadataDB
    VLM --> MetadataDB
    CLIP --> VectorDB[(Qdrant Vector DB)]
    ShotDet --> MetadataDB
    AudioExtractor[Audio Extraction] --> Whisper[ASR Transcriber]
    Whisper --> MetadataDB
  end

  subgraph API
    Operator[User/Operator] -->|text query| QueryAPI[Search API Service]
    QueryAPI --> CLIP
    QueryAPI --> VectorDB
    QueryAPI --> MetadataDB
    CLIP --> VectorDB
    VectorDB --> QueryAPI
    QueryAPI --> ResultsAPI[Results Formatter]
    ResultsAPI --> Operator
    Operator -->|clip playback| PlaybackSvc[Video Server]
    PlaybackSvc --> Operator
  end

  subgraph Services
    AuthSrv[Auth Service] -->|tokens| API
    AuditLog[AUDIT_LOG] -.-> AuthSrv
    MetricsDB[(Prometheus/Grafana)] --> IngestSvc
    MetricsDB --> Processing
    MetricsDB --> API
  end
```

## Component Interactions  
1. **Video Ingestion:** An operator uploads a video (or points to an IP camera). The *Ingest Service* creates a `videos` record and splits the input into shots (using FFmpeg or Rekognition). Each shot’s metadata (start/end) is saved in Postgres. The service enqueues shot-processing tasks to a queue (e.g. RabbitMQ). It logs the job in the jobs table.  
2. **Shot Processing:** Workers consume the queue. For each shot: a. **Frame Processing:** Key frames are sampled; each frame goes to the object detector and CLIP embedder. Detected objects (with bounding boxes) and optionally frame captions (via a VLM) are written to Postgres. The CLIP embeddings (with payload including `video_id`, `camera_id`, timestamp, and tag lists) are upserted into the vector DB. This enables similarity matching. b. **Audio:** Simultaneously, the shot’s audio is sent to Whisper, whose transcript is saved (with timestamps) in Postgres. Once all tasks finish, the worker updates the job status.  
3. **Search Query:** A user submits a query string to `POST /search`. The Search API authenticates the user, then converts the text to an embedding (using CLIP’s text encoder). It then queries the vector DB for nearest neighbors, retrieving matching vectors and their payloads. It applies metadata filters (e.g. time window, camera ID) by intersecting with Postgres queries. The top N results (clip ranges) are scored by similarity. The API returns JSON with video IDs and start/end times.  
4. **Playback:** When the user clicks a result, the frontend requests `/videos/{id}/clip?start=X&end=Y`. The Video Server service reads the original video file (from network storage or S3) and streams the requested segment.  
5. **Management:** Admins use separate endpoints to view logs, manage users/roles, and enforce retention policies (e.g., cron job to delete old videos and remove vector entries).  

## Sequence Diagrams  

**Ingestion & Indexing:**  

```mermaid
sequenceDiagram
    actor Admin
    Admin->>IngestAPI: POST /videos (upload file / video URL)
    IngestAPI->>MetadataDB: INSERT video record (status=processing)
    IngestAPI->>IngestAPI: Split video into shots
    loop for each shot
      IngestAPI->>Queue: Enqueue processing task {video_id, shot_id}
    end
    IngestAPI->>Admin: HTTP 202 Accepted (video is being processed)

    alt Processing shot tasks
      Queue->>ShotDetector: Process next task
      ShotDetector->>FrameSplitter: Extract frames & audio
      FrameSplitter->>ObjectDet: Detect objects in frames
      FrameSplitter->>CLIP: Get frame embeddings
      ObjectDet-->>MetadataDB: INSERT detected objects and bounding boxes
      CLIP-->>VectorDB: INSERT vector embeddings (with payload)
      FrameSplitter->>VLM: Get image caption (optional)
      VLM-->>MetadataDB: INSERT dense caption text
      AudioExtractor->>Whisper: Transcribe audio
      Whisper-->>MetadataDB: INSERT transcript
      ShotDetector-->>MetadataDB: INSERT shot info (timestamps, etc.)
      Note over MetadataDB,VectorDB: Data indexed
      ShotDetector-->>ShotDetector: Mark task complete
    end

    ShotDetector->>MetadataDB: UPDATE video status = indexed
    MetadataDB->>Admin: Ingestion complete notification
```

**Search & Retrieval:**  

```mermaid
sequenceDiagram
    participant User
    participant Frontend
    participant SearchAPI
    participant TextEmbed as TextEncoder
    participant VectorDB
    participant MetadataDB
    participant VideoServer

    User->>Frontend: Enter query "red car near gate"
    Frontend->>SearchAPI: POST /search {query, filters}
    SearchAPI->>TextEmbed: encode("red car near gate")
    TextEmbed-->>SearchAPI: queryVector
    SearchAPI->>VectorDB: find nearest(queryVector)
    VectorDB-->>SearchAPI: [match1, match2, ...]
    SearchAPI->>MetadataDB: filterBy(queryFilters)
    MetadataDB-->>SearchAPI: [clipInfos]
    SearchAPI->>Frontend: Return top-5 clips (video_id, start, end, thumbnail)
    Frontend->>User: Display results

    alt User selects a clip
      User->>Frontend: Click result
      Frontend->>VideoServer: GET /videos/{id}/clip?start=...&end=...
      VideoServer-->>Frontend: Stream video segment
      Frontend->>User: Play segment
    end
```

## Data Flow  
- **Video→Ingest→DB:** Raw video (Camera) ➞ IngestSvc ➞ FrameSplitter ➞ (ObjectDet, VLM, CLIP, Whisper) ➞ (MetadataDB, VectorDB).  
- **Query→Vector Search→Results:** User query text/image ➞ SearchAPI ➞ embed ➞ VectorDB search ➞ filter with MetadataDB ➞ return clips ➞ User.  

## Failure Modes and Mitigation  
- **Task Failure:** If a processing task (shot) fails (model crash, bad data), the worker retries 3×. Unprocessed shots remain in queue for manual investigation. Logging captures errors.  
- **High Load:** If indexing backlog grows, autoscale worker pods. For search, use a cached layer or dedicated search nodes. VectorDB should run in cluster mode; if one node fails, cluster redistributes shards.  
- **Stale Data:** On DB/write errors, jobs record failure. A periodic reconciliation job checks for videos marked “processing” too long and retries or alerts.  
- **Data Corruption:** All writes to DBs should be atomic; use transactions. Backups of metadata and vector store snapshots can be scheduled.  
- **Authentication:** Deny any unauthorized requests; watch for brute-force. Use API gateways or WAF rules.  

## Scalability Strategy  
- **Horizontal Scaling:** Stateless services (API, ingestion) run in containers behind load balancer. Vector DB (Qdrant/Milvus) in sharded cluster (pods across machines). Postgres can use read replicas for heavy reads (search filters).  
- **GPU Scaling:** Use a Kubernetes node group for GPU workers; autoscale based on queue length.  
- **Data Partitioning:** Partition indexes by date or camera to keep queries narrow. Use filtering to prune before dense search.  
- **Batch vs. Stream:** Support both: ingest historical video in batches; ingest live stream by continuously chunking (like sliding window as NVIDIA blueprint suggests).  

## CI/CD and Deployment  
- **Pipeline:** Use GitHub Actions or Jenkins to build Docker images for each service. Run unit tests (Python pytest) and linting. Container images are tagged and pushed to a registry.  
- **Deployment:** Use Helm charts or Terraform scripts to deploy on Kubernetes (cloud or on-prem). We might have a “dev” (single node) and “prod” (multi-node) profile. The NVIDIA blueprint uses Docker Compose and Helm, which we can adapt.  
- **Manifest Examples:** A snippet for Kubernetes Deployment of the SearchAPI might include a volume mount for TLS certs, resource requests for GPU (if any), and env vars for DB connections.  

```yaml
# Example Kubernetes Deployment (simplified)
apiVersion: apps/v1
kind: Deployment
metadata:
  name: search-api
spec:
  replicas: 3
  selector:
    matchLabels: {app: search-api}
  template:
    metadata: {labels: {app: search-api}}
    spec:
      containers:
      - name: search-api
        image: ourrepo/semantic-video-search:latest
        ports:
        - containerPort: 8000
        env:
        - name: VECTOR_DB_URL
          valueFrom: {secretKeyRef: {name: vecdb-secret, key: url}}
        - name: SQL_DB_URL
          valueFrom: {secretKeyRef: {name: sql-secret, key: url}}
        resources:
          requests: {cpu: "500m", memory: "512Mi"}
          limits: {cpu: "1", memory: "1Gi"}
      imagePullSecrets:
      - name: regcred
```

## Component Comparison Tables  

| Vector Database | Ecosystem | Language | Features                                       | Trade-offs                                 |
|-----------------|-----------|----------|------------------------------------------------|--------------------------------------------|
| **Qdrant**      | OSS (Rust core) | Rust/C++ | *Filtering-first*: JSON payloads with nested filters (geo, text, numeric). Hybrid dense+keyword search. Easy to deploy (single binary or cloud). SOC2/HIPAA certified cloud. | Very efficient HNSW search for small-to-medium datasets. Slightly smaller community. |
| **Milvus**      | OSS (Zilliz) | C++/Go  | Highly scalable, supports billions of vectors with partitioning and tiered storage. Multiple index types (HNSW, IVF, etc). Cloud-managed option (Zilliz Cloud). | More complex setup, heavier resource usage. Best for very large scale. |
| **Weaviate**    | OSS (SeMI)   | Go       | Hybrid search (BM25 + ANN) for structured+semantic queries. Schema-centric with GraphQL API. Built-in text-vectorization modules (optional). Cloud (managed) available. | Good for knowledge-graph style queries. Heavier (Java dependency), less control over index tuning. |
| **Pinecone**    | Proprietary  | —        | Fully managed with auto-scaling, global replication. Simple API. Supports filtering (sparse metadata). | Costly (SaaS); no on-prem option. Locked in. |
| **FAISS**       | Library (Facebook) | C++/Python | Very fast in-memory ANN search. Highly optimized. | Not a server DB (no native metadata store or persistency). Only for prototyping/embedding. |

| Embedding Model | Modality      | Year | Strengths                                           | Trade-offs                                  |
|-----------------|---------------|------|-----------------------------------------------------|---------------------------------------------|
| **CLIP (ViT)**  | Vision+Text   | 2021 | General-purpose image-text embeddings. Pretrained on 400M image-caption pairs. Excellent zero-shot classification. Good baseline for semantic search. | Batch retrieval needs external index. Lacks captioning ability (no natural language output). |
| **SigLIP**      | Vision+Text   | 2023 | CLIP-like model with improved training (pairwise sigmoid loss). Scales efficiently with batch size. Superior performance to CLIP at similar model size. | Newer, less widely tested in field. Still separate vision/text encoders. |
| **BLIP-2**      | Vision+Text   | 2023 | State-of-the-art on VQA, captioning, retrieval. Builds on frozen CLIP+LLM (LLaMA/T5). Provides multimodal Q&A and summarization. | Large (hundreds of millions of params). Heavy to run (needs GPU/quantization). |
| **Florence2**   | Vision        | 2022 | Microsoft’s embedding model (on YFCC). Strong image feature extractor. | Vision-only (no text encoder). |
| **YOLOv5**      | Vision (det)  | 2021 | Fast real-time object detection (car, person, etc.) on video frames. | Not a semantic embedder; only specific classes. Low-level. |

## Integration & Observability  
- **Integration Points:** Can ingest from RTSP URLs (typical for NVR/CCTV) and from file uploads. Integrate with evidence management systems by exporting clips (e.g. via S3 or direct download). Offer webhooks or APIs to send alerts/results to SIEM or incident management.  
- **Monitoring:** Use Prometheus/Grafana to track queue lengths, processing latencies, search latencies, error rates. Instrument each service.  
- **Logging:** Structured logs (JSON) stored centrally (ElasticSearch or CloudWatch). Example fields: `{user, action, query, result_count}` for searches and `{video_id, job_status, duration}` for indexing.  

## Testing Plan  
- **Unit Tests:** Mock the vector DB and test that embeddings are indexed/retrieved correctly. Test search filters on dummy data. Use PyTest for API endpoints (requests with known output).  
- **Integration Tests:** End-to-end tests on synthetic video (with known objects): ingest a short clip, then run search API and verify the returned segments. For example, feed a video with a person in a red shirt at 00:01:00, then search “red shirt” and assert the correct timestamp is returned.  
- **Performance Tests:** Use tools like Locust or JMeter to simulate concurrent search requests. Use ffmpeg to push sample video streams as benchmark. Test vector DB query with millions of vectors (using Milvus benchmarking tools).  
- **Security Tests:** Verify that unauthorized users cannot call protected APIs. Pen-test encryption (optional). Ensure logs capture all required info.  
- **User Acceptance:** Have a pilot user attempt a scenario (e.g., find a car of a given color) and refine query parsing/tokens based on feedback.

## Rollout and Migration  
- **Proof-of-Concept Stage:** Deploy on a small-scale environment (single server or 2-node cluster). Use synthetic or anonymized real footage. Refine with pilot users.  
- **Staging:** Increase to multi-server, test high-load ingestion. Migrate a small subset of existing CCTV footage into system.  
- **Production:** Full deployment. Migrate all cameras to feed archives into the system. Gradual ramp-up.  
- **Training & Documentation:** Provide user training for query formulation and best practices. Document API for integration with other systems.  

Overall, this design combines industry best practices and reference architectures (NVIDIA’s blueprint, AWS semantic search sample) to ensure a scalable, secure, and effective video search solution for real-world security/forensics use.

