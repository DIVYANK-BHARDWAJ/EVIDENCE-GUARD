import pytest

from common.models import AudioTranscript, DetectedObject, Video
from core.summarizer import (
    AnthropicBackend,
    LocalTemplateBackend,
    SummarizerError,
    build_chunk_captions,
    get_summarizer,
    summarize_video,
)


def _seed(db):
    db.add_all([
        AudioTranscript(video_id="v1", start_time=2.0, end_time=5.0, text="hello there"),
        AudioTranscript(video_id="v1", start_time=35.0, end_time=38.0, text="a car pulled up"),
        DetectedObject(video_id="v1", timestamp=3.0, label="person", confidence=0.9),
        DetectedObject(video_id="v1", timestamp=4.0, label="person", confidence=0.8),
        DetectedObject(video_id="v1", timestamp=36.0, label="car", confidence=0.95),
        # noise for a different video
        DetectedObject(video_id="other", timestamp=1.0, label="dog", confidence=0.7),
    ])
    db.commit()


def test_build_chunk_captions_groups_by_window(db_session):
    _seed(db_session)
    chunks = build_chunk_captions("v1", db=db_session, chunk_seconds=30.0)

    # Two windows have activity (0-30 and 30-60); no empty chunks emitted.
    assert [c["start"] for c in chunks] == [0.0, 30.0]

    first = chunks[0]
    assert first["transcript"] == "hello there"
    assert {"label": "person", "count": 2} in first["objects"]
    assert first["moments"] == [
        {"time": 3.0, "labels": [{"label": "person", "count": 1}]},
        {"time": 4.0, "labels": [{"label": "person", "count": 1}]},
    ]

    second = chunks[1]
    assert second["transcript"] == "a car pulled up"
    assert second["objects"] == [{"label": "car", "count": 1}]


def test_build_chunk_captions_empty_video(db_session):
    assert build_chunk_captions("nope", db=db_session) == []


def test_local_backend_is_deterministic_and_mentions_activity(db_session):
    _seed(db_session)
    chunks = build_chunk_captions("v1", db=db_session)
    out = LocalTemplateBackend().summarize("v1", chunks)

    assert "person" in out and "car" in out
    assert "When it was detected:" in out
    assert "0:03 — person" in out
    assert "0:36 — car" in out
    # Deterministic: same input -> identical output.
    assert out == LocalTemplateBackend().summarize("v1", chunks)


def test_local_backend_empty_chunks():
    assert "No indexed activity" in LocalTemplateBackend().summarize("v1", [])


def test_get_summarizer_factory(monkeypatch):
    monkeypatch.delenv("SUMMARIZE_BACKEND", raising=False)
    assert isinstance(get_summarizer(), LocalTemplateBackend)
    assert isinstance(get_summarizer("local"), LocalTemplateBackend)
    assert isinstance(get_summarizer("none"), LocalTemplateBackend)
    with pytest.raises(ValueError):
        get_summarizer("does-not-exist")


def test_get_summarizer_respects_env(monkeypatch):
    monkeypatch.setenv("SUMMARIZE_BACKEND", "local")
    assert isinstance(get_summarizer(), LocalTemplateBackend)


def test_anthropic_backend_missing_key_raises(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(SummarizerError):
        AnthropicBackend()


def test_summarize_video_end_to_end(db_session):
    _seed(db_session)
    result = summarize_video("v1", db=db_session, chunk_seconds=30.0, backend="local")

    assert result["video_id"] == "v1"
    assert result["backend"] == "local"
    assert len(result["chunks"]) == 2
    assert "When it was detected:" in result["summary"]
    assert "0:03 — person" in result["summary"]
    assert "At 0:03, a person is in view." in result["summary"]
    assert "a car appears" in result["summary"]
    assert "walking" not in result["summary"].lower()
    person = next(track for track in result["tracks"] if track["label"] == "person")
    assert person["spans"] == [{"start": 3.0, "end": 4.0}]


# --- HTTP endpoint ---

VALID_ID = "12345678-1234-1234-1234-123456789abc"


def test_summarize_endpoint_returns_summary(client, auth_headers, db_session):
    db_session.add_all([
        Video(id=VALID_ID, filename="summary-test.mp4", camera_id="cam-1", status="ready"),
        AudioTranscript(video_id=VALID_ID, start_time=1.0, end_time=3.0, text="unit under test"),
        DetectedObject(video_id=VALID_ID, timestamp=2.0, label="person", confidence=0.9),
    ])
    db_session.commit()

    response = client.get(f"/videos/{VALID_ID}/summarize?backend=local", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["backend"] == "local"
    assert "person" in body["summary"]


def test_summarize_endpoint_rejects_bad_id(client, auth_headers):
    response = client.get("/videos/..%2F..%2Fetc/summarize", headers=auth_headers)
    assert response.status_code in (400, 404)


def test_summarize_endpoint_requires_auth(client):
    response = client.get(f"/videos/{VALID_ID}/summarize")
    assert response.status_code == 401


# --- MCP tool backing fn ---

def test_mcp_run_summarize_delegates(monkeypatch):
    import mcp_server.server as server

    captured = {}

    def fake_summarize(video_id, *, db, chunk_seconds, backend):
        captured.update(video_id=video_id, chunk_seconds=chunk_seconds, backend=backend)
        return {"video_id": video_id, "summary": "ok", "backend": "local", "chunks": []}

    closed = {"n": 0}

    class FakeSession:
        def close(self):
            closed["n"] += 1

    monkeypatch.setattr(server, "SessionLocal", lambda: FakeSession())
    import core.summarizer as summarizer_module
    monkeypatch.setattr(summarizer_module, "summarize_video", fake_summarize)

    out = server.run_summarize("v1", chunk_seconds=15.0, backend="local")
    assert out["summary"] == "ok"
    assert captured == {"video_id": "v1", "chunk_seconds": 15.0, "backend": "local"}
    assert closed["n"] == 1  # session always closed
