from pathlib import Path

from api.auth import create_access_token, hash_password
from common.models import AudioTranscript, AuditLog, DetectedObject, User, UserScope, Video


def viewer_token(db_session, username):
    db_session.add(User(username=username, hashed_password=hash_password("password"), role="viewer"))
    db_session.commit()
    return {"Authorization": f"Bearer {create_access_token(username, 'viewer')}"}


def seed_video(db_session, video_id, camera_id="gate-north"):
    video = Video(id=video_id, filename="cam.mp4", camera_id=camera_id, status="indexed")
    db_session.add(video)
    db_session.commit()
    return video


def _role_token(db_session, username, role):
    return viewer_token(db_session, username) if role == "viewer" else _direct_role(db_session, username, role)


def _direct_role(db_session, username, role):
    db_session.add(User(username=username, hashed_password=hash_password("password"), role=role))
    db_session.commit()
    return {"Authorization": f"Bearer {create_access_token(username, role)}"}


def _clip(video_id, source=5, start=0, end=10, camera=None):
    payload = {"video_id": video_id, "start_ts": start, "end_ts": end, "source_ts": source}
    if camera:
        payload["camera_id"] = camera
    return payload


def test_anonymous_cannot_save_or_compare(client):
    saved = client.post("/review/saved-searches", json={"query_text": "person in red shirt"})
    compared = client.post("/review/compare", json={"clips": []})
    assert saved.status_code == 401
    assert compared.status_code == 401


