import math

import pytest
import torch
from qdrant_client.models import Distance, PointStruct, VectorParams

import api.main as main_mod
from common.models import DetectedObject

VECTOR_SIZE = 512
UNIT = 1.0 / math.sqrt(VECTOR_SIZE)


class FakeInputs(dict):
    def to(self, device):
        return self


class FakeProcessor:
    def __call__(self, text, return_tensors=None, padding=None):
        return FakeInputs()


class FakeModel:
    def get_text_features(self, **inputs):
        return torch.ones(1, VECTOR_SIZE)


@pytest.fixture
def fake_clip(monkeypatch):
    # /search embeds via core.embedding now; patch there and in core.search so no CLIP weights load.
    import core.embedding as embedding_mod
    import core.search as search_mod
    monkeypatch.setattr(embedding_mod, "embed_query_text", lambda text: [UNIT] * VECTOR_SIZE)
    monkeypatch.setattr(search_mod, "embed_query_text", lambda text: [UNIT] * VECTOR_SIZE)
    # /events/track still embeds via the api.main globals directly.
    monkeypatch.setattr(main_mod, "model", FakeModel())
    monkeypatch.setattr(main_mod, "processor", FakeProcessor())


def seed_points(qdrant, points, db=None):
    """points: list of (id, payload) — all share the same unit vector so every
    point matches the fake query embedding equally."""
    qdrant.create_collection(
        collection_name="video_frames",
        vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
    )
    qdrant.upsert(
        collection_name="video_frames",
        points=[
            PointStruct(id=pid, vector=[UNIT] * VECTOR_SIZE, payload=payload)
            for pid, payload in points
        ],
    )
    if db is not None:
        from common.models import Video
        unique_vids = set()
        for pid, payload in points:
            vid = payload.get("video_id")
            if vid:
                unique_vids.add(vid)
        for vid in unique_vids:
            existing = db.query(Video).filter(Video.id == vid).first()
            if not existing:
                db.add(Video(id=vid, filename=f"{vid}.mp4", status="indexed"))
        db.commit()


