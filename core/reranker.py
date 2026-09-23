"""Pluggable LLM re-rank / critique module for video-segment search.

After hybrid retrieval (see core.search.search_segments) returns a fused,
RRF-ordered list of candidate clips, an optional re-rank stage scores each
candidate against the original query and reorders them — mirroring NVIDIA
VSS's "Search agent" pattern where an LLM verifies candidates post-retrieval.

Backends are pluggable:
  - LocalHeuristicBackend: offline, deterministic lexical overlap. No deps.
  - AnthropicBackend: delegates scoring to a small fast Claude model.

The backend is selected via get_reranker() (explicit name or RERANK_BACKEND
env var), and re-ranking is applied through the public rerank() helper.
Re-ranking is disabled by default (returns candidates unchanged) so callers
opt in explicitly.
"""
from __future__ import annotations

import json
import os
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

# Model id for the Anthropic backend: a small, fast model suits per-candidate
# relevance scoring where latency matters more than deep reasoning.
_ANTHROPIC_MODEL = "claude-haiku-4-5-20251001"

_TOKEN_RE = re.compile(r"[a-z0-9]+")


class RerankerError(Exception):
    """Raised when a re-rank backend fails (missing key/SDK, API or parse error)."""


class RerankerBackend(ABC):
    """Interface for a re-rank backend.

    Implementations score each candidate for relevance to the query, returning
    one float per candidate (higher = more relevant) in the input order.
    """

    @abstractmethod
    def score(self, query: str, candidates: List[Dict[str, Any]]) -> List[float]:
        """Return one relevance score per candidate, aligned to input order."""
        raise NotImplementedError


def _tokenize(text: str) -> List[str]:
    """Lowercase and split text into alphanumeric tokens."""
    return _TOKEN_RE.findall(text.lower())


def _candidate_text(candidate: Dict[str, Any]) -> str:
    """Build a text representation of a candidate for lexical scoring.

    Prefers an explicit ``candidate["context"]`` string; otherwise joins the
    available descriptive fields (camera_id, object label(s), path basename,
    and any transcript/caption text).
    """
    context = candidate.get("context")
    if isinstance(context, str) and context.strip():
        return context

    parts: List[str] = []

    camera_id = candidate.get("camera_id")
    if camera_id:
        parts.append(str(camera_id))

    # Object labels may appear under a few keys, singular or plural.
    for key in ("object_label", "object_labels", "labels"):
        value = candidate.get(key)
        if not value:
            continue
        if isinstance(value, (list, tuple)):
            parts.extend(str(v) for v in value if v)
        else:
            parts.append(str(value))

    path = candidate.get("path")
    if path:
        parts.append(os.path.basename(str(path)))

    for key in ("transcript", "caption", "text"):
        value = candidate.get(key)
        if value:
            parts.append(str(value))

    return " ".join(parts)


class LocalHeuristicBackend(RerankerBackend):
    """Offline, deterministic backend scoring by query/candidate token overlap.

    Uses a Jaccard-style lexical overlap between the query terms and a text
    representation of each candidate. The candidate's prior RRF score
    (``candidate["rrf_score"]``) is folded in as a small tie-breaker so the
    base retrieval ordering is preserved when lexical signals are equal.
    """

    # Prior RRF scores are weighted low so lexical relevance dominates but the
    # base ordering still breaks ties deterministically.
    _RRF_TIE_WEIGHT = 1e-3

    def score(self, query: str, candidates: List[Dict[str, Any]]) -> List[float]:
        """Score each candidate by Jaccard token overlap plus an RRF tie-break."""
        query_tokens = set(_tokenize(query))
        scores: List[float] = []
        for candidate in candidates:
            cand_tokens = set(_tokenize(_candidate_text(candidate)))
            if query_tokens and cand_tokens:
                overlap = len(query_tokens & cand_tokens)
                union = len(query_tokens | cand_tokens)
                jaccard = overlap / union if union else 0.0
            else:
                jaccard = 0.0

            prior = candidate.get("rrf_score")
            tie = float(prior) * self._RRF_TIE_WEIGHT if isinstance(prior, (int, float)) else 0.0
            scores.append(jaccard + tie)
        return scores


