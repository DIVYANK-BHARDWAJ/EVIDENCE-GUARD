"""Offline tests for the pluggable re-rank module (core.reranker).

Everything here runs without network, DB, or model downloads. The Anthropic
backend is only exercised for its no-API-key failure path.
"""
from typing import Any, Dict, List

import pytest

from core.reranker import (
    AnthropicBackend,
    LocalHeuristicBackend,
    RerankerBackend,
    RerankerError,
    get_reranker,
    rerank,
)


class FakeBackend(RerankerBackend):
    """Deterministic backend that returns preset scores by candidate id.

    Scores are looked up from ``candidate["id"]`` so tests can assert exact
    ordering without any real scoring logic.
    """

    def __init__(self, scores_by_id: Dict[Any, float]) -> None:
        self.scores_by_id = scores_by_id
        self.calls = 0

    def score(self, query: str, candidates: List[Dict[str, Any]]) -> List[float]:
        self.calls += 1
        return [self.scores_by_id[c["id"]] for c in candidates]


def _cands() -> List[Dict[str, Any]]:
    return [{"id": "a"}, {"id": "b"}, {"id": "c"}]


# --------------------------------------------------------------------------
# rerank() with an injected backend
# --------------------------------------------------------------------------

def test_rerank_orders_by_score_desc():
    backend = FakeBackend({"a": 0.1, "b": 0.9, "c": 0.5})
    result = rerank("q", _cands(), backend=backend)
    assert [c["id"] for c in result] == ["b", "c", "a"]


def test_rerank_attaches_rerank_score():
    backend = FakeBackend({"a": 0.1, "b": 0.9, "c": 0.5})
    result = rerank("q", _cands(), backend=backend)
    assert result[0]["rerank_score"] == 0.9
    assert {c["id"]: c["rerank_score"] for c in result} == {"a": 0.1, "b": 0.9, "c": 0.5}


def test_rerank_truncates_to_top_k():
    backend = FakeBackend({"a": 0.1, "b": 0.9, "c": 0.5})
    result = rerank("q", _cands(), backend=backend, top_k=2)
    assert [c["id"] for c in result] == ["b", "c"]


def test_rerank_stable_on_ties():
    # Equal scores must preserve the original retrieval order.
    backend = FakeBackend({"a": 0.5, "b": 0.5, "c": 0.5})
    result = rerank("q", _cands(), backend=backend)
    assert [c["id"] for c in result] == ["a", "b", "c"]


def test_rerank_does_not_reorder_input_list_in_place():
    backend = FakeBackend({"a": 0.1, "b": 0.9, "c": 0.5})
    original = _cands()
    rerank("q", original, backend=backend)
    assert [c["id"] for c in original] == ["a", "b", "c"]


def test_rerank_empty_returns_empty():
    backend = FakeBackend({})
    assert rerank("q", [], backend=backend) == []
    assert backend.calls == 0


# --------------------------------------------------------------------------
# rerank() disabled passthrough (backend resolves to None)
# --------------------------------------------------------------------------

def test_rerank_disabled_passthrough(monkeypatch):
    monkeypatch.delenv("RERANK_BACKEND", raising=False)
    cands = _cands()
    result = rerank("q", cands)
    assert [c["id"] for c in result] == ["a", "b", "c"]
    assert result is not cands  # returns a new list


def test_rerank_disabled_passthrough_truncates(monkeypatch):
    monkeypatch.delenv("RERANK_BACKEND", raising=False)
    result = rerank("q", _cands(), top_k=2)
    assert [c["id"] for c in result] == ["a", "b"]


# --------------------------------------------------------------------------
# LocalHeuristicBackend
# --------------------------------------------------------------------------

def test_local_backend_ranks_more_relevant_first():
    backend = LocalHeuristicBackend()
    candidates = [
        {"id": "irrelevant", "context": "an empty parking lot at night"},
        {"id": "relevant", "context": "a red truck driving through the gate"},
    ]
    result = rerank("red truck at the gate", candidates, backend=backend)
    assert result[0]["id"] == "relevant"
    assert result[0]["rerank_score"] > result[1]["rerank_score"]


def test_local_backend_uses_fallback_fields_without_context():
    backend = LocalHeuristicBackend()
    candidates = [
        {"id": "a", "camera_id": "lobby", "object_label": "person", "path": "/clips/lobby_person.jpg"},
        {"id": "b", "camera_id": "gate", "object_label": "truck", "path": "/clips/gate_truck.jpg"},
    ]
    scores = backend.score("person in the lobby", candidates)
    assert scores[0] > scores[1]


def test_local_backend_rrf_score_breaks_ties():
    backend = LocalHeuristicBackend()
    # Neither candidate shares tokens with the query, so lexical overlap is 0
    # for both; the higher rrf_score must then win.
    candidates = [
        {"id": "low", "context": "zzz", "rrf_score": 0.01},
        {"id": "high", "context": "zzz", "rrf_score": 0.99},
    ]
    result = rerank("completely different query", candidates, backend=backend)
    assert result[0]["id"] == "high"


# --------------------------------------------------------------------------
# get_reranker() factory
# --------------------------------------------------------------------------

def test_get_reranker_none_variants(monkeypatch):
    monkeypatch.delenv("RERANK_BACKEND", raising=False)
    assert get_reranker(None) is None
    assert get_reranker("none") is None
    assert get_reranker("") is None
    assert get_reranker("NONE") is None


def test_get_reranker_local():
    assert isinstance(get_reranker("local"), LocalHeuristicBackend)


def test_get_reranker_unknown_raises():
    with pytest.raises(ValueError):
        get_reranker("bogus")


def test_get_reranker_respects_env(monkeypatch):
    monkeypatch.setenv("RERANK_BACKEND", "local")
    assert isinstance(get_reranker(), LocalHeuristicBackend)


def test_get_reranker_env_none_disables(monkeypatch):
    monkeypatch.setenv("RERANK_BACKEND", "none")
    assert get_reranker() is None


def test_get_reranker_explicit_arg_overrides_env(monkeypatch):
    monkeypatch.setenv("RERANK_BACKEND", "anthropic")  # would need a key
    # Explicit "local" must win over the env var, so no key is required.
    assert isinstance(get_reranker("local"), LocalHeuristicBackend)


# --------------------------------------------------------------------------
# AnthropicBackend — offline failure path only (never calls the API)
# --------------------------------------------------------------------------

def test_anthropic_backend_missing_key_raises(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RerankerError):
        AnthropicBackend()


def test_get_reranker_anthropic_missing_key_raises(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RerankerError):
        get_reranker("anthropic")
