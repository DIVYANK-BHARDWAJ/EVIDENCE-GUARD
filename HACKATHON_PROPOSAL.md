# KSP CrimeIntel: On-Premise AI Crime Intelligence & Multi-Modal Evidence Fusion Platform

> **Karnataka State Police Hackathon Submission**  
> **Project Name:** KSP CrimeIntel  
> **Tagline:** Unifying Fragmented Crime Records, Multi-Modal Video Evidence, and Graph Link Analytics into an On-Premise Command Center for Karnataka Police.

---

## 1. Executive Summary & Problem Statement

### The Problem
Investigative officers and analysts across the **Karnataka State Police (KSP)** and **State Crime Records Bureau (SCRB)** face three major operational bottlenecks:

1. **Siloed & Fragmented Crime Data**: FIRs, suspect histories, modus operandi notes (CCTNS data), and CCTV/bodycam footage reside in isolated systems across different police stations and districts.
2. **Time-Intensive Video Analysis**: Reviewing hundreds of hours of raw CCTV footage across multiple cameras to locate a suspect or vehicle takes days of manual effort.
3. **Undetected Cross-Jurisdiction Crime**: Repeat offender gangs operating across neighboring police stations (e.g., Koramangala PS, Indiranagar PS, and HSR Layout PS in Bengaluru) frequently go unnoticed because pattern-matching across station boundaries is manual and slow.

### The Solution: KSP CrimeIntel
**KSP CrimeIntel** is an on-premise, secure, AI-powered Crime Intelligence Command Center designed specifically for law enforcement. It fuses structured crime records (FIRs), multi-modal CCTV video search (visual + audio + object tags), spatial-temporal GIS mapping, and graph link analysis into a unified platform.

---

## 2. Complete Capabilities & Feature Breakdown

Below is the full suite of operational capabilities of **KSP CrimeIntel**:

```
+---------------------------------------------------------------------------------------------------+
|                                  KSP CRIMEINTEL PLATFORM                                          |
+------------------------------------+--------------------------------+-----------------------------+
| 📍 SPATIAL & ANOMALY ANALYTICS     | 🔍 MULTI-MODAL EVIDENCE SEARCH | 🕸️ LINK GRAPH & MO MATCHING  |
| - District & Station GIS Maps      | - CLIP Natural Language Search | - Suspect-FIR-Vehicle Graph |
| - Real-time Crime Heatmaps         | - Whisper Audio Transcription  | - AI Modus Operandi Vector  |
| - Automated 7-Day Spike Alerts     | - YOLO Object Tagging & Filter |   Similarity Search         |
| - Baseline Comparison Dashboard    | - Multi-Camera Trajectory      | - Repeat Offender Profiling |
+------------------------------------+--------------------------------+-----------------------------+
|                                    🛡️ GOVERNANCE & OUTPUTS                                         |
| - 1-Click Court-Ready Case Dossier PDF Export | - Immutable Audit Log & Role-Based Access (RBAC)  |
+---------------------------------------------------------------------------------------------------+
```

### A. Multi-Modal CCTV & Video Intelligence Search
* **Natural Language Semantic Search**: Search surveillance video in plain English or Kannada description (e.g., *"person with red helmet near supermarket after 2:00 PM"*).
* **Multi-Modal Vector Fusion (CLIP + Whisper + YOLO)**: Simultaneously queries:
  * **Visual Content**: 512-dimensional CLIP vector embeddings of sampled video frames.
  * **Audio Transcripts**: Full-Text Search (FTS) on Whisper speech-to-text transcriptions (e.g., matching sound/shouting clips).
  * **Object Tags**: Real-time object detection tags via YOLOv8 (`person`, `car`, `motorcycle`, `backpack`).
* **Instant Dynamic Video Segment Cutting**: Automatically cuts and plays the exact 5 to 10 second clip containing the query match directly in the browser via FFmpeg, with LRU clip caching.
* **Multi-Camera Suspect Trajectory Tracking**: Tracks suspect movement chronologically across multiple camera angles (e.g., Camera 01 → Camera 04 → Camera 09) with time-delta calculations.

### B. Spatial-Temporal GIS & Crime Hotspot Intelligence
* **Karnataka Interactive GIS Map**: Interactive map displaying state-to-district-to-police-station drill-downs (Bengaluru, Mysuru, Hubballi-Dharwad, Mangaluru).
* **Crime Density Heatmaps**: Heatmap visualization of incident clusters categorized by IPC/BNS sections (Theft, Burglary, Robbery, Assault).
* **Automated Anomaly & Category Spike Alerts**: Detects statistically significant surges (e.g., *"⚠️ Alert: 180% surge in Night Burglaries in Koramangala PS over 7-day baseline"*).
* **Time-Window Filtering**: Filter incidents and video feeds by specific date ranges, hours of the day (e.g., night shift 10 PM - 4 AM), or station jurisdictions.

### C. Link Analysis & AI Modus Operandi (MO) Matcher
* **Visual Relationship Knowledge Graph**: Interactive network graph linking:
  * `Incident (FIR)` ↔ `Person (Suspect/Victim)` ↔ `Vehicle (Registration)` ↔ `Police Station` ↔ `CCTV Clip`.
* **Cross-Station Gang Detection**: Highlights hidden connections between repeat offenders operating under different police station jurisdictions.
* **AI Modus Operandi (MO) Similarity Scoring**: Vector similarity engine comparing active crime descriptions against historical offender MO database to answer *"Who operates like this?"*.
* **Repeat Offender Deep-Dive**: Comprehensive suspect profiles detailing past arrests, associated gang members, frequent locations, and linked CCTV appearances.

