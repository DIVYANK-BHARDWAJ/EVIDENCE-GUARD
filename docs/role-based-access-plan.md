# Role-Based Access Plan

## Current implementation

EvidenceGuard has four global roles. Permissions are explicit and server-side. `viewer` is a strict subset of `analyst`, and `analyst` is a strict subset of both `investigator` and `admin`.

| Role | Current access | Current restriction |
|---|---|---|
| `viewer` | Search, play authorized clips, read transcripts and summaries, side-by-side comparison, saved searches, bookmarks, and private review notes | Cannot upload, manage users, administer audit logs, create or review person observations, edit evidence metadata, export clips, or generate reports |
| `analyst` | Every viewer capability, plus observations, case notes, case timeline clips, match-explanation signals, video upload, library access, watermarked clip export, and case reports | Cannot delete evidence or records, manage users, scopes, cameras, retention, models, secrets, or audit logs, request a re-index, or export raw original footage |
| `investigator` | Every analyst capability, plus `evidence.reindex` | Cannot manage users or view the operational audit log. Must not treat model ranks as identity or guilt. Re-index remains investigator-only and is not an analyst action. |
| `admin` | Every investigator capability plus user management, audit view, scope grants, Face ID enrollment, and service-health view | Should not use model ranking as an investigative conclusion. Original-footage export still requires an explicit grant. |

The API enforces these permissions on search, video lists, clips, transcripts, summaries, tracking, bookmarks, observations, exports, downloads, reports, and MCP tools. Clip bytes require a bearer token and are served `Content-Disposition: inline`. `GET /videos` requires `evidence.library` and `POST /videos` requires `evidence.upload`. Analysts, investigators, and admins hold both. Viewers hold neither. User, audit, Face ID admin, and scope-grant endpoints require `admin`. `POST /review/export` and `GET /videos/{id}/clip?download=true` stay denied. Analyst clip export is `POST /review/exports`, which requires a case reference and a reason.

The web interface hides Audit, Users, and Face ID enrollment from viewers, analysts, and investigators. Viewers also do not see the library. Analysts, investigators, and admins see Upload in the library and Export on detection results. Report controls stay hidden for viewers. Hidden UI is not authorization. The backend is the enforcement boundary.

If a user has one or more `user_scopes` rows of type `camera`, reads and exports are limited to those camera IDs. If they have no camera grants, the historical global-role behavior remains (all indexed cameras). Case grants are enforced the same way on observations, exports, and reports.

## Analyst role and hierarchy

`analyst` is the evidence-review role between viewer and investigator:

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
| Upload new video evidence and open the library | No | Yes | Yes | Yes |
| Correct video/camera metadata | No | Versioned request only | Yes, versioned | Yes, versioned |
| Request re-indexing | No | No | Yes | Yes |
| Generate authorized case reports (PDF, JSON, CSV) | No | Yes | Yes | Yes |
| Export authorized clips from detection results | No | Yes | Yes | Yes |
| Export original raw footage | No | Only with `evidence.export_original` | Only with `evidence.export_original` | Only with `evidence.export_original` |
| View own activity history | No | Not exposed | Not exposed | Yes, system audit |
| View system-wide audit logs | No | No | No | Yes |
| Manage users, roles, camera/site/case scopes | No | No | No | Yes |
| Configure retention, legal holds, models, or secrets | No | No | No | Yes |
| Delete evidence, records, reports, observations, or audit logs | No | No | No | No |

### Analyst boundary

An analyst reviews authorized evidence, compares clips, creates source-linked observations, builds case timelines, uploads video into the library, and exports authorized detection hits. Analysts cannot delete evidence, re-index, manage users, alter retention, or overwrite original evidence metadata.

Detection results show Export and Upload only when the signed-in role is analyst, investigator, or admin. Export opens the watermark confirmation. Upload opens the library ingest form. Viewers do not see either control.

Exports require a case/incident reference and reason, apply a watermark, and are audit logged. Reports must state that AI results are retrieval candidates requiring human review.

### Investigator boundary

An investigator includes every analyst capability, including upload, library access, and clip export, and is the role that can request re-indexing. Investigators cannot delete original evidence, modify audit records, manage users, or alter retention or system settings.

