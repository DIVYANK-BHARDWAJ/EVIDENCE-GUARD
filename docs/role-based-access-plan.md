# Role-Based Access Plan

## Current implementation

EvidenceGuard has three global roles:

| Role | Current access | Current restriction |
|---|---|---|
| `viewer` | Search, play authorized clips, read transcripts and summaries, side-by-side comparison, saved searches, bookmarks, and private review notes | Cannot upload, manage users, administer audit logs, create or approve person observations, edit evidence metadata, re-index, change retention, delete footage, or export/download/share/report clips |
| `investigator` | All viewer review access plus video upload and library access | Cannot manage users or view the operational audit log. Must not treat model ranks as identity or guilt. |
| `admin` | All investigator access plus user management, audit view, Face ID enrollment, and service-health view | Should not use model ranking as an investigative conclusion. |

The API enforces these roles. Search and review endpoints require an authenticated user. Clip bytes require a bearer token and are served `Content-Disposition: inline`. `GET /videos` (library listing) and `POST /videos` (upload) require `admin` or `investigator`. User, audit, Face ID admin, and scope-grant endpoints require `admin`. `POST /review/export` and `GET /videos/{id}/clip?download=true` return 403.

The web interface hides Library, Audit, Users, and Face ID enrollment from viewers, and hides download/export/report controls. Hidden UI is not authorization. The backend is the enforcement boundary.

If a user has one or more `user_scopes` rows of type `camera`, reads are limited to those camera IDs. If they have no camera grants, the historical global-role behavior remains (all indexed cameras). Case grants are stored the same way for later case-scoped evidence.

## Proposed analyst role and hierarchy

Add `analyst` as an evidence-review role between viewer and investigator:

```text
viewer ⊂ analyst ⊂ investigator ⊂ admin
```

Every viewer capability is included in analyst; every analyst capability is included in investigator. This hierarchy does not replace server-side permission and camera/site/case-scope checks.

| Permission / feature | Viewer | Analyst | Investigator | Admin |
|---|:---:|:---:|:---:|:---:|
| Search authorized footage | Yes | Yes | Yes | Yes |
| View authorized clips, transcripts, and summaries | Yes | Yes | Yes | Yes |
| Compare two authorized clips side by side | Yes | Yes | Yes | Yes |
| Save searches, bookmarks, and private notes | Yes | Yes | Yes | Yes |
| View result-explanation signals | Yes | Yes | Yes | Yes |
| Create person observations linked to source clips | No | Yes | Yes | Yes |
| Confirm or reject person observations | No | Yes | Yes | Yes |
| Add case notes and build a case timeline | No | Yes | Yes | Yes |
| Upload new video evidence | No | No | Yes | Yes |
| Correct video/camera metadata | No | Versioned request only | Yes, versioned | Yes, versioned |
| Request re-indexing | No | No | Yes | Yes |
| Generate authorized case reports (PDF, JSON, CSV) | No | Yes | Yes | Yes |
| Download/export authorized clips | No | Yes | Yes | Yes |
| Export original raw footage | No | No, unless separately approved | Optional explicit permission | Yes |
| View own activity history | No | Yes | Yes | Yes |
| View system-wide audit logs | No | No | No | Yes |
| Manage users, roles, camera/site/case scopes | No | No | No | Yes |
| Configure retention, legal holds, models, or secrets | No | No | No | Yes |
| Delete evidence, records, reports, observations, or audit logs | No | **No** | **No by default** | Policy-controlled only |

### Analyst boundary

An analyst reviews already-ingested evidence, compares authorized clips, creates source-linked observations, builds case timelines, and produces authorized reports or clip exports. Analysts cannot upload, delete, re-index, manage users, alter retention, or overwrite original evidence metadata.

Exports require a case/incident reference and reason, apply a watermark, and are audit logged. Reports must state that AI results are retrieval candidates requiring human review.

### Investigator boundary

An investigator includes every analyst capability and can upload evidence, make approved versioned metadata corrections, and request re-indexing for assigned cases. Investigators cannot delete original evidence, modify audit records, manage users, or alter retention/system settings unless a separate administrative permission is assigned.

## Role-permission matrix

| Permission | Viewer | Investigator | Admin | Notes |
|---|:---:|:---:|:---:|---|
| Search indexed footage | Yes | Yes | Yes | Scope by assigned camera/case when grants exist. |
| Play clips / read transcripts / view summaries | Yes | Yes | Yes | Within authorized cameras. Playback is inline only. |
| Side-by-side clip comparison | Yes | Yes | Yes | Exactly two authorized clips. Review aid only; never labels the same person. |
| Save searches / bookmarks / private notes | Yes | Yes | Yes | Notes store video ID and timestamp. They do not change source metadata. |
| Export clips or reports | No | Case-scoped export is planned; not enabled in this release | Planned with reason and audit | Viewers have view-only access. Download/export/share/report are forbidden. |
| Upload / edit / delete evidence | No | Upload yes; silent overwrite, deletion, and retention changes no | Upload yes; retention/deletion remain policy-gated | Viewers have no ingestion or evidence-changing rights. |
| Person-observation create/approve | No | Planned | Planned | Not a viewer capability. |
| Manage users / audit / system settings | No | No | Yes | Audit users must not alter audit history. |