### D. Evidence Fusion & Case Dossier Generator
* **1-Click Court-Ready Intelligence Dossier**: Automatically generates an exportable, printable PDF Case Briefing for Investigating Officers (IO) containing:
  * Official FIR details & statutory IPC/BNS sections.
  * Identified suspect profiles and graph link diagrams.
  * Verified CCTV video clip thumbnails with exact timestamp provenance.
  * Chain of custody & analyst verification sign-off.
* **Explainable AI Guardrails**: Displays model confidence scores, search reasoning, and underlying source records for total transparency.
* **Immutable Audit Trail & Role-Based Access**: Complete logging of all searches, video clip plays, and dossier exports with RBAC roles (`Admin`, `Investigator`, `Viewer`).

---

## 3. System Architecture & Tech Stack

The system is designed for **100% On-Premise Air-Gapped Deployment** with **zero external cloud dependency** at runtime.

```mermaid
flowchart TD
    subgraph Frontend["Command Center UI (Browser)"]
        UI["Dark-Theme Dashboard (HTML5 / Vanilla JS)"]
        GIS["Leaflet.js Interactive GIS Map"]
        GRAPH["Vis-Network Link Analysis Graph"]
        PLAYER["HTML5 Video Player + Dynamic Clip Stream"]
    end

    subgraph API["Backend Service (FastAPI)"]
        AUTH["JWT Authentication & RBAC"]
        SEARCH["Reciprocal Rank Fusion (RRF) Search Engine"]
        ANALYTICS["Spatial Analytics & Anomaly Engine"]
        MO_ENGINE["MO Vector Similarity Engine"]
        DOSSIER["Case Dossier PDF Generator"]
    end

    subgraph Workers["Asynchronous Ingestion Workers (Celery + Redis)"]
        CLIP_W["CLIP Frame Embedding Worker"]
        YOLO_W["YOLOv8 Object Detection Worker"]
        WHISPER_W["Whisper Speech-to-Text Worker"]
    end

    subgraph Storage["On-Premise Storage Layer"]
        PG[(PostgreSQL - FIRs, Suspects, Transcripts, Audit Logs)]
        QD[(Qdrant Vector DB - 512d CLIP Frame Vectors)]
        FS[(Local Video Archive & FFmpeg LRU Cache)]
    end

    UI -->|HTTP / REST + JWT| API
    API --> PG
    API --> QD
    Workers --> PG
    Workers --> QD
    Workers --> FS
    API --> FS
```

### Technical Component Summary
* **Backend API**: Python 3.11, FastAPI, SQLAlchemy, PBKDF2 Hashing, PyJWT.
* **AI & Multi-Modal Models**:
  * **Visual Embedding**: `openai/clip-vit-base-patch32` (PyTorch).
  * **Object Detection**: `YOLOv8n` (Ultralytics).
  * **Audio Transcription**: `OpenAI Whisper` (Offline local inference).
* **Databases**:
  * **PostgreSQL**: Structured metadata (FIRs, Persons, Transcripts, Audit Logs).
  * **Qdrant Vector DB**: High-performance frame vector search.
  * **Redis**: Celery task queue & asynchronous job management.
* **Frontend**: Responsive HTML5, Vanilla JavaScript, CSS3 Design System, **Leaflet.js** (GIS Map), **Vis-Network.js** (Link Graph).
* **Deployment**: Docker & Docker Compose (with optional `docker-compose.gpu.yml` for NVIDIA GPU acceleration).

---

## 4. Winning Hackathon Demonstration Scenario

### Scenario Title: *"The Bengaluru Chain-Snatching Gang Spree"*

```
[00:00 - 00:30] ANOMALY ALERT
  └─ Command Center receives an Anomaly Alert: "+180% surge in Theft/Chain Snatching in Koramangala PS".

[00:30 - 01:15] GIS & NATURAL LANGUAGE CCTV SEARCH
  └─ IO clicks Koramangala hotspot on Leaflet map.
  └─ IO types natural language query: "biker with yellow helmet snatching chain".
  └─ System instantly cuts and plays the exact 4-second video clip from Camera Koramangala-03.

[01:15 - 02:00] LINK GRAPH & CROSS-STATION MO MATCH
  └─ IO clicks "Trace Suspect Network".
  └─ Graph reveals Suspect "Raju alias Spike" linked to getaway vehicle KA-01-EQ-9921.
  └─ AI MO Matcher flags 2 identical unsolved FIRs in Indiranagar PS and HSR Layout PS.

[02:00 - 02:45] 1-CLICK CASE DOSSIER EXPORT
  └─ IO clicks "Generate Case Dossier".
  └─ System outputs an official court-ready intelligence report with FIR data, CCTV thumbnails, timestamp provenance, and suspect graph.
```

---

## 5. Security, Privacy & Ethics Framework

1. **100% On-Premise Data Privacy**: Runs completely offline within Karnataka Police data centers — no video or FIR data leaves the local network.
2. **Human-in-the-Loop Safeguards**: AI assists analysts by ranking evidence; it does not make automated arrests or legal decisions.
3. **No Biometric Mass Surveillance**: Focuses on event, vehicle, clothing, and activity search rather than biometric facial recognition.
4. **Immutable Audit Trail**: Every search, video view, and report download is logged with timestamp, user ID, and IP address for judicial auditability.

---

## 6. Implementation Readiness & Project Status

* **Core Engine**: Implemented & verified (FastAPI + Qdrant + CLIP + YOLO + Whisper + Celery).
* **Data Schemas & Synthetic Data**: Ready for seeding (Bengaluru Police Stations & FIR scenarios).
* **Analytics & UI Integration**: Ready for lightweight frontend deployment via Leaflet & Vis-Network.

**Product Readiness:** Hackathon Submission Ready.