## Role-permission matrix

| Permission | Viewer | Analyst | Investigator | Admin | Notes |
|---|:---:|:---:|:---:|:---:|---|
| `evidence.search` | Yes | Yes | Yes | Yes | Scope by assigned camera/case when grants exist. |
| `evidence.view` | Yes | Yes | Yes | Yes | Within authorized cameras. Playback is inline only. |
| `evidence.compare` | Yes | Yes | Yes | Yes | Exactly two authorized clips. Never a confirmed identity. |
| `evidence.bookmark` | Yes | Yes | Yes | Yes | Notes store video ID and timestamp. They do not change source metadata. |
| `observation.create` / `observation.review` | No | Yes | Yes | Yes | Statuses are `unreviewed`, `confirmed_observation`, or `rejected`. |
| `case.note.create` | No | Yes | Yes | Yes | Notes and timeline attachments are non-destructive. |
| `evidence.export_clip` | No | Yes | Yes | Yes | Reason, case reference, watermark, hash, expiry, and audit required. |
| `evidence.export_original` | No | No | No | No | Explicit per-user grant only. Not included in any role. |
| `report.generate` / `report.download` | No | Yes | Yes | Yes | PDF plus JSON/CSV manifest. Watermarked and audit logged. |
| `evidence.upload` / `evidence.library` | No | Yes | Yes | Yes | Shown as Upload on detection results and as the library ingest form. |
| `evidence.reindex` | No | No | Yes | Yes | Reserved for investigator and admin. Not an analyst permission. |
| Delete evidence, observations, reports, or audit | No | No | No | No | No role receives a delete permission. |
| `user.manage` / `audit.view` / `scope.manage` | No | No | No | Yes | Analysts cannot change roles, scopes, retention, or audit history. |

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

Investigators include every analyst capability:

- upload video and open the library for authorized cameras;
- create and review time-bound person observations;
- compare clips across authorized cameras;
- propose camera or filename corrections as append-only revisions;
- export authorized detection hits and generate case reports.

`evidence.reindex` is the investigator-only addition. Re-index after a metadata correction remains a separate workflow and is not granted to analysts.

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
| `audit_logs` | username, action, detail, created_at | Includes search, clip view, comparison, bookmark, note, observation, export, and report actions. Append-only. |
| `person_observations` | video, camera, case, time range, status | Human review status. Never an automatic identity. |
| `evidence_exports` | reason, case, watermark, sha256, token, expiry | Watermarked clip package. Original bytes only with an explicit grant. |
| `case_reports` | case, watermark, sha256, manifest | PDF report plus JSON/CSV manifest of authorized rows only. |
| `metadata_revisions` | field, original value, proposed value | Append-only. Does not overwrite `videos`. |
| `user_permission_grants` | username, permission | Explicit grants such as `evidence.export_original`. |

Audit at minimum: login success/failure, search, clip view, comparison session, bookmark, note, transcript/summary view, upload, metadata change, observation creation/review, export request/approval/download, role/scope change, retention action, and denied authorization. Audit data should be append-only for operational use.

## Delivery plan

1. Viewer review is in place. Viewers stay denied for upload, observations, export, and reports.
2. Camera scopes apply to reads, exports, and uploads, not only the UI.
3. Case scopes and append-only metadata revisions are enforced for analyst casework.
4. Analysts can upload, export authorized detection hits, and generate reports. Viewers remain denied. Re-index stays with investigator and admin.
5. Split administrative duties for production deployments.

## Acceptance criteria

- A viewer can compare exactly two authorized clips, with shared transport controls and optional synced relative playback.
- A viewer can save searches, bookmark clips, and write private notes that do not alter `videos` rows.
- A viewer cannot upload, manage users, read operational audit administration, create person observations, or download/export/report clips, including by calling the API directly.
- An analyst can upload video, open the library, and export or report only assigned camera and case evidence. Detection results show Export and Upload for that role. Deletion attempts return 403. Export and report actions write audit events and do not modify the source file.
- Comparison responses set `identity_inference` to false and include a human-review disclaimer.
- A viewer cannot access an unassigned camera by changing a URL, query parameter, or MCP request once camera grants exist.
- The interface is a convenience layer; the API remains the enforcement boundary.
