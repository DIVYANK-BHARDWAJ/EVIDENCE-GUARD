# Role-Based Access Plan

## Current implementation

EvidenceGuard has three global roles:

| Role | Current access | Current restriction |
|---|---|---|
| `viewer` | Search, view clips, transcripts, summaries, and the prototype tracking view | Cannot upload or manage users. |
| `investigator` | All viewer access plus video upload and library access | Cannot manage users or view audit records. |
| `admin` | All investigator access plus user management, audit view, and service-health view | Should not use model ranking as an investigative conclusion. |

The API enforces these roles for upload and user-management endpoints. Search and review endpoints require any authenticated user. The web interface mirrors the same division by hiding the Library for viewers and Audit/Users for non-admins.

Today the roles are global: a user who can search can search all indexed cameras. Camera-level authorization is planned but is not yet enforced.

## Recommended permissions

Move from a role-only check toward permission checks assigned through roles. Keep the three existing roles for a simple deployment, but represent each capability explicitly so access can be narrowed later without breaking the UI.

| Permission | Viewer | Investigator | Admin | Notes |
|---|:---:|:---:|:---:|---|
| Search indexed footage | Yes | Yes | Yes | Scope by approved camera/site/case. |
| Play clips and read transcripts | Yes | Yes | Yes | Watermark/export rules can be separate permissions. |
| View summaries and tracking candidates | Yes | Yes | Yes | Show that tracking is a review aid, not identity proof. |
| Save private search/bookmarks | Yes | Yes | Yes | Audit the action, not necessarily note contents unless policy requires it. |
| Create reviewed person observations | No | Yes | Yes | Observations must reference source clips and timestamps. |
| Upload and label evidence | No | Yes | Yes | Include upload source, camera, and case metadata. |
| Correct metadata / request re-indexing | No | Yes, own or assigned cases | Yes | Preserve previous values in audit history. |
| Export clips or reports | Optional, approval required | Yes, case-scoped | Yes | Use reason, watermark, expiry, and audit log. |
| View case-wide activity / assigned cameras | Assigned only | Assigned only | All | Requires camera/case scope. |
| View audit log | No | Optional: own activity only | Yes | Audit users must not be able to alter audit history. |
| Manage users and role assignments | No | No | Yes | Require strong authentication and no shared accounts. |
| Manage camera/case scopes and retention | No | No | Yes, preferably a separate policy-admin permission | High-impact configuration needs an audit trail. |
| Configure models, integration secrets, and system health | No | No | Yes, preferably operations-admin only | Separate operational access from evidence-review access where possible. |

## Role improvements

### Viewer / analyst

Add safe review features without granting ingestion or administration:

- saved searches, bookmarks, and timestamped review notes;
- assigned-case and assigned-camera filtering;
- redacted or watermarked playback where policy requires it;
- “flag for investigator review” rather than editing evidence metadata;
- visible provenance for every result: video ID, camera, timestamp, source signals, and review status.

### Investigator

Extend the current upload/search role with casework tools:

- create and review time-bound person observations from source clips;
- compare clips across authorized cameras and create a review queue;
- correct camera/time metadata through a versioned change request;
- request a controlled re-index after a metadata correction;
- generate case-scoped, watermarked exports with reason and expiry;
- collaborate through assignments, hand-offs, and non-destructive notes.

Investigators should not silently overwrite original evidence metadata, delete source footage, alter retention policy, manage accounts, or modify audit records.

### Administrator

Keep existing account and audit responsibilities, and add governance controls:

- assign camera/site/case scopes to users and groups;
- conduct periodic access reviews and disable dormant accounts;
- configure retention holds, legal holds, and deletion workflows subject to policy;
- manage approved taxonomy values for observations and search filters;
- inspect security events, failed logins, exports, permission changes, and model/index failures;
- manage integrations and service health separately from day-to-day evidence review.

For higher-security deployments, split `admin` into `access_admin` (accounts/scopes), `evidence_admin` (retention/provenance), and `operations_admin` (deployment/secrets). A single all-powerful role is convenient for a demo but creates avoidable operational risk.

## New authorization dimensions

Roles alone are not sufficient for surveillance evidence. Add these checks to every endpoint and background action that reads or changes protected data:

| Dimension | Example | Enforcement point |
|---|---|---|
| Camera/site scope | Investigator A may access `gate-north` but not `custody-block`. | Filter queries, video lists, clips, transcripts, summaries, and exports server-side. |
| Case scope | A user can access only evidence attached to case `KSP-2026-014`. | Link videos and observations to cases; validate membership server-side. |
| Purpose and reason | An export requires an incident number and purpose. | Require structured fields before creating the export. |
| Time-bound access | A contractor has 30-day view-only access. | Store grants with expiry and reject after expiration. |
| Data sensitivity | Restricted footage needs a special permission and watermark. | Apply policy before listing, playback, download, or search snippets. |
| Separation of duties | The person granting access cannot approve their own sensitive export. | Route approval to a different authorized user. |

Never rely on hidden navigation as authorization. The backend must apply scope checks to search results, lists, clip generation, transcripts, summaries, tracking, exports, and MCP tools.

## Suggested schema and audit changes

Introduce the following records:

| Record | Key fields | Purpose |
|---|---|---|
| `permissions` | name, description | Defines capabilities such as `evidence.export`. |
| `role_permissions` | role, permission | Maps the three existing roles to capabilities. |
| `user_scopes` | user, scope_type, scope_id, expires_at | Grants camera/site/case access. |
| `cases` and `case_videos` | case ID, video ID | Provides case-level access control and provenance. |
| `export_requests` | requester, reason, approver, expiry, output hash | Makes exports reviewable and traceable. |
| `audit_logs` additions | request ID, target type/ID, outcome, source IP where appropriate | Captures both allowed and denied sensitive actions. |

Audit at minimum: login success/failure, search, clip view, transcript view, upload, metadata change, observation creation/review, export request/approval/download, role/scope change, retention action, and denied authorization attempt. Audit data should be append-only for operational use.

## Delivery plan

1. Define permission constants and map the current three roles without changing their existing behavior.
2. Add server-side camera scopes to all reads, not just the UI; test unauthorized search, clip, transcript, summary, tracking, and MCP access.
3. Add case scopes and versioned evidence metadata.
4. Add reviewed-observation permissions and export approval workflows.
5. Split administrative duties for production deployments and conduct access reviews.

## Acceptance criteria

- A viewer cannot access an unassigned camera by changing a URL, query parameter, or MCP request.
- An investigator can upload and work only within assigned camera/site/case scopes.
- Every export and high-impact metadata change has a reason, actor, timestamp, and immutable audit event.
- Existing `admin`, `investigator`, and `viewer` accounts retain their documented baseline access during migration.
- The interface is a convenience layer; the API remains the enforcement boundary.