def test_authenticated_user_saves_filters_and_reranker(client, db_session):
    headers = viewer_token(db_session, "save-owner")
    saved = client.post(
        "/review/saved-searches",
        headers=headers,
        json={
            "name": "North gate red-shirt search",
            "query_text": "person in red shirt",
            "camera_id": "gate-north",
            "object_label": "person",
            "start_ts": 90,
            "end_ts": 300,
            "reranker_backend": "local",
        },
    )
    assert saved.status_code == 201
    body = saved.json()
    assert body["search_id"]
    assert body["name"] == "North gate red-shirt search"
    assert body["query_text"] == "person in red shirt"
    assert body["camera_id"] == "gate-north"
    assert body["object_label"] == "person"
    assert body["start_ts"] == 90
    assert body["end_ts"] == 300
    assert body["reranker_backend"] == "local"
    listed = client.get("/review/saved-searches", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["searches"][0]["search_id"] == body["search_id"]
    actions = {row.action for row in db_session.query(AuditLog).filter(AuditLog.username == "save-owner").all()}
    assert "saved_search" in actions
    assert "saved_search_created" in actions


def test_empty_search_is_rejected(client, db_session):
    headers = viewer_token(db_session, "empty-save")
    response = client.post("/review/saved-searches", headers=headers, json={"query_text": "   "})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "SEARCH_NOT_SAVED"


def test_saved_search_is_private_and_owner_can_run_and_delete(client, db_session):
    owner = viewer_token(db_session, "search-owner")
    other = viewer_token(db_session, "search-other")
    saved = client.post(
        "/review/saved-searches",
        headers=owner,
        json={"query_text": "person in red shirt", "camera_id": ""},
    )
    search_id = saved.json()["search_id"]
    assert client.get(f"/review/saved-searches/{search_id}", headers=other).status_code == 404
    assert client.get("/review/saved-searches", headers=other).json()["searches"] == []
    renamed = client.patch(
        f"/review/saved-searches/{search_id}",
        headers=owner,
        json={"name": "Gate watch"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Gate watch"
    executed = client.post(f"/review/saved-searches/{search_id}/executed", headers=owner)
    assert executed.status_code == 200
    deleted = client.delete(f"/review/saved-searches/{search_id}", headers=owner)
    assert deleted.status_code == 204
    assert client.get(f"/review/saved-searches/{search_id}", headers=owner).status_code == 404
    actions = {row.action for row in db_session.query(AuditLog).filter(AuditLog.username == "search-owner").all()}
    assert "saved_search_executed" in actions
    assert "saved_search_deleted" in actions


def test_other_user_cannot_delete_saved_search(client, db_session):
    owner = viewer_token(db_session, "keep-owner")
    other = viewer_token(db_session, "keep-other")
    search_id = client.post(
        "/review/saved-searches",
        headers=owner,
        json={"query_text": "private query"},
    ).json()["search_id"]
    denied = client.delete(f"/review/saved-searches/{search_id}", headers=other)
    assert denied.status_code == 404
    assert client.get(f"/review/saved-searches/{search_id}", headers=owner).status_code == 200


def test_camera_access_is_enforced_for_saved_search(client, db_session):
    headers = viewer_token(db_session, "scoped-save")
    db_session.add(UserScope(username="scoped-save", scope_type="camera", scope_id="gate-north"))
    db_session.commit()
    denied = client.post(
        "/review/saved-searches",
        headers=headers,
        json={"query_text": "person", "camera_id": "custody-block"},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "CAMERA_ACCESS_DENIED"
    allowed = client.post(
        "/review/saved-searches",
        headers=headers,
        json={"query_text": "person", "camera_id": "gate-north", "reranker_backend": "rrf"},
    )
    assert allowed.status_code == 201
    assert allowed.json()["reranker_backend"] == "none"


def test_analyst_can_save_search(client, db_session):
    headers = _role_token(db_session, "save-analyst", "analyst")
    response = client.post("/review/saved-searches", headers=headers, json={"query_text": "backpack"})
    assert response.status_code == 201


def test_compare_rejects_wrong_counts(client, db_session):
    headers = viewer_token(db_session, "count-viewer")
    video_id = "12121212-1212-4212-8212-121212121212"
    seed_video(db_session, video_id)
    clip = _clip(video_id)
    assert client.post("/review/compare", headers=headers, json={"clips": []}).status_code == 400
    assert client.post("/review/compare", headers=headers, json={"clips": [clip]}).status_code == 400
    three = client.post("/review/compare", headers=headers, json={"clips": [clip, clip, clip]})
    assert three.status_code == 400
    assert three.json()["detail"]["code"] == "COMPARE_REQUIRES_EXACTLY_TWO_CLIPS"


def test_compare_rejects_missing_inaccessible_and_invalid_clips(client, db_session):
    headers = viewer_token(db_session, "guard-viewer")
    allowed = "13131313-1313-4313-8313-131313131313"
    blocked = "14141414-1414-4414-8414-141414141414"
    short = "15151515-1515-4515-8515-151515151515"
    seed_video(db_session, allowed, "gate-north")
    seed_video(db_session, blocked, "custody-block")
    video = seed_video(db_session, short, "gate-north")
    video.duration_seconds = 12
    db_session.add(UserScope(username="guard-viewer", scope_type="camera", scope_id="gate-north"))
    db_session.commit()
    missing = client.post(
        "/review/compare",
        headers=headers,
        json={"clips": [_clip(allowed), _clip("16161616-1616-4616-8616-161616161616")]},
    )
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "VIDEO_NOT_FOUND"
    denied = client.post(
        "/review/compare",
        headers=headers,
        json={"clips": [_clip(allowed), _clip(blocked)]},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "CLIP_ACCESS_DENIED"
    late = client.post(
        "/review/compare",
        headers=headers,
        json={"clips": [_clip(allowed), _clip(short, source=40, start=35, end=45)]},
    )
    assert late.status_code == 400
    assert late.json()["detail"]["code"] == "INVALID_TIMESTAMP"


def test_compare_returns_secure_urls_and_separate_metadata(client, db_session):
    headers = viewer_token(db_session, "pair-viewer")
    left = "17171717-1717-4717-8717-171717171717"
    right = "18181818-1818-4818-8818-181818181818"
    seed_video(db_session, left, "cam 05")
    seed_video(db_session, right, "cam 07")
    db_session.add(DetectedObject(video_id=left, timestamp=14, label="person", confidence=0.9))
    db_session.add(DetectedObject(video_id=right, timestamp=42, label="suitcase", confidence=0.8))
    db_session.add(AudioTranscript(video_id=left, start_time=12, end_time=16, text="left speech only"))
    db_session.add(AudioTranscript(video_id=right, start_time=40, end_time=44, text="right speech only"))
    db_session.commit()
    response = client.post(
        "/review/compare",
        headers=headers,
        json={
            "clips": [
                {"video_id": left, "timestamp": 14, "score": 0.42},
                {"video_id": right, "timestamp": 42, "score": 0.17},
            ]
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["identity_inference"] is False
    assert len(body["clips"]) == 2
    assert body["left"]["start"] == 9
    assert body["left"]["end"] == 19
    assert body["left"]["clip_url"].startswith(f"/videos/{left}/clip")
    assert body["right"]["clip_url"].startswith(f"/videos/{right}/clip")
    assert "uploads" not in response.text
    assert "\\" not in body["left"]["clip_url"]
    assert body["left"]["objects"] == ["person"]
    assert body["right"]["objects"] == ["suitcase"]
    assert body["left"]["transcript_snippet"] == "left speech only"
    assert "left speech" not in (body["right"]["transcript_snippet"] or "")
    actions = {row.action for row in db_session.query(AuditLog).filter(AuditLog.username == "pair-viewer").all()}
    assert "clip_comparison_started" in actions
    assert "comparison_session" in actions


def test_frontend_save_and_compare_contract():
    page = Path("static/index.html").read_text(encoding="utf-8")
    assert 'id="btnCompareClips"' in page
    assert "SAVE SEARCH" in page
    assert "COMPARE TWO CLIPS" in page
    assert 'id="saveSearchModal"' in page
    assert "NOTHING TO SAVE" in page
    assert "Select for comparison" in page
    assert "1 OF 2 CLIPS SELECTED" in page
    assert "2 OF 2 CLIPS SELECTED" in page
    assert "clearCompareSelection" in page
    assert "SAVING..." in page
    assert "PREPARING CLIPS..." in page
    assert "loadClipBlob" in page
    assert "revokeObjectURL" in page
    assert "runSavedSearch" in page
    assert 'type="button"' in page
