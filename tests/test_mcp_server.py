"""Tests for the video-search MCP server.

Fully offline: no real CLIP model, Postgres, or Qdrant is touched. The search
tool's backing function (``run_search``) is exercised with the DB/qdrant
accessors and ``core.search.search_segments`` monkeypatched, so we assert the
delegation contract and that the DB session is always closed.
"""
import asyncio

import pytest

# Skip cleanly if the MCP SDK isn't installed in this environment.
mcp = pytest.importorskip("mcp")

from mcp_server import server as mcp_server


def _list_tool_names(fastmcp) -> list[str]:
    """Return the registered tool names from a FastMCP instance."""
    tools = asyncio.run(fastmcp.list_tools())
    return [t.name for t in tools]


def test_build_server_registers_expected_tools():
    """build_server() constructs and exposes the expected tool names."""
    fastmcp = mcp_server.build_server()
    assert fastmcp.name == "video-search"

    names = _list_tool_names(fastmcp)
    assert "search_videos" in names
    assert "list_cameras" in names


def test_run_search_delegates_and_closes_session(monkeypatch):
    """run_search delegates to core.search.search_segments and closes the DB session."""
    closed = {"value": False}

    class FakeSession:
        def close(self):
            closed["value"] = True

    fake_session = FakeSession()
    fake_qdrant = object()

    monkeypatch.setattr(mcp_server, "SessionLocal", lambda: fake_session)
    monkeypatch.setattr(mcp_server, "get_qdrant_client", lambda: fake_qdrant)

    captured = {}

    def fake_search_segments(query, *, qdrant, db, camera_id, start_ts, end_ts, object_label, limit):
        captured.update(
            query=query,
            qdrant=qdrant,
            db=db,
            camera_id=camera_id,
            start_ts=start_ts,
            end_ts=end_ts,
            object_label=object_label,
            limit=limit,
        )
        return {"query": query, "parsed_text": query, "filters": {}, "results": []}

    # Patch the function on the module core.search imports from, so run_search's
    # `from core import search` picks up the fake.
    import core.search as core_search
    monkeypatch.setattr(core_search, "search_segments", fake_search_segments)

    result = mcp_server.run_search(
        "person at door",
        camera_id="front",
        start_ts=10.0,
        end_ts=20.0,
        object_label="person",
        limit=3,
    )

    # Delegation contract: same query + filters forwarded, same accessor objects used.
    assert captured["query"] == "person at door"
    assert captured["qdrant"] is fake_qdrant
    assert captured["db"] is fake_session
    assert captured["camera_id"] == "front"
    assert captured["start_ts"] == 10.0
    assert captured["end_ts"] == 20.0
    assert captured["object_label"] == "person"
    assert captured["limit"] == 3

    # Returns the response dict unchanged.
    assert result == {"query": "person at door", "parsed_text": "person at door", "filters": {}, "results": []}

    # Session always closed.
    assert closed["value"] is True


def test_run_search_closes_session_on_error(monkeypatch):
    """run_search closes the DB session even when the search raises."""
    closed = {"value": False}

    class FakeSession:
        def close(self):
            closed["value"] = True

    monkeypatch.setattr(mcp_server, "SessionLocal", lambda: FakeSession())
    monkeypatch.setattr(mcp_server, "get_qdrant_client", lambda: object())

    import core.search as core_search

    def boom(*args, **kwargs):
        raise RuntimeError("embedding model unavailable")

    monkeypatch.setattr(core_search, "search_segments", boom)

    with pytest.raises(RuntimeError, match="embedding model unavailable"):
        mcp_server.run_search("anything")

    assert closed["value"] is True


def test_run_list_cameras_returns_sorted_distinct(monkeypatch):
    """run_list_cameras returns sorted distinct camera ids and closes the session."""
    closed = {"value": False}

    class FakeQuery:
        def filter(self, *a, **k):
            return self

        def distinct(self):
            return self

        def all(self):
            # Distinct is applied by SQL; model post-DISTINCT rows here.
            return [("front",), ("back",)]

    class FakeSession:
        def query(self, *a, **k):
            return FakeQuery()

        def close(self):
            closed["value"] = True

    monkeypatch.setattr(mcp_server, "SessionLocal", lambda: FakeSession())

    cameras = mcp_server.run_list_cameras()
    assert cameras == ["back", "front"]
    assert closed["value"] is True
