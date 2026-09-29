from common.models import AuditLog, User, UserScope, Video
from api.auth import create_access_token, hash_password


def viewer_token(db_session, username="review-viewer"):
    user = User(username=username, hashed_password=hash_password("password"), role="viewer")
    db_session.add(user)
    db_session.commit()
    return {"Authorization": f"Bearer {create_access_token(username, 'viewer')}"}


def seed_video(db_session, video_id, camera_id="gate-north"):
    video = Video(id=video_id, filename="cam.mp4", camera_id=camera_id, status="indexed")
    db_session.add(video)
    db_session.commit()
    return video


def test_viewer_cannot_list_library(client, db_session):
    headers = viewer_token(db_session)
    response = client.get("/videos", headers=headers)
    assert response.status_code == 403


def test_viewer_cannot_download_clip(client, db_session):
    headers = viewer_token(db_session, "dl-viewer")
    seed_video(db_session, "33333333-3333-4333-8333-333333333333")
    response = client.get(
        "/videos/33333333-3333-4333-8333-333333333333/clip?start=0&end=10&download=true",
        headers=headers,
    )
    assert response.status_code == 403


def test_viewer_cannot_export(client, db_session):
    headers = viewer_token(db_session, "export-viewer")
    response = client.post("/review/export", headers=headers)
    assert response.status_code == 403


def test_compare_requires_exactly_two_clips(client, db_session):
    headers = viewer_token(db_session, "cmp-viewer")
    seed_video(db_session, "44444444-4444-4444-8444-444444444444")
    response = client.post(
        "/review/compare",
        headers=headers,
        json={"clips": [{"video_id": "44444444-4444-4444-8444-444444444444", "start_ts": 0, "end_ts": 10, "source_ts": 5}]},
    )
    assert response.status_code == 400


def test_compare_two_authorized_clips(client, db_session):
    headers = viewer_token(db_session, "cmp-ok")
    left = "55555555-5555-4555-8555-555555555555"
    right = "66666666-6666-4666-8666-666666666666"
    seed_video(db_session, left, "gate-north")
    seed_video(db_session, right, "gate-south")
    response = client.post(
        "/review/compare",
        headers=headers,
        json={
            "clips": [
                {"video_id": left, "start_ts": 1, "end_ts": 11, "source_ts": 6, "camera_id": "gate-north"},
                {"video_id": right, "start_ts": 2, "end_ts": 12, "source_ts": 7, "camera_id": "gate-south"},
            ]
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["identity_inference"] is False
    assert "does not identify a person" in body["disclaimer"]
    assert body["left"]["video_id"] == left
    assert body["right"]["camera_id"] == "gate-south"
    assert body["left"]["duration"] == 10
    audit = db_session.query(AuditLog).filter(AuditLog.username == "cmp-ok", AuditLog.action == "comparison_session").all()
    assert audit


def test_scoped_viewer_cannot_compare_unauthorized_camera(client, db_session):
    headers = viewer_token(db_session, "scoped-viewer")
    seed_video(db_session, "77777777-7777-4777-8777-777777777777", "custody-block")
    seed_video(db_session, "88888888-8888-4888-8888-888888888888", "gate-north")
    db_session.add(UserScope(username="scoped-viewer", scope_type="camera", scope_id="gate-north"))
    db_session.commit()
    response = client.post(
        "/review/compare",
        headers=headers,
        json={
            "clips": [
                {"video_id": "88888888-8888-4888-8888-888888888888", "start_ts": 0, "end_ts": 8, "source_ts": 4},
                {"video_id": "77777777-7777-4777-8777-777777777777", "start_ts": 0, "end_ts": 8, "source_ts": 4},
            ]
        },
    )
    assert response.status_code == 403


def test_viewer_bookmark_and_private_note(client, db_session):
    headers = viewer_token(db_session, "note-viewer")
    other = viewer_token(db_session, "other-viewer")
    video_id = "99999999-9999-4999-8999-999999999999"
    seed_video(db_session, video_id)
    saved = client.post(
        "/review/saved-searches",
        headers=headers,
        json={"query_text": "red shirt camera:gate-north"},
    )
    assert saved.status_code == 201
    book = client.post(
        "/review/bookmarks",
        headers=headers,
        json={"video_id": video_id, "camera_id": "gate-north", "start_ts": 0, "end_ts": 10, "source_ts": 5},
    )
    assert book.status_code == 201
    note = client.post(
        "/review/notes",
        headers=headers,
        json={"video_id": video_id, "timestamp": 5, "body": "Check gait at this offset. Not a conclusion."},
    )
    assert note.status_code == 201
    assert note.json()["metadata_modified"] is False
    listed = client.get("/review/notes", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()["notes"]) == 1
    hidden = client.get("/review/notes", headers=other)
    assert hidden.json()["notes"] == []
    video = db_session.query(Video).filter(Video.id == video_id).one()
    assert video.filename == "cam.mp4"
    actions = {row.action for row in db_session.query(AuditLog).filter(AuditLog.username == "note-viewer").all()}
    assert "bookmark" in actions
    assert "review_note" in actions
    assert "saved_search" in actions
