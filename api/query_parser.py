import re
from typing import Optional

FILTER_PATTERN = re.compile(r'\b(camera|object|after|before):("[^"]+"|\S+)', re.IGNORECASE)


def _parse_seconds(value: str) -> Optional[float]:
    """Accepts plain seconds ('90'), MM:SS ('1:30'), or HH:MM:SS ('0:01:30')."""
    value = value.strip()
    if ":" in value:
        parts = value.split(":")
        try:
            parts = [float(p) for p in parts]
        except ValueError:
            return None
        seconds = 0.0
        for p in parts:
            seconds = seconds * 60 + p
        return seconds
    try:
        return float(value)
    except ValueError:
        return None


def parse_query(q: str) -> dict:
    """
    Extracts inline filters from a natural language query.

    Example: 'person in red shirt camera:gate-north object:person after:1:30'
    -> {'text': 'person in red shirt', 'camera_id': 'gate-north',
        'object_label': 'person', 'start_ts': 90.0, 'end_ts': None}
    """
    filters = {"camera_id": None, "object_label": None, "start_ts": None, "end_ts": None}

    for match in FILTER_PATTERN.finditer(q):
        key = match.group(1).lower()
        value = match.group(2).strip('"')
        if key == "camera":
            filters["camera_id"] = value
        elif key == "object":
            filters["object_label"] = value.lower()
        elif key == "after":
            filters["start_ts"] = _parse_seconds(value)
        elif key == "before":
            filters["end_ts"] = _parse_seconds(value)

    text = FILTER_PATTERN.sub("", q)
    text = re.sub(r"\s+", " ", text).strip()
    filters["text"] = text
    return filters

def fuse_modalities(ranked_lists: list[list[dict]], weights: list[float] | None = None, k: int = 60) -> list[dict]:
    """
    Fuses N ranked lists of hits using Reciprocal Rank Fusion (RRF).

    Each hit is expected to be a dict with 'video_id' and 'timestamp'. Hits are
    keyed by (video_id, round(timestamp)) so nearby frames/detections across
    modalities cluster onto the same result. RRF score for a hit at rank r in a
    list with weight w is w / (k + r + 1), summed across all lists it appears in.

    The first list in which a key is seen supplies the surviving hit dict's
    fields; later lists only contribute to the score. This mirrors the legacy
    2-modality behaviour where visual hits keep camera_id/path and lexical-only
    hits get them backfilled as None (see reciprocal_rank_fusion).

    Empty or missing lists are handled gracefully. Returns hits sorted by fused
    score descending, each annotated with 'rrf_score'.
    """
    if weights is None:
        weights = [1.0] * len(ranked_lists)
    if len(weights) != len(ranked_lists):
        raise ValueError(
            f"weights length ({len(weights)}) must match ranked_lists length ({len(ranked_lists)})"
        )

    scores: dict = {}
    hits_by_key: dict = {}

    for hits, weight in zip(ranked_lists, weights):
        for rank, hit in enumerate(hits):
            # Round timestamp to nearest second to cluster nearby frames.
            ts = hit.get('timestamp') or 0.0
            key = (hit.get('video_id'), round(ts))
            if key not in scores:
                scores[key] = 0.0
            scores[key] += weight / (k + rank + 1)
            if key not in hits_by_key:
                hits_by_key[key] = hit.copy()

    fused_results = []
    for key, score in scores.items():
        hit = hits_by_key[key]
        hit['rrf_score'] = score
        fused_results.append(hit)

    fused_results.sort(key=lambda x: x['rrf_score'], reverse=True)
    return fused_results


def reciprocal_rank_fusion(visual_hits: list[dict], lexical_hits: list[dict], k: int = 60, w_visual: float = 1.0, w_lexical: float = 0.8) -> list[dict]:
    """
    Fuses two lists of hits (visual and lexical) using Reciprocal Rank Fusion.
    Each hit is expected to be a dict with 'video_id' and 'timestamp'.
    Missing result sets are treated as empty gracefully.

    Backward-compatible thin wrapper over fuse_modalities. To preserve the
    legacy contract, lexical-only hits are backfilled with camera_id=None and
    path=None (fields that visual hits carry).
    """
    # Backfill camera_id/path on lexical hits so a lexical-only key that wins
    # still exposes these fields as None, exactly as the old implementation did.
    lexical_normalized = []
    for hit in lexical_hits:
        new_hit = hit.copy()
        new_hit['camera_id'] = None
        new_hit['path'] = None
        lexical_normalized.append(new_hit)

    return fuse_modalities([visual_hits, lexical_normalized], [w_visual, w_lexical], k)

