"""Evidence notes stay tied to a full Video.id and a normalized timestamp."""

from pathlib import Path

from api.auth import create_access_token, hash_password
from common.models import AuditLog, EvidenceNote, User, UserScope, Video
from services.evidence_notes import format_timestamp, parse_note_timestamp


VIDEO_ID = "0b84ac51-f28f-4c21-a123-456789abcdef"
OTHER_ID = "11111111-2222-4333-8444-555555555555"


def headers(db, username, role):
    db.add(User(username=username, hashed_password=hash_password("password"), role=role, account_status="active", is_active=True))
    db.commit()
    return {"Authorization": f"Bearer {create_access_token(username, role)}"}


def seed(db, video_id=VIDEO_ID, camera_id="cam 05", duration=180.0, status="indexed"):
    video = Video(id=video_id, filename="clip.mp4", camera_id=camera_id, status=status, duration_seconds=duration)
    db.add(video)
    db.commit()
    return video


def test_timestamp_parser_accepts_seconds_mmss_and_hhmmss():
    assert parse_note_timestamp(90) == 90
    assert parse_note_timestamp("90") == 90
    assert parse_note_timestamp("1:30") == 90
    assert parse_note_timestamp("00:01:30") == 90
    assert format_timestamp(90) == "00:01:30"
    assert format_timestamp(152) == "00:02:32"


def test_timestamp_parser_rejects_negative_values():
    for value in (-1, "-1", "00:-1:00"):
        try:
            parse_note_timestamp(value)
        except Exception as exc:
            assert exc.code == "INVALID_TIMESTAMP"
        else:
            raise AssertionError(value)


def test_full_video_id_is_required(client, db_session):
    auth = headers(db_session, "note-analyst", "analyst")
    seed(db_session)
    short = client.post("/notes", headers=auth, json={"video_id": "0b84ac51", "timestamp": "00:00:08", "content": "Too short."})
    assert short.status_code == 400
    assert short.json()["detail"]["code"] == "INVALID_VIDEO_ID"
    missing = client.post("/notes", headers=auth, json={
        "video_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        "timestamp": "00:00:08",
        "content": "Missing video.",
    })
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "VIDEO_NOT_FOUND"


def test_note_stores_full_video_and_normalized_seconds(client, db_session):
    auth = headers(db_session, "note-owner", "analyst")
    seed(db_session, duration=30)
    denied = client.post("/notes", headers=auth, json={
        "video_id": VIDEO_ID,
        "timestamp": "00:00:42",
        "title": "Too late",
        "content": "Past the end.",
        "created_by": "admin",
    })
    assert denied.status_code == 400
    assert denied.json()["detail"]["code"] == "TIMESTAMP_OUT_OF_RANGE"
    assert db_session.query(EvidenceNote).count() == 0
    saved = client.post("/notes", headers=auth, json={
        "video_id": VIDEO_ID,
        "timestamp": "00:00:08",
        "title": "Person enters frame",
        "content": "Person appears near the doorway.",
        "created_by": "admin",
        "created_by_user_id": 1,
    })
    assert saved.status_code == 201, saved.text
    body = saved.json()
    assert body["video_id"] == VIDEO_ID
    assert body["timestamp_seconds"] == 8
    assert body["timestamp_display"] == "00:00:08"
    assert body["created_by"] == "note-owner"
    row = db_session.query(EvidenceNote).filter(EvidenceNote.note_id == body["note_id"]).one()
    assert row.video_id == VIDEO_ID
    assert row.timestamp_seconds == 8
    actions = {item.action for item in db_session.query(AuditLog).filter(AuditLog.username == "note-owner").all()}
    assert "note_created" in actions


def test_unauthenticated_cannot_create_notes(client, db_session):
    seed(db_session)
    response = client.post("/notes", json={"video_id": VIDEO_ID, "timestamp": "1", "content": "No token."})
    assert response.status_code == 401


def test_camera_scope_blocks_notes_and_admin_can_annotate(client, db_session):
    viewer = headers(db_session, "scoped-note", "viewer")
    admin = headers(db_session, "note-admin", "admin")
    seed(db_session, VIDEO_ID, "cam 05")
    seed(db_session, OTHER_ID, "custody")
    db_session.add(UserScope(username="scoped-note", scope_type="camera", scope_id="cam 05"))
    db_session.commit()
    blocked = client.post("/notes", headers=viewer, json={"video_id": OTHER_ID, "timestamp": "4", "content": "Hidden camera."})
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["code"] == "VIDEO_ACCESS_DENIED"
    allowed = client.post("/notes", headers=viewer, json={"video_id": VIDEO_ID, "timestamp": "4", "content": "Own camera."})
    assert allowed.status_code == 201
    admin_note = client.post("/notes", headers=admin, json={"video_id": OTHER_ID, "timestamp": "4", "content": "Admin note."})
    assert admin_note.status_code == 201


