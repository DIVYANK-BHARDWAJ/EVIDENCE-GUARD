"""Structured evidence for summaries.

Statements may only mention labels, timestamps, and transcript text that
were actually stored. Repeated detections are observations, not unique objects.
Temporal grouping is continuity of the same label inside one clip. It is not
cross-camera identity and it is not spatial tracking.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Sequence

_QUOTE = re.compile(r'"([^"]+)"')
_FORBIDDEN = (
    "walking",
    "carrying",
    "stolen",
    "intent",
    "identity",
    "emotion",
)

_BAGS = {"backpack", "handbag", "suitcase"}


def max_segment_seconds() -> float:
    try:
        return max(5.0, float(os.getenv("SUMMARY_MAX_SEGMENT_SECONDS", "20")))
    except ValueError:
        return 20.0


def frame_zone(cx: float) -> str:
    if cx < 0.34:
        return "left side of the frame"
    if cx > 0.66:
        return "right side of the frame"
    return "center of the frame"


def _iou(a: Dict[str, float], b: Dict[str, float]) -> float:
    left = max(a["x1"], b["x1"])
    top = max(a["y1"], b["y1"])
    right = min(a["x2"], b["x2"])
    bottom = min(a["y2"], b["y2"])
    if right <= left or bottom <= top:
        return 0.0
    inter = (right - left) * (bottom - top)
    area_a = max(0.0, a["x2"] - a["x1"]) * max(0.0, a["y2"] - a["y1"])
    area_b = max(0.0, b["x2"] - b["x1"]) * max(0.0, b["y2"] - b["y1"])
    union = area_a + area_b - inter
    return inter / union if union else 0.0


def _center_inside(inner: Dict[str, float], outer: Dict[str, float]) -> bool:
    return outer["x1"] <= inner["cx"] <= outer["x2"] and outer["y1"] <= inner["cy"] <= outer["y2"]


def describe_boxes(boxes: Sequence[Dict[str, Any]]) -> str:
    """Say where boxes sit. Movement and overlap only, never intent."""
    people = [box for box in boxes if box.get("label") == "person"]
    parts = []
    if people:
        parts.append(f"A person detection is on the {frame_zone(float(people[0]['cx']))}.")
    person = people[0] if people else None
    for box in boxes:
        label = box.get("label")
        if not label or label == "person":
            continue
        if person and label in _BAGS and (_center_inside(box, person) or _iou(box, person) >= 0.1):
            parts.append(f"A {label} overlaps the person detection.")
        else:
            parts.append(f"A {label} detection is on the {frame_zone(float(box['cx']))}.")
    unique = []
    for part in parts:
        if part not in unique:
            unique.append(part)
    return " ".join(unique)


def describe_motion(samples: Sequence[Dict[str, Any]]) -> str:
    """Compare the first and last person box in an interval."""
    centers = []
    for sample in samples:
        people = [box for box in sample.get("boxes") or [] if box.get("label") == "person"]
        if people:
            centers.append(float(people[0]["cx"]))
    if len(centers) < 2:
        return ""
    start_zone = frame_zone(centers[0])
    end_zone = frame_zone(centers[-1])
    if start_zone == end_zone:
        if abs(centers[-1] - centers[0]) >= 0.15:
            return f"The person detection shifts within the {start_zone}."
        return f"The person detection stays on the {start_zone}."
    direction = "toward" if centers[-1] > centers[0] else "back toward"
    return (
        f"The person detection moves from the {start_zone} "
        f"{direction} the {end_zone}."
    )
    names = []
    for item in moment.get("labels") or []:
        label = item.get("label")
        if label and label not in names:
            names.append(label)
    return names


def _labels_at(moment: Dict[str, Any]) -> List[str]:
    names = []
    for item in moment.get("labels") or []:
        label = item.get("label")
        if label and label not in names:
            names.append(label)
    return names


def temporal_tracks(moments: Sequence[Dict[str, Any]], gap_seconds: float = 1.5) -> List[Dict[str, Any]]:
    """Group repeated observations of one label that are close in time."""
    by_label: Dict[str, List[float]] = {}
    for moment in moments:
        for label in _labels_at(moment):
            by_label.setdefault(label, []).append(float(moment["time"]))
    tracks = []
    track_id = 1
    for label, stamps in sorted(by_label.items()):
        ordered = sorted(set(stamps))
        start = previous = ordered[0]
        count = 1
        for stamp in ordered[1:]:
            if stamp - previous <= gap_seconds:
                previous = stamp
                count += 1
                continue
            tracks.append({
                "track_id": track_id,
                "label": label,
                "first_seen": start,
                "last_seen": previous,
                "observations": count,
            })
            track_id += 1
            start = previous = stamp
            count = 1
        tracks.append({
            "track_id": track_id,
            "label": label,
            "first_seen": start,
            "last_seen": previous,
            "observations": count,
        })
        track_id += 1
    return tracks


def build_segments(chunks: Sequence[Dict[str, Any]], max_seconds: float | None = None) -> List[Dict[str, Any]]:
    """Split indexed activity into intervals when the visible labels change."""
    limit = max_segment_seconds() if max_seconds is None else max_seconds
    moments = [moment for chunk in chunks for moment in (chunk.get("moments") or [])]
    moments.sort(key=lambda moment: moment["time"])
    if not moments and not any(chunk.get("transcript") for chunk in chunks):
        return []

    segments: List[Dict[str, Any]] = []
    current = None
    for moment in moments:
        labels = _labels_at(moment)
        stamp = float(moment["time"])
        if current is None:
            current = _new_segment(stamp, labels)
            current["samples"].append({"time": stamp, "boxes": list(moment.get("boxes") or [])})
            continue
        same_labels = set(labels) == set(current["labels"])
        within = stamp - current["start"] <= limit
        if same_labels and within and stamp - current["end"] <= 2.0:
            current["end"] = stamp
            current["observations"] += 1
            current["samples"].append({"time": stamp, "boxes": list(moment.get("boxes") or [])})
            continue
        segments.append(_close_segment(current, chunks))
        current = _new_segment(stamp, labels)
        current["samples"].append({"time": stamp, "boxes": list(moment.get("boxes") or [])})
    if current is not None:
        segments.append(_close_segment(current, chunks))
    return segments


def _new_segment(stamp: float, labels: List[str]) -> Dict[str, Any]:
    return {"start": stamp, "end": stamp, "labels": labels, "observations": 1, "samples": []}


def _close_segment(segment: Dict[str, Any], chunks: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    speech = []
    sources = []
    for label in segment["labels"]:
        sources.append({"type": "yolo", "timestamp": segment["start"], "object": label})
    for chunk in chunks:
        text = (chunk.get("transcript") or "").strip()
        if not text:
            continue
        overlaps = chunk["start"] <= segment["end"] and chunk["end"] >= segment["start"]
        if overlaps:
            speech.append(text)
            sources.append({
                "type": "whisper",
                "start": chunk["start"],
                "end": chunk["end"],
                "text": text,
            })
    narrative = _segment_text(segment, speech)
    return {
        "start": segment["start"],
        "end": max(segment["end"], segment["start"]),
        "objects": [
            {"label": label, "observations": segment["observations"], "tracks": 1}
            for label in segment["labels"]
        ],
        "speech": speech,
        "text": narrative,
        "sources": sources,
    }


def _segment_text(segment: Dict[str, Any], speech: List[str]) -> str:
    if segment["labels"]:
        bits = [
            f"{label} was detected across {segment['observations']} sampled frame"
            f"{'' if segment['observations'] == 1 else 's'}"
            for label in segment["labels"]
        ]
        visual = "Visual: " + "; ".join(bits) + "."
        visual += " These are detector observations, not separate objects."
        motion = describe_motion(segment.get("samples") or [])
        if motion:
            visual += " " + motion
        else:
            placed = [describe_boxes(sample.get("boxes") or []) for sample in segment.get("samples") or []]
            placed = [line for line in placed if line]
            if placed:
                visual += " " + placed[0]
    else:
        visual = "Visual: no objects were detected in this interval."
    if speech:
        spoken = " Speech: \"" + " ".join(speech) + "\"."
    else:
        spoken = " No speech was stored for this interval."
    return visual + spoken


def timeline_lines(segments: Sequence[Dict[str, Any]]) -> List[str]:
    lines = ["DETAILED TIMELINE"]
    if not segments:
        lines.append("No indexed intervals.")
        return lines
    for segment in segments:
        start = _fmt(segment["start"])
        end = _fmt(segment["end"])
        lines.append(f"{start}–{end}")
        lines.append(segment["text"])
        lines.append("")
    lines.append("LIMITATIONS")
    lines.append("Object lines count sampled-frame observations, not unique physical objects.")
    lines.append("Temporal groups stay inside one clip. They are not identities across cameras.")
    lines.append("Side-of-frame and overlap lines come from detection boxes on the sampled frame.")
    lines.append("CLIP is used for search. It does not write this timeline.")
    return lines


def validate_summary(summary: str, segments: Sequence[Dict[str, Any]]) -> List[str]:
    """Return unsupported-claim descriptions. Empty means the text stayed inside the evidence."""
    problems = []
    lowered = summary.lower()
    for phrase in _FORBIDDEN:
        if phrase in lowered:
            problems.append(f"unsupported phrasing: {phrase}")
    allowed = " ".join(
        speech for segment in segments for speech in (segment.get("speech") or [])
    ).lower()
    for quote in _QUOTE.findall(summary):
        if quote.lower() not in allowed:
            problems.append(f"speech not in transcript: {quote}")
    return problems


def _fmt(seconds: float) -> str:
    seconds = int(seconds or 0)
    minutes, secs = divmod(seconds, 60)
    return f"{minutes}:{secs:02d}"
