# Security

EvidenceGuard handles surveillance video. v0.4 provides authentication, authorization, audit logging, and a few request checks. It is not a finished operational security posture. This page separates what the code does today from what must be true before real evidence is stored.

## Product guardrails

These are requirements, not optional policy text:

- Models surface candidate clips. They do not decide enforcement actions.
- The system does not score a person for guilt, criminality, or recidivism.
- Uploaded evidence is not searched with facial recognition. A separate demo can match consenting enrolled operators at login only. Those templates are never applied to CCTV, bodycam, clips, or search.
- A high fusion score is a retrieval rank, not proof.
- Hackathon and demo environments use synthetic or non-production footage, not real citizen records.
- Analysts remain responsible for interpretation.

Future crime-intelligence features, if built, have to show source records, snippets, and the signals behind an alert, and a person has to confirm anything that leaves the tool as an investigative conclusion.

## What v0.4 enforces

| Control | Behavior |
|---|---|
| Authentication | Username or email plus password, then a fresh email OTP before the JWT when `EMAIL_OTP_ENABLED` is on. Face ID uses the same OTP step |
| Passwords | PBKDF2 hashes in `users.hashed_password` |
| Authorization | `admin`, `investigator`, `analyst`, `viewer`. Public registration stays `viewer` and cannot choose `admin`, `investigator`, or `analyst` |
| Account state | Unverified, pending approval, suspended, and disabled operators do not receive a login OTP or a JWT |
| Audit | Login, upload, search, clip view, comparison, bookmark, note, user creation, summarize |
| Upload limits | Extension allow-list and `MAX_UPLOAD_MB` while streaming |
| Path safety | Video IDs must be UUID-shaped before any upload path is built |
| Clip access | Clip bytes require the bearer token |
| Output escaping | Search data rendered in the UI is HTML-escaped |
| Local processing | Default embed, detect, transcribe, fuse, and local rerank/summarize stay on the host |

Clip responses are fetched with `Authorization` and played from a blob URL so the token is not placed in a query string.

## Development defaults

The Compose file still contains:

```text
JWT_SECRET=dev-secret-change-me
ADMIN_USERNAME=admin
ADMIN_PASSWORD=admin
```

They are environment-overridable. The process does not yet refuse to start when they are unchanged. Any host past a private demo must set new values. Fail-closed startup checks are a v0.5 requirement, so silence from the current process is not approval.

## Hardening still required

### Before operational use (P1)

- Refuse the default JWT secret.
- Refuse the default admin password.
- Finish full-stack Docker verification.
- Add GPU memory controls so a worker cannot exhaust the device.
- Scope which cameras a user may query. The role model is global today.

### Next (P2)

- Rate-limit login attempts and back off.
- Make worker retries idempotent so a redelivered task does not duplicate Qdrant points or transcript rows.
- Lock dependency versions.
- Isolate filesystem fixtures in tests so upload and cache paths cannot leak across cases.

### Governance, specified and not built

- Retention schedules and deletion
- Evidence provenance and chain of custody
- Privacy flags, including optional face blurring later
- Access review
- Evaluation of detection, transcription, and ranking on footage that matches real cameras and conditions
- Encryption in transit (TLS at the edge) and at rest, chosen for the deployment site
- Immutable audit storage

## Network

| Listener | Exposure |
|---|---|
| API `:8000` | Operator network only, behind TLS |
| PostgreSQL, Qdrant, Redis | Same host or an internal network, not the public internet |
| Anthropic API | Only if `RERANK_BACKEND` or `SUMMARIZE_BACKEND` is `anthropic` |

Leave both backends on `local` when the deployment must not open an outbound model call. The key `ANTHROPIC_API_KEY` should be absent in that case.

MCP uses stdio. Run it on the operator's machine or inside the trusted network. It uses the same databases as the API, so a client with that process has the search privileges of the configured service account. Pair it with a human who is allowed to see the footage.

## Review practice

Operational safety targets from the PRD, once a deployment is accepted:

- Every protected action is authenticated.
- Every defined audit event is stored.
- Path-traversal cases do not touch the filesystem.
- No deployment is left on the default secret or default admin password.

Those targets are acceptance criteria. They are not a certificate that a given install has been tested.

## Reporting issues

Report vulnerabilities privately to the maintainers of [DIVYANK-BHARDWAJ/EvidenceGuard](https://github.com/DIVYANK-BHARDWAJ/EvidenceGuard) rather than in a public issue, especially if the report includes a bypass of auth, audit, or the UUID path check.
