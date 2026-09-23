"""Long-form video summarization.

The CPU-first analog of NVIDIA VSS's summarization pipeline
(chunk -> dense captions -> LLM caption aggregation -> final summary). VSS
samples frames and runs a VLM to produce dense per-chunk captions; this MVP has
no VLM, so it synthesizes chunk "captions" from the signals it already indexes
per timestamp — Whisper transcripts and YOLO detections — then aggregates them
into a narrative summary via a pluggable backend.

Backends mirror core.reranker: a deterministic offline `local` template
(default, fully on-prem) and an optional `anthropic` LLM backend gated on
ANTHROPIC_API_KEY. Select via the `backend` arg or the SUMMARIZE_BACKEND env var.
"""
import os
from abc import ABC, abstractmethod
from collections import Counter
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from common.models import AudioTranscript, DetectedObject

DEFAULT_CHUNK_SECONDS = 30.0
# Model used by the optional LLM backend; matches core.reranker for consistency.
_ANTHROPIC_MODEL = "claude-haiku-4-5-20251001"


class SummarizerError(Exception):
    """Raised when a summarizer backend cannot produce a summary."""


def _fmt_ts(seconds: float) -> str:
    """Format seconds as M:SS (or H:MM:SS past an hour)."""
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def build_chunk_captions(
    video_id: str,
    *,
    db: Session,
    chunk_seconds: float = DEFAULT_CHUNK_SECONDS,
) -> List[Dict[str, Any]]:
    """Group a video's indexed signals into per-chunk "dense captions".

    Each caption is a dict: {start, end, objects: [{label, count}], transcript}.
    Chunks with no transcript and no detections are omitted so the summary
    focuses on where something actually happened.
    """
    transcripts = (
        db.query(AudioTranscript.start_time, AudioTranscript.end_time, AudioTranscript.text)
        .filter(AudioTranscript.video_id == video_id)
        .order_by(AudioTranscript.start_time)
        .all()
    )
    detections = (
        db.query(DetectedObject.timestamp, DetectedObject.label)
        .filter(DetectedObject.video_id == video_id)
        .order_by(DetectedObject.timestamp)
        .all()
    )

    duration = 0.0
    for t in transcripts:
        duration = max(duration, t.end_time or t.start_time or 0.0)
    for d in detections:
        duration = max(duration, d.timestamp or 0.0)

    if duration <= 0 and not transcripts and not detections:
        return []

    n_chunks = int(duration // chunk_seconds) + 1
    captions: List[Dict[str, Any]] = []
    for i in range(n_chunks):
        start = i * chunk_seconds
        end = start + chunk_seconds

        texts = [
            t.text.strip()
            for t in transcripts
            if t.text and start <= (t.start_time or 0.0) < end
        ]
        labels = Counter(
            d.label for d in detections if d.label and start <= (d.timestamp or 0.0) < end
        )
        if not texts and not labels:
            continue

        captions.append({
            "start": start,
            "end": end,
            "objects": [{"label": lbl, "count": c} for lbl, c in labels.most_common()],
            "transcript": " ".join(texts),
        })
    return captions


class SummarizerBackend(ABC):
    """Aggregates per-chunk captions into a narrative summary string."""

    name: str = "base"

    @abstractmethod
    def summarize(self, video_id: str, chunks: List[Dict[str, Any]]) -> str:
        ...


class LocalTemplateBackend(SummarizerBackend):
    """Deterministic, offline summary. No dependencies, no network.

    Produces an overview line, an aggregate object tally, and a per-segment
    timeline — the CPU analog of VSS's "Summary aggregation (LLM)" step.
    """

    name = "local"

    def summarize(self, video_id: str, chunks: List[Dict[str, Any]]) -> str:
        if not chunks:
            return f"No indexed activity found for video {video_id}."

        span = f"{_fmt_ts(chunks[0]['start'])}–{_fmt_ts(chunks[-1]['end'])}"
        totals: Counter = Counter()
        for ch in chunks:
            for obj in ch["objects"]:
                totals[obj["label"]] += obj["count"]

        lines = [
            f"Video {video_id} has activity across {len(chunks)} segment(s), spanning {span}.",
        ]
        if totals:
            tally = ", ".join(f"{lbl} ({c})" for lbl, c in totals.most_common())
            lines.append(f"Objects seen overall: {tally}.")
        lines.append("")
        lines.append("Timeline:")
        for ch in chunks:
            window = f"{_fmt_ts(ch['start'])}–{_fmt_ts(ch['end'])}"
            parts = []
            if ch["objects"]:
                parts.append(
                    "objects: " + ", ".join(f"{o['label']} x{o['count']}" for o in ch["objects"])
                )
            if ch["transcript"]:
                snippet = ch["transcript"]
                if len(snippet) > 200:
                    snippet = snippet[:197] + "..."
                parts.append(f'said: "{snippet}"')
            lines.append(f"  {window} — " + "; ".join(parts))
        return "\n".join(lines)


class AnthropicBackend(SummarizerBackend):
    """LLM caption-aggregation via Claude. Requires ANTHROPIC_API_KEY.

    Mirrors VSS's "Caption summarization / Summary aggregation (LLM)" step:
    the per-chunk captions are handed to the model to weave into a summary.
    """

    name = "anthropic"

    def __init__(self) -> None:
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise SummarizerError("ANTHROPIC_API_KEY is not set")
        try:
            import anthropic  # lazy: keeps the module importable without the SDK
        except ImportError as e:
            raise SummarizerError("anthropic SDK not installed") from e
        self._client = anthropic.Anthropic(api_key=api_key)

    def summarize(self, video_id: str, chunks: List[Dict[str, Any]]) -> str:
        if not chunks:
            return f"No indexed activity found for video {video_id}."

        caption_lines = []
        for ch in chunks:
            window = f"{_fmt_ts(ch['start'])}-{_fmt_ts(ch['end'])}"
            objs = ", ".join(f"{o['label']}({o['count']})" for o in ch["objects"]) or "none"
            txt = ch["transcript"] or ""
            caption_lines.append(f"[{window}] objects: {objs}. transcript: {txt}")
        prompt = (
            "You are summarizing surveillance footage from per-segment captions "
            "(objects detected + audio transcript). Write a concise factual "
            "summary: an overview sentence, then the notable events in time order. "
            "Do not invent details not present in the captions.\n\n"
            + "\n".join(caption_lines)
        )
        try:
            resp = self._client.messages.create(
                model=_ANTHROPIC_MODEL,
                max_tokens=600,
                messages=[{"role": "user", "content": prompt}],
            )
            return resp.content[0].text.strip()
        except Exception as e:  # network, auth, SDK shape changes
            raise SummarizerError(f"Anthropic summarization failed: {e}") from e


def get_summarizer(name: Optional[str] = None) -> SummarizerBackend:
    """Resolve a summarizer backend. Explicit `name` wins, else SUMMARIZE_BACKEND.

    Unlike the reranker there is no "disabled" state — a summary is always
    wanted — so None/""/"none"/"local" all resolve to the offline local backend.
    """
    resolved = (name if name is not None else os.getenv("SUMMARIZE_BACKEND")) or "local"
    resolved = resolved.lower()
    if resolved in ("none", "local"):
        return LocalTemplateBackend()
    if resolved == "anthropic":
        return AnthropicBackend()
    raise ValueError(f"Unknown summarize backend: {resolved!r}")


def summarize_video(
    video_id: str,
    *,
    db: Session,
    chunk_seconds: float = DEFAULT_CHUNK_SECONDS,
    backend: Optional[str] = None,
) -> Dict[str, Any]:
    """Summarize a video from its indexed transcripts and detections.

    Returns {video_id, chunk_seconds, backend, chunks, summary}. Raises
    SummarizerError if the selected backend fails.
    """
    chunks = build_chunk_captions(video_id, db=db, chunk_seconds=chunk_seconds)
    engine = get_summarizer(backend)
    summary = engine.summarize(video_id, chunks)
    return {
        "video_id": video_id,
        "chunk_seconds": chunk_seconds,
        "backend": engine.name,
        "chunks": chunks,
        "summary": summary,
    }