## Viewer / analyst

Viewers review evidence they are authorized to see. They do not change it.

Implemented review tools:

- select exactly two authorized search-result clips and play them side by side with camera ID, video ID, source timestamp, and clip duration on each player;
- shared Play, Pause, and Restart, plus a Sync playback toggle that seeks both clips to the same relative position;
- bookmark authorized clips and save search queries;
- private, non-evidentiary notes that include video ID and timestamp;
- audit events for search, clip view, comparison session, bookmark, and note actions.

Still planned, not required for this viewer slice:

- assigned-case filtering once `cases` land;
- redacted or watermarked playback where policy requires it;
- “flag for investigator review” without editing metadata.

Comparison results, fusion scores, and private notes are aids for a human reviewer. They must not be stored or displayed as an identity match or an investigative conclusion.

## Investigator

Extend the current upload/search role with casework tools:

- create and review time-bound person observations from source clips (planned);
- compare clips across authorized cameras (available now, same review-aid rules);
- correct camera/time metadata through a versioned change request (planned);
- request a controlled re-index after a metadata correction (planned);
- generate case-scoped, watermarked exports with reason and expiry (planned);
- collaborate through assignments, hand-offs, and non-destructive notes.

Investigators should not silently overwrite original evidence metadata, delete source footage, alter retention policy, manage accounts, or modify audit records.

## Administrator

Keep existing account and audit responsibilities, and add governance controls:

- assign camera/site/case scopes to users (`POST /review/scopes`);
- conduct periodic access reviews and disable dormant accounts;
- configure retention holds, legal holds, and deletion workflows subject to policy;
- inspect security events, failed logins, exports, permission changes, and model/index failures;
- manage integrations and service health separately from day-to-day evidence review.

For higher-security deployments, split `admin` into `access_admin` (accounts/scopes), `evidence_admin` (retention/provenance), and `operations_admin` (deployment/secrets).

## New authorization dimensions

| Dimension | Example | Enforcement point |
|---|---|---|
| Camera/site scope | Investigator A may access `gate-north` but not `custody-block`. | Filter search, video lists, clips, transcripts, summaries, comparison, bookmarks, notes, tracking, and MCP. |
| Case scope | A user can access only evidence attached to case `KSP-2026-014`. | Link videos to cases; validate membership server-side. |
| Purpose and reason | An export requires an incident number and purpose. | Require structured fields before creating the export. Viewers never receive this path. |
| Time-bound access | A contractor has 30-day view-only access. | Store grants with expiry and reject after expiration. |
| Data sensitivity | Restricted footage needs a special permission and watermark. | Apply policy before listing, playback, or search snippets. |
| Separation of duties | The person granting access cannot approve their own sensitive export. | Route approval to a different authorized user. |

Never rely on hidden navigation as authorization.

## Schema and audit

| Record | Key fields | Purpose |
|---|---|---|
| `user_scopes` | username, scope_type (`camera` \| `case`), scope_id | Camera/case grants. Empty camera grants keep global-role access. |
| `saved_searches` | username, query_text, optional filters | Private saved queries. |
| `clip_bookmarks` | username, video_id, camera_id, start/end/source timestamps | Private bookmarks of authorized clips. |
| `review_notes` | username, video_id, timestamp, body | Private review notes. Not evidence metadata. |
| `comparison_sessions` | username, left/right video and timestamps | Auditable comparison without identity labels. |
| `audit_logs` | username, action, detail, created_at | Includes `search`, `clip_view`, `comparison_session`, `bookmark`, `saved_search`, `review_note`. |

Audit at minimum: login success/failure, search, clip view, comparison session, bookmark, note, transcript/summary view, upload, metadata change, observation creation/review, export request/approval/download, role/scope change, retention action, and denied authorization. Audit data should be append-only for operational use.

## Delivery plan

1. Map viewer review permissions and keep upload, admin, observation, and export denied.
2. Add server-side camera scopes to all reads, not just the UI.
3. Add case scopes and versioned evidence metadata.
4. Add reviewed-observation permissions and export approval workflows for investigators/admins only.
5. Split administrative duties for production deployments.

## Acceptance criteria

- A viewer can compare exactly two authorized clips, with shared transport controls and optional synced relative playback.
- A viewer can save searches, bookmark clips, and write private notes that do not alter `videos` rows.
- A viewer cannot upload, manage users, read operational audit administration, create person observations, edit metadata, or download/export/share/report clips, including by calling the API directly.
- Comparison responses set `identity_inference` to false and include a human-review disclaimer.
- A viewer cannot access an unassigned camera by changing a URL, query parameter, or MCP request once camera grants exist.
- The interface is a convenience layer; the API remains the enforcement boundary.
