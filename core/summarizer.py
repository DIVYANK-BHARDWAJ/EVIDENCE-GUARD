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
import json
from abc import ABC, abstractmethod
from collections import Counter
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from common.models import AudioTranscript, DetectedObject
from core.evidence import build_segments, timeline_lines, validate_summary
from core.frame_layout import attach_boxes
from core.pipeline_status import speech_explanation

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


def _iter_moments(chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    moments = [moment for ch in chunks for moment in (ch.get("moments") or [])]
    moments.sort(key=lambda moment: moment["time"])
    return moments


def _with_article(label: str) -> str:
    article = "an" if label[:1].lower() in "aeiou" else "a"
    return f"{article} {label}"


def _join_labels(labels: List[str]) -> str:
    named = [_with_article(label) for label in labels]
    if not named:
        return ""
    if len(named) == 1:
        return named[0]
    if len(named) == 2:
        return f"{named[0]} and {named[1]}"
    return ", ".join(named[:-1]) + f", and {named[-1]}"


def build_activity(chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Describe object arrivals and departures. No actions are inferred."""
    events: List[Dict[str, Any]] = []
    previous: set = set()
    for moment in _iter_moments(chunks):
        current = {item["label"] for item in moment["labels"] if item.get("label")}
        entered = sorted(current - previous)
        left = sorted(previous - current)
        stamp = _fmt_ts(moment["time"])
        if not previous and current:
            verb = "is" if len(current) == 1 else "are"
            text = f"At {stamp}, {_join_labels(sorted(current))} {verb} in view."
        elif entered or left:
            parts = []
            if entered:
                verb = "appears" if len(entered) == 1 else "appear"
                parts.append(f"{_join_labels(entered)} {verb}")
            if left:
                verb = "is" if len(left) == 1 else "are"
                parts.append(f"{_join_labels(left)} {verb} no longer in the sampled frame")
            text = f"At {stamp}, " + ", and ".join(parts) + "."
        else:
            previous = current
            continue
        events.append({"time": moment["time"], "text": text})
        previous = current
    return events


def build_tracks(chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Collapse repeated frame hits into visible time spans for each label."""
    times: Dict[str, List[float]] = {}
    for moment in _iter_moments(chunks):
        for item in moment["labels"]:
            if item.get("label"):
                times.setdefault(item["label"], []).append(float(moment["time"]))
    tracks = []
    for label, stamps in times.items():
        ordered = sorted(set(stamps))
        spans = []
        start = previous = ordered[0]
        for stamp in ordered[1:]:
            if stamp - previous <= 1.5:
                previous = stamp
                continue
            spans.append({"start": start, "end": previous})
            start = previous = stamp
        spans.append({"start": start, "end": previous})
        tracks.append({"label": label, "frames": len(ordered), "spans": spans})
    tracks.sort(key=lambda track: (-track["frames"], track["label"]))
    return tracks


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
        by_time: Dict[float, Counter] = {}
        for d in detections:
            if not d.label or not (start <= (d.timestamp or 0.0) < end):
                continue
            stamp = float(d.timestamp or 0.0)
            by_time.setdefault(stamp, Counter())[d.label] += 1
        if not texts and not by_time:
            continue

        moments = [
            {
                "time": stamp,
                "labels": [{"label": lbl, "count": count} for lbl, count in counts.most_common()],
            }
            for stamp, counts in sorted(by_time.items())
        ]
        labels = Counter()
        for counts in by_time.values():
            labels.update(counts)
        captions.append({
            "start": start,
            "end": end,
            "objects": [{"label": lbl, "count": c} for lbl, c in labels.most_common()],
            "moments": moments,
            "transcript": " ".join(texts),
        })
    return captions


class SummarizerBackend(ABC):
    """Aggregates per-chunk captions into a narrative summary string."""

    name: str = "base"

    @abstractmethod
    def summarize(self, video_id: str, chunks: List[Dict[str, Any]], speech_state: Optional[str] = None) -> str:
        ...


class LocalTemplateBackend(SummarizerBackend):
    """Deterministic, offline summary. No dependencies, no network.

    Produces an overview line, an aggregate object tally, and a per-segment
    timeline — the CPU analog of VSS's "Summary aggregation (LLM)" step.
    """

    name = "local"

    def summarize(self, video_id: str, chunks: List[Dict[str, Any]], speech_state: Optional[str] = None) -> str:
        if not chunks:
            return f"No indexed activity found for video {video_id}."

        seen = [
            moment["time"]
            for ch in chunks
            for moment in (ch.get("moments") or [])
        ]
        last_seen = max(seen) if seen else chunks[-1]["end"]
        span = f"{_fmt_ts(chunks[0]['start'])}–{_fmt_ts(last_seen)}"
        totals: Counter = Counter()
        spoken = []
        for ch in chunks:
            for obj in ch["objects"]:
                totals[obj["label"]] += obj["count"]
            if ch["transcript"]:
                spoken.append(ch["transcript"])

        activity = build_activity(chunks)
        lines = [
            f"Video {video_id} spans {span}.",
            "What the sampled frames show",
        ]
        if activity:
            lines.extend(event["text"] for event in activity)
        else:
            lines.append("No object changes were detected.")
        lines.append(
            "This describes which detected objects entered or left the frame. It does not identify actions."
        )
        lines.append("")
        lines.append("Visual objects — YOLO")
        lines.append("Counts are sampled frames that contained the object, not separate objects.")
        if totals:
            for lbl, c in totals.most_common():
                lines.append(f"{lbl} — detected in {c} sampled frames")
        else:
            lines.append("No objects detected.")
        lines.append("")
        lines.append("Speech — Whisper")
        if spoken:
            lines.append('"' + " ".join(spoken)[:500] + '"')
        else:
            lines.append(speech_state or "No speech transcript available.")
        lines.append("")
        lines.append("Semantic search — CLIP")
        lines.append("CLIP retrieves similar frames. It does not write this narrative.")
        lines.append("")
        lines.append("When it was detected:")
        for ch in chunks:
            if ch.get("transcript"):
                snippet = ch["transcript"]
                if len(snippet) > 200:
                    snippet = snippet[:197] + "..."
                window = f"{_fmt_ts(ch['start'])}–{_fmt_ts(ch['end'])}"
                lines.append(f"  {window} speech: \"{snippet}\"")
            for moment in ch.get("moments") or []:
                bits = []
                for item in moment["labels"]:
                    if item["count"] > 1:
                        bits.append(f"{item['label']} ×{item['count']}")
                    else:
                        bits.append(item["label"])
                lines.append(f"  {_fmt_ts(moment['time'])} — " + ", ".join(bits))
        segments = build_segments(chunks)
        lines.extend([""] + timeline_lines(segments))
        text = "\n".join(lines)
        if validate_summary(text, segments):
            return (
                "No indexed activity could be summarized without unsupported claims.\n"
                + "\n".join(timeline_lines(segments))
            )
        return text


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

    def summarize(self, video_id: str, chunks: List[Dict[str, Any]], speech_state: Optional[str] = None) -> str:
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


def write_external_brief(segments: List[Dict[str, Any]], speech_state: Optional[str]) -> Dict[str, Any]:
    """Ask a configured external model for a short summary of the structured timeline.

    The model receives detector text and transcripts only, not the video file.
    """
    anthropic_key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    openai_key = (os.getenv("OPENAI_API_KEY") or "").strip()
    if not anthropic_key and not openai_key:
        return {"brief": None, "brief_source": None, "brief_status": "not_configured"}
    evidence = []
    for segment in segments:
        evidence.append({
            "start": segment.get("start"),
            "end": segment.get("end"),
            "observation": segment.get("text"),
            "speech": segment.get("speech") or [],
        })
    prompt = (
        "Write a brief evidence summary in 3 to 5 sentences from the JSON only. "
        "Do not add people, objects, places, movement, or dialogue that the JSON does not state. "
        "Do not use the words walking, carrying, stolen, intent, identity, or emotion. "
        "If speech lists are empty, say that no speech was stored. "
        f"Speech state: {speech_state or 'none'}.\n\n"
        + json.dumps(evidence)
    )
    try:
        if anthropic_key:
            text = _anthropic_brief(prompt, anthropic_key)
            source = "anthropic"
        else:
            text = _openai_brief(prompt, openai_key)
            source = "openai"
    except Exception as exc:
        print(f"[SUMMARY] external brief failed: {type(exc).__name__}")
        return {"brief": None, "brief_source": None, "brief_status": "failed"}
    if validate_summary(text, segments):
        return {"brief": None, "brief_source": source, "brief_status": "rejected"}
    return {"brief": text, "brief_source": source, "brief_status": "complete"}


def _anthropic_brief(prompt: str, api_key: str) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    response = client.messages.create(
        model=os.getenv("ANTHROPIC_MODEL", _ANTHROPIC_MODEL),
        max_tokens=350,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text.strip()


def _openai_brief(prompt: str, api_key: str) -> str:
    import json as json_mod
    import urllib.request
    url = (os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    body = json_mod.dumps({
        "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        "temperature": 0,
        "max_tokens": 350,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json_mod.loads(response.read().decode("utf-8"))
    return payload["choices"][0]["message"]["content"].strip()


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
    chunks = attach_boxes(video_id, build_chunk_captions(video_id, db=db, chunk_seconds=chunk_seconds))
    transcript_count = (
        db.query(AudioTranscript).filter(AudioTranscript.video_id == video_id).count()
    )
    speech_state = speech_explanation(db, video_id, transcript_count)
    engine = get_summarizer(backend)
    summary = engine.summarize(video_id, chunks, speech_state=speech_state or None)
    brief = write_external_brief(build_segments(chunks), speech_state or None)
    return {
        "video_id": video_id,
        "chunk_seconds": chunk_seconds,
        "backend": engine.name,
        "chunks": chunks,
        "speech_state": speech_state,
        "activity": build_activity(chunks),
        "tracks": build_tracks(chunks),
        "segments": build_segments(chunks),
        "summary": summary,
        "brief": brief["brief"],
        "brief_source": brief["brief_source"],
        "brief_status": brief["brief_status"],
    }
