"""Reusable video-segment search service.

This holds the search logic that used to live inline in the /search FastAPI
endpoint, so it can be shared by:
  - the HTTP API (api/main.py)
  - the MCP server (mcp_server/)
  - any future agentic caller

It performs hybrid retrieval: CLIP visual hits from Qdrant fused with lexical
transcript hits from Postgres via Reciprocal Rank Fusion.
"""
import os
from typing import Any, Dict, List, Optional

from qdrant_client.models import Filter, FieldCondition, MatchAny, MatchValue, Range
from sqlalchemy import text
from sqlalchemy.orm import Session

from api.query_parser import fuse_modalities, parse_query
from common.models import DetectedObject, Video
from core.embedding import embed_query_text
from core.reranker import get_reranker, rerank as rerank_candidates

# RRF modality weights. Visual (CLIP) is the primary signal; lexical transcript
# matches are strong but noisier; object detections are a corroborating signal
# (an object being present is weaker evidence of relevance than a semantic or
# transcript match), so they get the smallest weight.
W_VISUAL = 1.0
W_LEXICAL = 0.8
W_OBJECT = 0.6


def _configured_weight(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def search_segments(
    query: str,
    *,
    qdrant,
    db: Session,
    camera_id: Optional[str] = None,
    start_ts: Optional[float] = None,
    end_ts: Optional[float] = None,
    object_label: Optional[str] = None,
    limit: int = 5,
    rerank: Optional[str] = None,
) -> Dict[str, Any]:
    """Search indexed video segments using hybrid semantic + lexical retrieval.

    Explicit filter args win over inline query filters (camera:X object:Y
    after:T before:T). Returns a response dict with query echo, resolved
    filters, and fused results. Raises RuntimeError if the embedding model is
    unavailable and ValueError/RuntimeError from the vector store on failure.

    `rerank` selects an optional post-fusion re-rank backend ("local",
    "anthropic", "none"); when None it falls back to the RERANK_BACKEND env var.
    Re-ranking is a no-op unless a backend is configured, so default behaviour
    is unchanged.
    """
    parsed = parse_query(query)
    query_text = parsed["text"] or query
    camera_id = camera_id or parsed["camera_id"]
    object_label = object_label if object_label is not None else parsed["object_label"]
    start_ts = start_ts if start_ts is not None else parsed["start_ts"]
    end_ts = end_ts if end_ts is not None else parsed["end_ts"]
    # Detected object labels are stored lowercase; normalize so the explicit
    # object_label arg matches the same way the inline object: filter does.
    if object_label:
        object_label = object_label.lower()

    query_vector = embed_query_text(query_text)
    valid_video_ids = {row[0] for row in db.query(Video.id).all()}

    must_conditions = []
    if valid_video_ids:
        must_conditions.append(FieldCondition(key="video_id", match=MatchAny(any=list(valid_video_ids))))
    if camera_id:
        must_conditions.append(FieldCondition(key="camera_id", match=MatchValue(value=camera_id)))
    if start_ts is not None or end_ts is not None:
        must_conditions.append(FieldCondition(key="timestamp", range=Range(gte=start_ts, lte=end_ts)))
    query_filter = Filter(must=must_conditions) if must_conditions else None

    # Resolve the optional re-rank backend: explicit arg wins, else env.
    rerank_name = rerank if rerank is not None else os.getenv("RERANK_BACKEND")
    rerank_active = bool(rerank_name) and rerank_name.lower() != "none"

    # Over-fetch when an object filter prunes hits afterwards, or when re-ranking
    # so the re-ranker can promote a strong hit that RRF ranked just outside top-k.
    fetch_limit = limit * 4 if (object_label or rerank_active) else limit

    # qdrant-client removed the legacy .search() API; query_points is its replacement.
    search_result = qdrant.query_points(
        collection_name="video_frames",
        query=query_vector,
        query_filter=query_filter,
        limit=fetch_limit,
    ).points

    # For object filtering, fetch all candidate detections in one query instead
    # of a per-hit query (avoids up to fetch_limit sequential DB round-trips).
    detections_by_video: Dict[Any, List[float]] = {}
    if object_label:
        candidate_ids = {h.payload.get("video_id") for h in search_result}
        candidate_ids.discard(None)
        if candidate_ids:
            rows = (
                db.query(DetectedObject.video_id, DetectedObject.timestamp)
                .filter(
                    DetectedObject.video_id.in_(candidate_ids),
                    DetectedObject.label == object_label,
                )
                .all()
            )
            for vid, ts in rows:
                detections_by_video.setdefault(vid, []).append(ts)

    # Visual hits from Qdrant. The query already excludes videos deleted from Postgres.
    visual_hits: List[Dict[str, Any]] = []
    for hit in search_result:
        hit_video_id = hit.payload.get("video_id")
        hit_timestamp = hit.payload.get("timestamp")

        if hit_video_id not in valid_video_ids:
            continue

        if object_label:
            center = hit_timestamp or 0
            nearby = any(
                center - 2.0 <= ts <= center + 2.0
                for ts in detections_by_video.get(hit_video_id, ())
            )
            if not nearby:
                continue

        visual_hits.append({
            "video_id": hit_video_id,
            "timestamp": hit_timestamp,
            "camera_id": hit.payload.get("camera_id"),
            "path": hit.payload.get("path"),
        })

    # Object-detection modality: a ranked list corroborating visual hits that
    # have matching-label detections nearby. We key each object hit to its
    # visual hit's timestamp so it clusters onto the same RRF key (rather than
    # introducing an orphan result at the raw detection timestamp), making this
    # an additive ranking boost rather than a replacement. Hits are ordered by
    # how many nearby detections back them, so a segment densely populated with
    # the object ranks higher in this modality.
    object_hits: List[Dict[str, Any]] = []
    if object_label:
        scored: List[tuple] = []
        for vhit in visual_hits:
            center = vhit["timestamp"] or 0
            nearby_count = sum(
                1
                for ts in detections_by_video.get(vhit["video_id"], ())
                if center - 2.0 <= ts <= center + 2.0
            )
            if nearby_count:
                scored.append((nearby_count, vhit))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        object_hits = [
            {"video_id": v["video_id"], "timestamp": v["timestamp"]}
            for _, v in scored
        ]

    # Lexical hits from Postgres full-text search over transcripts
    lexical_hits: List[Dict[str, Any]] = []
    if query_text:
        try:
            conditions = ["text_search_vector @@ plainto_tsquery('english', :q)"]
            params: Dict[str, Any] = {"q": query_text, "limit": fetch_limit}
            if start_ts is not None:
                conditions.append("start_time >= :start_ts")
                params["start_ts"] = start_ts
            if end_ts is not None:
                conditions.append("end_time <= :end_ts")
                params["end_ts"] = end_ts
            where_clause = " AND ".join(conditions)
            lexical_query = text(f"""
                SELECT video_id, start_time as timestamp, ts_rank(text_search_vector, plainto_tsquery('english', :q)) as rank
                FROM audio_transcripts
                WHERE {where_clause}
                ORDER BY rank DESC
                LIMIT :limit
            """)
            rows = db.execute(lexical_query, params).fetchall()
            for row in rows:
                lexical_hits.append({
                    "video_id": row.video_id,
                    "timestamp": row.timestamp,
                })
        except Exception as e:
            print(f"Lexical search failed: {e}")

    # Fuse modalities using RRF. Lexical-only hits get camera_id/path backfilled
    # to None (fields visual hits carry) to keep the result shape uniform.
    for hit in lexical_hits:
        hit.setdefault("camera_id", None)
        hit.setdefault("path", None)

    if object_label:
        fused_results = fuse_modalities(
            [visual_hits, lexical_hits, object_hits],
            [
                _configured_weight("RRF_VISUAL_WEIGHT", W_VISUAL),
                _configured_weight("RRF_TRANSCRIPT_WEIGHT", W_LEXICAL),
                _configured_weight("RRF_OBJECT_WEIGHT", W_OBJECT),
            ],
        )
    else:
        # Identical to the previous visual+lexical behaviour.
        fused_results = fuse_modalities(
            [visual_hits, lexical_hits],
            [
                _configured_weight("RRF_VISUAL_WEIGHT", W_VISUAL),
                _configured_weight("RRF_TRANSCRIPT_WEIGHT", W_LEXICAL),
            ],
        )

    # Optional LLM/heuristic re-rank against the query. Identity no-op (just
    # truncates to `limit`) unless a backend is configured. Feed the object
    # label through as extra signal for the heuristic backend when present.
    if rerank_active and object_label:
        for hit in fused_results:
            hit.setdefault("object_label", object_label)
    ranked = rerank_candidates(
        query_text, fused_results, top_k=limit, backend=get_reranker(rerank_name)
    )

    results = []
    for hit in ranked:
        hit_video_id = hit.get("video_id")
        hit_timestamp = hit.get("timestamp") or 0.0
        hit["clip_url"] = (
            f"/videos/{hit_video_id}/clip?start={max(0.0, hit_timestamp - 5.0)}&end={hit_timestamp + 5.0}"
        )
        results.append(hit)

    return {
        "query": query,
        "parsed_text": query_text,
        "filters": {
            "camera_id": camera_id,
            "start_ts": start_ts,
            "end_ts": end_ts,
            "object_label": object_label,
        },
        "results": results,
    }
