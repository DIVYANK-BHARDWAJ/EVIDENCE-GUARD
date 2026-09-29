# Facial authentication — demo feature

Face authentication is used only for authenticating consenting enrolled EvidenceGuard operators. It is not used to identify people in uploaded evidence.

The evidence pipeline (Celery, CLIP, YOLOv8, Whisper, Qdrant `video_frames`) does not read `face_profiles` and does not run MTCNN or FaceNet.

## Architecture

```text
Browser login camera
        │
        ▼
POST /auth/face/login
        │
        ▼
core/face_auth.py
  MTCNN → one aligned face → InceptionResnetV1 → 512-d vector
        │
        ▼
PostgreSQL face_profiles
        │
        ▼
User → existing JWT
```

Password login is unchanged and does not require enrollment.

## Model

| Piece | Choice |
|---|---|
| Package | `facenet-pytorch==2.6.0` |
| Detector | MTCNN |
| Embedding | InceptionResnetV1 pretrained on `vggface2` |
| Vector | 512 dimensions, L2-normalized |
| Runtime | Local CPU, or CUDA when PyTorch can see a GPU |
| Weights | Cached under `TORCH_HOME` (Compose uses `/models`) |

No face image is sent to OpenAI, Anthropic, Google, AWS, or Azure. Raw captures are held in memory only long enough to embed, then discarded. They are not written to `uploads/`.

## Enrollment

1. Sign in as an administrator with a password.
2. Open **FACE ID ENROLLMENT**.
3. Choose an existing operator.
4. Check the consent box. The camera will not start without it.
5. Capture five samples: forward, slight left, slight right, forward, final.
6. The API stores the biometric template and writes an audit row `face_enrollment`.

Administrators, investigators, analysts, and viewers capture their own face while creating an account. The signup screen says an administrator is approving the request. Five captures create a pending `FaceEnrollmentRequest` and keep the account at `pending_approval` after email verification. Face login stays off until an administrator opens **FACE ID REQUESTS** or **VIEW FACE CAPTURES** on that new account and approves the photographs. Approval copies the sealed template onto `face_profiles` and deletes the temporary JPEGs. The Brevo notice contains the operator, request id, and `/admin/face-requests/<request_id>/review`. It does not attach the photographs. That link still requires an administrator session. Operator Profile remains available for a later re-enrollment request.

Operators cannot enroll themselves during login. An administrator can still enroll someone directly from **FACE ID ENROLLMENT**. Re-enrollment from that screen replaces the active template and records `face_replaced`. A second direct enrollment without replacement returns `FACE_ALREADY_ENROLLED`.

## Login

On the sign-in screen choose **AUTHENTICATE WITH FACE ID**, center one face, and choose **VERIFY IDENTITY**. A match returns the same bearer token shape as `POST /auth/token`, plus `authentication_method: "face"`.

A failure says "We couldn't verify your identity." The response does not name the closest enrolled operator and does not include a similarity score.

## Removal and shutdown

- **REMOVE FACE ID** in the enrollment screen, or `DELETE /auth/face/{user_id}` as an admin.
- `FACE_AUTH_ENABLED=false` disables every biometric route and hides the camera button. Password login keeps working.

## Environment

See [Configuration](configuration.md). Thresholds shipped here are starting points for a handful of teammates. Calibrate `FACE_MATCH_THRESHOLD` and `FACE_MATCH_MARGIN` on real enrollment captures before relying on them. A match must clear the threshold and lead the next candidate by the margin.

`FACE_LIVENESS_ENABLED=false` by default. Turning it on requires a left or right head-turn before the final frame. That check only looks for pose change. It is not evaluated presentation-attack detection. Production biometric login would need a separately tested liveness system.

If `FACE_EMBEDDING_ENCRYPTION_KEY` is set to a Fernet key, templates are sealed before they are written. Without that key they are stored as raw float32 bytes inside PostgreSQL. Disk encryption remains a deployment control either way. Do not invent or commit a key in source.

## API

| Method | Path | Access |
|---|---|---|
| `GET` | `/auth/face/capabilities` | Public. Reports whether the feature and liveness flag are on |
| `POST` | `/auth/face/enroll` | Admin. Multipart `user_id`, `consent=true`, five `samples` |
| `POST` | `/auth/face/login` | Public, rate-limited. Multipart `frame` |
| `GET` | `/auth/face/enrollments` | Admin. Usernames and enrolled yes/no. No vectors |
| `GET` | `/auth/face/status/{user_id}` | Admin |
| `DELETE` | `/auth/face/{user_id}` | Admin |
| `POST` | `/auth/face/enrollment-request` | Signed-in investigator, analyst, or viewer. Five samples and `consent=true`. No `user_id` |
| `GET` | `/auth/face/enrollment-status` | The signed-in operator only |
| `POST` | `/auth/face/enrollment-cancel` | The signed-in operator only |
| `GET` | `/admin/face-requests` | Admin |
| `GET` | `/admin/face-requests/{request_id}` | Admin. Masked email. No filesystem path |
| `GET` | `/admin/face-requests/{request_id}/samples/{sample_id}` | Admin. `Cache-Control: no-store` |
| `POST` | `/admin/face-requests/{request_id}/approve` | Admin |
| `POST` | `/admin/face-requests/{request_id}/reject` | Admin. JSON `reason` |

Login attempts are limited to 5 per minute per client. Audit actions are `face_enrollment`, `face_enrollment_removed`, `face_login_success`, and `face_login_failure`. Failure details are reason codes such as `no_face` or `low_confidence`, not embeddings or candidate names.

## Schema

`scripts/migrate_face_auth.sql` creates `face_profiles`. API startup also runs SQLAlchemy `create_all`, which creates the table if it is missing and does not drop existing users.

## Docker

`docker compose up --build` installs `facenet-pytorch` with the API image. The first enrollment or face login downloads FaceNet weights into the `hf_cache` volume (`TORCH_HOME=/models`). Later logins do not call a cloud inference API. The Celery worker is not part of face login.

## Limits

- Hackathon/demo authentication, not a production biometric system.
- No proof against photos, masks, or replays unless a future liveness module is calibrated and `FACE_LIVENESS_ENABLED` is on.
- Thresholds must be calibrated on the people who will actually enroll.
- Templates are sensitive authentication data. Do not export them, log them, or reuse them for investigation.