def test_owner_can_edit_and_delete_and_others_cannot(client, db_session):
    owner = headers(db_session, "edit-owner", "investigator")
    other = headers(db_session, "edit-other", "analyst")
    admin = headers(db_session, "edit-admin", "admin")
    seed(db_session, duration=60)
    created = client.post("/notes", headers=owner, json={"video_id": VIDEO_ID, "timestamp": "15", "title": "Bag", "content": "Bag visible."})
    note_id = created.json()["note_id"]
    forbidden = client.patch(f"/notes/{note_id}", headers=other, json={"content": "Changed by someone else."})
    assert forbidden.status_code == 403
    late = client.patch(f"/notes/{note_id}", headers=owner, json={"timestamp": "00:02:00"})
    assert late.status_code == 400
    assert late.json()["detail"]["code"] == "TIMESTAMP_OUT_OF_RANGE"
    edited = client.patch(f"/notes/{note_id}", headers=owner, json={"timestamp": "00:00:20", "title": "Bag visible", "video_id": OTHER_ID})
    assert edited.status_code == 400
    edited = client.patch(f"/notes/{note_id}", headers=admin, json={"content": "Bag visible near the door."})
    assert edited.status_code == 200
    assert edited.json()["content"] == "Bag visible near the door."
    assert edited.json()["video_id"] == VIDEO_ID
    listed = client.get(f"/videos/{VIDEO_ID}/notes", headers=owner)
    assert listed.status_code == 200
    assert [row["timestamp_seconds"] for row in listed.json()["notes"]] == [15]
    removed = client.delete(f"/notes/{note_id}", headers=other)
    assert removed.status_code == 403
    deleted = client.delete(f"/notes/{note_id}", headers=owner)
    assert deleted.status_code == 200
    assert deleted.json()["is_deleted"] is True
    row = db_session.query(EvidenceNote).filter(EvidenceNote.note_id == note_id).one()
    assert row.is_deleted is True
    assert row.deleted_by_username == "edit-owner"
    assert client.get(f"/videos/{VIDEO_ID}/notes", headers=owner).json()["notes"] == []
    actions = {item.action for item in db_session.query(AuditLog).filter(AuditLog.username == "edit-owner").all()}
    assert "note_deleted" in actions


def test_duration_is_probed_once(client, db_session, monkeypatch):
    auth = headers(db_session, "probe-user", "analyst")
    video = seed(db_session, duration=None)
    calls = {"count": 0}

    def fake_probe(path):
        calls["count"] += 1
        return {"ok": True, "duration": 40}

    monkeypatch.setattr("services.evidence_notes.find_upload", lambda video_id: "clip.mp4")
    monkeypatch.setattr("services.evidence_notes.probe_media", fake_probe)
    saved = client.post("/notes", headers=auth, json={"video_id": VIDEO_ID, "timestamp": "10", "content": "Inside the clip."})
    assert saved.status_code == 201
    db_session.refresh(video)
    assert video.duration_seconds == 40
    assert calls["count"] == 1
    again = client.post("/notes", headers=auth, json={"video_id": VIDEO_ID, "timestamp": "12", "content": "Second note."})
    assert again.status_code == 201
    assert calls["count"] == 1


def test_notes_can_be_filtered_by_video_and_text(client, db_session):
    auth = headers(db_session, "filter-user", "analyst")
    seed(db_session)
    seed(db_session, OTHER_ID, "cam 07")
    client.post("/notes", headers=auth, json={"video_id": VIDEO_ID, "timestamp": "8", "title": "Door", "content": "Person enters room."})
    client.post("/notes", headers=auth, json={"video_id": VIDEO_ID, "timestamp": "26", "title": "Speech", "content": "Speech begins."})
    client.post("/notes", headers=auth, json={"video_id": OTHER_ID, "timestamp": "3", "content": "Other camera."})
    listed = client.get("/notes", headers=auth, params={"video_id": VIDEO_ID, "q": "speech"})
    prefix = client.get("/notes", headers=auth, params={"video_id": VIDEO_ID[:8]})
    assert prefix.status_code == 200
    assert {row["video_id"] for row in prefix.json()["notes"]} == {VIDEO_ID}
    assert listed.status_code == 200
    assert listed.json()["label"] == "ANALYST NOTES"
    assert len(listed.json()["notes"]) == 1
    assert listed.json()["notes"][0]["timestamp_display"] == "00:00:26"


def test_library_copy_and_note_jump_use_the_full_video_id():
    page = Path("static/index.html").read_text(encoding="utf-8")
    assert 'data-video-id="${escapeHtml(v.video_id)}"' in page
    assert "Click to copy full hash" in page
    assert "v.video_id.substring(0, 8)" in page
    assert "navigator.clipboard.writeText" in page
    assert "VIDEO HASH COPIED" in page
    assert "function startEvidenceNote" in page
    assert "absolutePlayerTime()" in page
    assert "timestamp - 5" in page
    assert "openEvidenceFromNote" in page
    assert "ANALYST NOTES" in page