def test_search_inline_camera_filter(client, auth_headers, db_session, mock_qdrant, fake_clip):
    seed_points(mock_qdrant, [
        (1, {"video_id": "v1", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"}),
        (2, {"video_id": "v2", "timestamp": 20.0, "camera_id": "gate-2", "path": "b.jpg"}),
    ], db=db_session)

    response = client.get("/search?q=person camera:gate-1", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["parsed_text"] == "person"
    assert body["filters"]["camera_id"] == "gate-1"
    assert [r["video_id"] for r in body["results"]] == ["v1"]
    assert body["results"][0]["clip_url"] == "/videos/v1/clip?start=5.0&end=15.0"


def test_search_explicit_camera_param_wins_over_inline(client, auth_headers, db_session, mock_qdrant, fake_clip):
    seed_points(mock_qdrant, [
        (1, {"video_id": "v1", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"}),
        (2, {"video_id": "v2", "timestamp": 20.0, "camera_id": "gate-2", "path": "b.jpg"}),
    ], db=db_session)

    response = client.get("/search?q=person camera:gate-1&camera_id=gate-2", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["filters"]["camera_id"] == "gate-2"
    assert [r["video_id"] for r in body["results"]] == ["v2"]


def test_search_time_range_filter(client, auth_headers, db_session, mock_qdrant, fake_clip):
    seed_points(mock_qdrant, [
        (1, {"video_id": "v1", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"}),
        (2, {"video_id": "v1", "timestamp": 100.0, "camera_id": "gate-1", "path": "b.jpg"}),
    ], db=db_session)

    response = client.get("/search?q=person after:50", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["filters"]["start_ts"] == 50.0
    assert [r["timestamp"] for r in body["results"]] == [100.0]


def test_search_object_filter_prunes_hits_without_nearby_detection(
    client, auth_headers, db_session, mock_qdrant, fake_clip
):
    seed_points(mock_qdrant, [
        (1, {"video_id": "v-with-person", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"}),
        (2, {"video_id": "v-empty", "timestamp": 50.0, "camera_id": "gate-1", "path": "b.jpg"}),
    ], db=db_session)
    # Detection within +/-2s of the first hit only
    db_session.add(DetectedObject(video_id="v-with-person", timestamp=11.0, label="person", confidence=0.9))
    db_session.commit()

    response = client.get("/search?q=person object:person", headers=auth_headers)
    assert response.status_code == 200
    assert [r["video_id"] for r in response.json()["results"]] == ["v-with-person"]


def test_search_empty_results(client, auth_headers, db_session, mock_qdrant, fake_clip):
    seed_points(mock_qdrant, [
        (1, {"video_id": "v1", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"}),
    ], db=db_session)
    response = client.get("/search?q=person camera:no-such-camera", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["results"] == []


def test_search_model_unavailable_503(client, auth_headers, mock_qdrant, monkeypatch):
    import core.embedding as embedding_mod

    def boom(text):
        raise RuntimeError("Embedding model unavailable: no network")

    monkeypatch.setattr(embedding_mod, "embed_query_text", boom)
    response = client.get("/search?q=person", headers=auth_headers)
    assert response.status_code == 503


def test_search_qdrant_unavailable_503(client, auth_headers, mock_qdrant, fake_clip, monkeypatch):
    def broken_query_points(*args, **kwargs):
        raise ConnectionError("qdrant is down")

    monkeypatch.setattr(mock_qdrant, "query_points", broken_query_points)
    response = client.get("/search?q=person", headers=auth_headers)
    assert response.status_code == 503
    assert "Vector search failed" in response.json()["detail"]


def test_search_unauthorized_401(client):
    response = client.get("/search?q=person")
    assert response.status_code == 401


def test_viewer_can_search(client, db_session, mock_qdrant, fake_clip):
    from api.auth import create_access_token, hash_password
    from common.models import User
    db_session.add(User(username="viewer-search", hashed_password=hash_password("p"), role="viewer"))
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token('viewer-search', 'viewer')}"}
    seed_points(mock_qdrant, [
        (1, {"video_id": "v1", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"}),
    ], db=db_session)
    response = client.get("/search?q=person", headers=headers)
    assert response.status_code == 200


def test_search_object_label_param_is_case_insensitive(
    client, auth_headers, db_session, mock_qdrant, fake_clip
):
    seed_points(mock_qdrant, [
        (1, {"video_id": "v-person", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"}),
    ], db=db_session)
    db_session.add(DetectedObject(video_id="v-person", timestamp=10.0, label="person", confidence=0.9))
    db_session.commit()

    # Explicit param with different case must still match lowercase-stored labels.
    response = client.get("/search?q=someone&object_label=PERSON", headers=auth_headers)
    assert response.status_code == 200
    assert [r["video_id"] for r in response.json()["results"]] == ["v-person"]


def test_search_local_rerank_returns_scored_results(client, auth_headers, db_session, mock_qdrant, fake_clip):
    # The local (offline, no-key) re-rank backend must run end-to-end through
    # /search and annotate each result with a rerank_score, still returning 200.
    seed_points(mock_qdrant, [
        (1, {"video_id": "v1", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"}),
        (2, {"video_id": "v2", "timestamp": 20.0, "camera_id": "gate-2", "path": "b.jpg"}),
    ], db=db_session)
    response = client.get("/search?q=person&rerank=local", headers=auth_headers)
    assert response.status_code == 200
    results = response.json()["results"]
    assert results, "expected at least one result"
    assert all("rerank_score" in r for r in results)


def test_search_skips_vectors_for_deleted_videos(client, auth_headers, db_session, mock_qdrant, fake_clip):
    seed_points(mock_qdrant, [
        (1, {"video_id": "live-video", "timestamp": 4.0, "camera_id": "cam-1", "path": "live.jpg"}),
    ], db=db_session)
    mock_qdrant.upsert(
        collection_name="video_frames",
        points=[PointStruct(id=99, vector=[UNIT] * VECTOR_SIZE, payload={"video_id": "deleted-video", "timestamp": 1.0, "camera_id": "old"})],
    )
    response = client.get("/search?q=person&limit=1", headers=auth_headers)
    assert response.status_code == 200
    assert [row["video_id"] for row in response.json()["results"]] == ["live-video"]


def test_search_rerank_none_is_noop(client, auth_headers, db_session, mock_qdrant, fake_clip):
    # rerank=none must behave exactly like the default (no rerank_score attached).
    seed_points(mock_qdrant, [
        (1, {"video_id": "v1", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"}),
    ], db=db_session)
    response = client.get("/search?q=person&rerank=none", headers=auth_headers)
    assert response.status_code == 200
    results = response.json()["results"]
    assert results and all("rerank_score" not in r for r in results)
