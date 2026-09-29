# Admin control center

Only an active administrator can open **ADMIN CONTROL** or call `/admin/*`.

Operators, analysts, and viewers cannot change roles, register cameras, enroll Face ID, or run cleanup. Public registration always creates a viewer and rejects a role field.

## Operators

- Approve, suspend, reactivate, and disable accounts.
- Change roles among `viewer`, `analyst`, `investigator`, and `admin`.
- Promoting someone to admin requires confirmation.
- The last active administrator cannot be demoted or disabled.

Suspended and disabled accounts cannot use a password, email OTP, or Face ID.

## Face ID

An administrator enrolls, replaces, or removes an operator Face ID from the control center. The operator cannot enroll or delete their own profile. Templates stay in PostgreSQL `face_profiles` and are never sent to the evidence pipeline.

## Cameras

Register a camera, edit its name, or deactivate it. Deactivation blocks new uploads and keeps existing evidence.

Deleting the camera record asks for the camera ID and leaves videos in place. Deleting evidence asks for `DELETE <camera_id>` and removes only that camera's videos, detections, transcripts, transitions, files, and matching Qdrant points.

## Database control

The status panel reports whether PostgreSQL, Qdrant, and Redis are connected. It does not show credentials.

Expired login and email challenges can be deleted. Users, Face ID profiles, cameras, videos, and audit logs are not part of that cleanup. There is no SQL console.
