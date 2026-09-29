# EvidenceGuard documentation

Guides for the v0.4 evidence-search platform and the planned KSP intelligence layer. Start with the [project README](../README.md) for the workflow and architecture overview, then use the guide that matches the task.

| If you want to… | Read |
|---|---|
| Run the stack and issue a first search | [Getting started](getting-started.md) |
| Follow an investigator, admin, or agent through the product | [Workflow](workflow.md) |
| Understand services, indexing, and the seven-stage search | [Architecture](architecture.md) |
| Call the HTTP API | [API reference](api.md) |
| Call search from an agent | [MCP](mcp.md) |
| See tables, payloads, and statuses | [Data model](data-model.md) |
| Set secrets and model backends | [Configuration](configuration.md) |
| Deploy with Docker or on a GPU host | [Deployment](deployment.md) |
| Review auth, audit, and what the system must not do | [Security](security.md) |
| See viewer, analyst, investigator, and admin permissions | [Role-based access](role-based-access-plan.md) |
| Work in the codebase | [Development](development.md) |
| Run or extend tests | [Testing](testing.md) |
| See what is shipped and what is planned | [Roadmap](roadmap.md) |
| Look up a term | [Glossary](glossary.md) |
| Enroll an operator Face ID | [Facial authentication](face-auth.md) |
| Create an operator account | [Operator accounts](accounts.md) |
| Manage operators, cameras, and Face ID | [Admin control center](admin.md) |
| Propose a change | [Contributing](contributing.md) |

## Product in one paragraph

EvidenceGuard indexes recorded CCTV and bodycam video on premises. CLIP stores visual embeddings in Qdrant, YOLOv8 stores object detections in PostgreSQL, and Whisper stores timestamped transcripts for full-text search. A shared core fuses those rankings with weighted reciprocal rank fusion, optionally reranks them, and returns a playable clip. FastAPI serves investigators through a war-room UI. The same core is exposed to agents through MCP.

## Source documents

These guides are distilled from:

- [EvidenceGuard PRD](../EvidenceGuard_PRD.md) — users, requirements, acceptance criteria, risks
- [Technical documentation](../EvidenceGuard_Technical_Documentation.md) — implementation-level behavior of the reviewed codebase

When a guide and a source document disagree, treat the source document as the specification of reviewed behavior, and treat anything marked planned as roadmap.

## Status of this documentation

Documented implementation version: `0.4.0.0`.

Shipped in that version: ingestion, hybrid search, clips, summaries, MCP, JWT, RBAC, and audit logging.

Pending verification: full Docker end-to-end run and production performance benchmarks.

Planned and not implemented: incident, person, and location intelligence, relationship graphs, modus-operandi analysis, anomaly alerts, and retention or provenance controls.
