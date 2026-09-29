# Operator accounts

EvidenceGuard stores operator identities in PostgreSQL through SQLAlchemy. `DATABASE_URL` may point at local PostgreSQL or a Neon pooled PostgreSQL URL. Qdrant still stores CLIP video-frame vectors.

## Registration

`POST /auth/register` creates a `viewer` with `account_status=pending_email_verification`. The request schema rejects a client-supplied role. The password is stored as a PBKDF2 hash. Brevo sends a 6-digit verification code. `POST /auth/register/verify-email` marks the email verified.

When `REQUIRE_ADMIN_ACCOUNT_APPROVAL=false`, verification sets the account active. When it is `true`, verification sets `pending_approval` and an administrator calls `POST /admin/users/{user_id}/approve`.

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
