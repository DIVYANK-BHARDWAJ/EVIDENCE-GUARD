# Data model

v0.4 stores evidence metadata and security records in PostgreSQL, frame vectors in Qdrant, and media on the local filesystem. Column names below match `common/models.py` as reviewed for version `0.4.0.0`.

## `videos`

| Column | Meaning |
|---|---|
| `id` | String primary key, UUID assigned at upload |
| `filename` | Original upload name |
| `camera_id` | Optional camera identifier |
| `status` | `processing`, `indexed`, or `failed` |
| `uploaded_by` | Username of the uploader |
| `uploaded_at` | Creation time |

The raw file is `uploads/<id>.<ext>`, not a database blob.

## `detected_objects`

| Column | Meaning |
|---|---|
| `id` | Integer primary key |
| `video_id` | Parent video |
| `timestamp` | Detection time in seconds |
| `label` | Detector class, such as `person` or `car` |
| `confidence` | YOLO confidence |

Search uses these rows in two ways: as a hard filter when `object_label` is set (match within ±2 seconds of a visual hit), and as the object ranking list inside RRF.

## `audio_transcripts`

| Column | Meaning |
|---|---|
| `id` | Integer primary key |
| `video_id` | Parent video |
| `start_time` | Segment start in seconds |
| `end_time` | Segment end in seconds |
| `text` | Whisper text |
| `text_search_vector` | PostgreSQL `tsvector` for full-text search |

Create or backfill the vector and its GIN index with `scripts/migrate_tsvector.sql` before relying on lexical retrieval.

## `users`

| Column | Meaning |
|---|---|
| `id` | Integer primary key |
| `username` | Unique login name |
| `hashed_password` | PBKDF2 hash |
| `role` | `admin`, `investigator`, `analyst`, or `viewer` |

## `user_scopes`

| Column | Meaning |
|---|---|
| `username` | Grantee |
| `scope_type` | `camera` or `case` |
| `scope_id` | Camera ID or case ID |

No camera rows means global-role access. Presence of camera rows restricts reads to those IDs.

## `saved_searches`, `clip_bookmarks`, `review_notes`, `comparison_sessions`

Private viewer-review records. Notes and bookmarks do not modify evidence metadata. Comparison sessions store the two clip identities and timestamps only, with no identity label.

## Analyst casework records

`person_observations`, `case_notes`, and `case_timeline_clips` store review work beside the source video. They do not change `videos` or the file under `uploads/`. Observation status is `unreviewed`, `confirmed_observation`, or `rejected`, and none of those values is a confirmed identity.

`evidence_exports` and `case_reports` store the watermark, SHA-256 of the generated package, expiry, and one-time download token. Packages are written under `uploads/exports/` and `uploads/reports/`. `metadata_revisions` appends a proposed camera or filename change and leaves the original column in place. `user_permission_grants` holds explicit grants such as `evidence.export_original`. No role grant includes a delete permission.

## `face_profiles`

Operator login templates only. This table is not joined to videos, detections, or the Qdrant `video_frames` collection.

| Column | Meaning |
|---|---|
| `user_id` | One active template per `users.id` |
| `embedding` | Float32 bytes for the enrolled samples. Not a photograph |
| `embedding_dimension` | 512 for FaceNet |
| `model_name` / `model_version` / `detector_name` | `facenet-pytorch` InceptionResnetV1 `vggface2` and MTCNN |
| `enrollment_sample_count` | Number of samples packed into `embedding` |
| `is_active` | Inactive rows are ignored at login |
| `encrypted` | True when `FACE_EMBEDDING_ENCRYPTION_KEY` sealed the template |

## `audit_logs`

| Column | Meaning |
|---|---|
| `id` | Integer primary key |
| `username` | Actor |
| `action` | `login`, `upload`, `search`, `clip_view`, `comparison_session`, `bookmark`, `saved_search`, `review_note`, user creation, or `summarize` |
| `detail` | Event detail string |
| `created_at` | Event time |

Audit rows record that an action occurred. They are not a narrative of the investigation. Retention of these rows should be immutable once governance controls land; v0.4 does not yet enforce a retention schedule.

## Extended tables present for later use

`common/models.py` also defines:

| Table | Intended use |
|---|---|
| `video_events` | Future structured events inside a video |
| `camera_transitions` | Future cross-camera movement |

`GET /events/track` is the prototype consumer of that idea. Full cross-camera analytics are not a finished product surface.

## Qdrant collection `video_frames`

| Property | Value |
|---|---|
| Vector | 512 floats, L2-normalized CLIP embedding |
| Distance | Cosine |
| Payload `video_id` | Same ID as `videos.id` |
| Payload `camera_id` | Copied from the video |
| Payload `timestamp` | Frame time in seconds |
| Payload indexes | `camera_id`, `timestamp` |

There is one point per sampled frame (about 1 FPS), not one point per video. Search filters use the payload indexes, then fusion collapses points that share `(video_id, rounded timestamp)` with transcript and detection hits.

## `cameras` and `user_camera_access`

Administrators register cameras in `cameras` (`camera_id` unique, `status` `active` or `inactive`). Deactivating a camera keeps historical videos. Deleting the camera row does not delete those videos. `DELETE /admin/cameras/{camera_id}/evidence` is the only operation that removes that camera's videos, detections, transcripts, transitions, files, and Qdrant points. It filters `video_frames` by `camera_id` and does not drop the collection.

`user_camera_access` grants `view`, `search`, and `upload` per operator. Administrators are not limited by these rows. An operator with no rows keeps the previous global search and upload behavior.

`face_profiles.enrolled_by_admin_id` records which administrator stored the operator template. That template is not used by CLIP, YOLO, Whisper, or Qdrant search.

## Filesystem

| Path | Contents |
|---|---|
| `uploads/<video_id>.<ext>` | Original upload |
| `uploads/cache/*.mp4` | Generated clips, published only after a successful FFmpeg run |
| `uploads/cache/*.part` | In-progress clip writes; not served |

The cache pruner keeps at most 100 MP4 files, dropping the oldest.

## Planned KSP records

These entities are required by the product direction and are not v0.4 tables:

- incidents, persons, victims
- locations, police stations
- modus-operandi descriptors
- evidence links from an incident to a `video_id` and timestamp
- provenance and retention records

When they are added, video search should remain the system of record for footage, and the new tables should reference `videos.id` plus a timestamp rather than copying embeddings.
