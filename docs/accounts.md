# Operator accounts

EvidenceGuard stores operator identities in PostgreSQL through SQLAlchemy. `DATABASE_URL` may point at local PostgreSQL or a Neon pooled PostgreSQL URL. Qdrant still stores CLIP video-frame vectors.

## Registration

`POST /auth/register` accepts `requested_role` of `viewer`, `analyst`, or `investigator`. The default is `viewer`. `admin` and a client-supplied `role` are rejected. The stored `role` stays `viewer` until an administrator approves the account, and authorization always reads `role`, not `requested_role`. The password is stored as a PBKDF2 hash. Brevo sends a 6-digit verification code. No JWT is issued.

`POST /auth/register/verify-email` marks the email verified and sets `account_status=pending_approval`. Brevo tells active administrators that a review is waiting. The review link opens the application and does not approve the account by itself.

`POST /admin/users/{user_id}/approve` is administrator-only. `approved_role` may be `viewer`, `analyst`, or `investigator`. Omitting it applies `requested_role`. That call sets `role`, `account_status=active`, `approved_at`, and `approved_by_admin_id`. Promoting someone to `admin` stays on `PATCH /admin/users/{user_id}/role` and still requires confirmation. `POST /admin/users/{user_id}/reject` sets `rejected` and does not activate a role.

Existing accounts may have `requested_role` null. Their current `role` stays in force.

Viewer can search, open clips, compare results, and bookmark. Analyst can also upload, use the library, review observations, write case notes, export clips, and generate reports. Investigator can do those and reindex evidence. Admin can manage operators, roles, cameras, Face ID approval, and protected cleanup. Face ID enrollment is available only after the account is active, and the template stays inactive until a separate administrator approval.

## Login

`POST /auth/token` accepts a username or an email. When `EMAIL_OTP_ENABLED=true`, a correct password does not return a JWT. Brevo sends a new login code and the client completes `POST /auth/otp/verify`. Face ID login follows the same second step. Each resend replaces the previous code.

Accounts that are unverified, pending approval, suspended, or disabled are rejected before a login email is sent.

## Existing operators

Startup adds new user columns without dropping rows. Existing accounts stay active and email-verified so the current demo administrator can still sign in while email OTP is off. Set `ADMIN_EMAIL` and restart: if the seeded administrator has no email yet, that address is stored and marked verified. Then set `EMAIL_OTP_ENABLED=true` and the Brevo sender variables. An empty `EMAIL_OTP_ENABLED` follows whether `BREVO_API_KEY` is set. Operators with no email cannot complete an OTP login.

Local PostgreSQL starts with `docker compose up`. For Neon, set `DATABASE_URL` to the pooled URL and run:

```text
docker compose -f docker-compose.yml -f docker-compose.neon.yml up --build
```

Apply `scripts/migrate_accounts.sql` on an existing PostgreSQL database if you want the indexes and challenge tables created before the first API boot. The API also creates missing tables and columns.

## Local and hosted databases

Leave `DATABASE_URL` unset in Compose to use the bundled PostgreSQL service. Set `DATABASE_URL` to a Neon pooled URL to store accounts there. Do not put that URL or `BREVO_API_KEY` in frontend code.

Unit tests use SQLite and a fake email sender. They do not call Brevo or Neon.