class AnthropicBackend(RerankerBackend):
    """Backend that delegates relevance scoring to a small fast Claude model.

    Requires the ``anthropic`` SDK and an ``ANTHROPIC_API_KEY`` env var. Sends
    the query plus a compact list of candidate descriptions and asks the model
    to return a 0-1 relevance score per candidate as JSON. The ``anthropic``
    package is imported lazily so this module imports fine without the SDK.
    Any failure (missing key/SDK, API error, bad JSON) raises RerankerError.
    """

    def __init__(self, *, model: str = _ANTHROPIC_MODEL) -> None:
        self.model = model
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RerankerError(
                "ANTHROPIC_API_KEY is not set; cannot use the Anthropic re-rank backend"
            )
        try:
            import anthropic  # lazy: keeps module importable without the SDK
        except ImportError as exc:
            raise RerankerError(
                "The 'anthropic' package is required for AnthropicBackend"
            ) from exc
        self._client = anthropic.Anthropic(api_key=api_key)

    def score(self, query: str, candidates: List[Dict[str, Any]]) -> List[float]:
        """Ask the model for a 0-1 relevance score per candidate (input order)."""
        if not candidates:
            return []

        descriptions = [
            {"index": i, "description": _candidate_text(c)}
            for i, c in enumerate(candidates)
        ]
        prompt = (
            "You are re-ranking video-clip search results. Given a search query "
            "and a list of candidate clips, rate how relevant each clip is to the "
            "query on a scale from 0.0 (irrelevant) to 1.0 (highly relevant).\n\n"
            f"Query: {query}\n\n"
            f"Candidates (JSON): {json.dumps(descriptions)}\n\n"
            "Respond with ONLY a JSON array of objects, one per candidate, in the "
            'same order, each like {"index": <int>, "score": <float 0-1>}. '
            "No prose, no code fences."
        )

        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=1024,
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(
                block.text for block in response.content if getattr(block, "type", None) == "text"
            )
            parsed = json.loads(text)
            by_index = {int(item["index"]): float(item["score"]) for item in parsed}
        except RerankerError:
            raise
        except Exception as exc:  # API failure, bad JSON, unexpected shape
            raise RerankerError(f"Anthropic re-rank scoring failed: {exc}") from exc

        # Preserve input order; default missing indices to 0.0.
        return [by_index.get(i, 0.0) for i in range(len(candidates))]


def get_reranker(name: Optional[str] = None) -> Optional[RerankerBackend]:
    """Resolve a re-rank backend by name (or the RERANK_BACKEND env var).

    Resolution order: explicit ``name`` arg, else ``RERANK_BACKEND`` env var.
    Recognized values (case-insensitive): "none"/None/"" disables re-ranking
    (returns None), "local" -> LocalHeuristicBackend, "anthropic" ->
    AnthropicBackend. Any other value raises ValueError.
    """
    resolved = name if name is not None else os.environ.get("RERANK_BACKEND")
    key = (resolved or "").strip().lower()

    if key in ("", "none"):
        return None
    if key == "local":
        return LocalHeuristicBackend()
    if key == "anthropic":
        return AnthropicBackend()
    raise ValueError(f"Unknown rerank backend: {resolved!r}")


def rerank(
    query: str,
    candidates: List[Dict[str, Any]],
    *,
    top_k: Optional[int] = None,
    backend: Optional[RerankerBackend] = None,
) -> List[Dict[str, Any]]:
    """Re-rank retrieval candidates against the query using a backend.

    If ``backend`` is None it is resolved via get_reranker(); if that is still
    None (re-ranking disabled), the candidates are returned unchanged (only
    truncated to ``top_k`` when given). Otherwise each candidate is scored, the
    score is attached as ``candidate["rerank_score"]``, and a new list sorted by
    score descending (stable) is returned, truncated to ``top_k`` if given.

    The input list is not reordered in place; a new list is returned. Empty
    input yields an empty list.
    """
    if not candidates:
        return []

    if backend is None:
        backend = get_reranker()

    if backend is None:
        # Re-ranking disabled: preserve order, optionally truncate.
        return candidates[:top_k] if top_k is not None else list(candidates)

    scores = backend.score(query, candidates)
    for candidate, s in zip(candidates, scores):
        candidate["rerank_score"] = s

    # Stable sort by score descending; ties keep original retrieval order.
    ordered = sorted(candidates, key=lambda c: c.get("rerank_score", 0.0), reverse=True)
    return ordered[:top_k] if top_k is not None else ordered
