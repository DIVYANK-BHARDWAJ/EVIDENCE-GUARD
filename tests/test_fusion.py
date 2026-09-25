"""Unit tests for the generalized RRF fusion (api.query_parser.fuse_modalities).

Pure functions only — no DB, no network, no CLIP.
"""
import pytest

from api.query_parser import fuse_modalities, reciprocal_rank_fusion


def _ids(results):
    return [(r["video_id"], r["rrf_score"]) for r in results]


def test_single_list_preserves_order_and_annotates_score():
    hits = [
        {"video_id": "a", "timestamp": 1.0},
        {"video_id": "b", "timestamp": 2.0},
        {"video_id": "c", "timestamp": 3.0},
    ]
    fused = fuse_modalities([hits])
    # Order preserved (rank 0 scores highest), each hit annotated.
    assert [r["video_id"] for r in fused] == ["a", "b", "c"]
    assert all("rrf_score" in r for r in fused)
    # Scores are strictly decreasing with rank for a single weight-1 list.
    scores = [r["rrf_score"] for r in fused]
    assert scores == sorted(scores, reverse=True)
    assert scores[0] == pytest.approx(1.0 / (60 + 0 + 1))


def test_three_lists_accumulate_scores_for_shared_key():
    visual = [{"video_id": "x", "timestamp": 10.0}]
    lexical = [{"video_id": "x", "timestamp": 10.0}]
    objects = [{"video_id": "x", "timestamp": 10.0}]
    fused = fuse_modalities([visual, lexical, objects], [1.0, 0.8, 0.6])
    assert len(fused) == 1
    # All three contribute at rank 0: (1.0 + 0.8 + 0.6) / (60 + 1)
    assert fused[0]["rrf_score"] == pytest.approx((1.0 + 0.8 + 0.6) / 61)


def test_weights_affect_ordering():
    # Two distinct items, each top-ranked in one list. Higher-weighted list wins.
    list_a = [{"video_id": "a", "timestamp": 0.0}]
    list_b = [{"video_id": "b", "timestamp": 0.0}]

    fused = fuse_modalities([list_a, list_b], [1.0, 0.5])
    assert [r["video_id"] for r in fused] == ["a", "b"]

    # Flip the weights and the ordering flips too.
    fused_flipped = fuse_modalities([list_a, list_b], [0.5, 1.0])
    assert [r["video_id"] for r in fused_flipped] == ["b", "a"]


def test_empty_lists_handled_gracefully():
    assert fuse_modalities([]) == []
    assert fuse_modalities([[], []]) == []
    # Empty list mixed with a populated one is fine.
    populated = [{"video_id": "a", "timestamp": 1.0}]
    fused = fuse_modalities([[], populated, []], [1.0, 1.0, 1.0])
    assert [r["video_id"] for r in fused] == ["a"]


def test_timestamp_rounding_clusters_nearby_hits():
    # 10.2 and 9.8 both round to 10 -> same key, scores accumulate.
    visual = [{"video_id": "v", "timestamp": 10.2}]
    objects = [{"video_id": "v", "timestamp": 9.8}]
    fused = fuse_modalities([visual, objects], [1.0, 1.0])
    assert len(fused) == 1
    assert fused[0]["rrf_score"] == pytest.approx(2.0 / 61)

    # 10.2 vs 11.9 round to 10 vs 12 -> distinct keys.
    fused2 = fuse_modalities(
        [[{"video_id": "v", "timestamp": 10.2}], [{"video_id": "v", "timestamp": 11.9}]],
        [1.0, 1.0],
    )
    assert len(fused2) == 2


def test_first_seen_dict_fields_preserved():
    # Visual hit carries camera_id/path; a later list contributes only score.
    visual = [{"video_id": "v", "timestamp": 5.0, "camera_id": "gate-1", "path": "a.jpg"}]
    lexical = [{"video_id": "v", "timestamp": 5.0}]
    fused = fuse_modalities([visual, lexical], [1.0, 0.8])
    assert len(fused) == 1
    assert fused[0]["camera_id"] == "gate-1"
    assert fused[0]["path"] == "a.jpg"


def test_weights_length_mismatch_raises():
    with pytest.raises(ValueError):
        fuse_modalities([[], []], [1.0])


def test_none_timestamp_treated_as_zero():
    hits = [{"video_id": "v", "timestamp": None}]
    fused = fuse_modalities([hits])
    assert len(fused) == 1
    assert fused[0]["video_id"] == "v"


def test_default_weights_are_all_one():
    a = [{"video_id": "a", "timestamp": 0.0}]
    b = [{"video_id": "b", "timestamp": 0.0}]
    fused = fuse_modalities([a, b])  # no weights -> both 1.0
    assert fused[0]["rrf_score"] == pytest.approx(fused[1]["rrf_score"])


def test_rrf_wrapper_equals_two_list_fuse_modalities():
    visual = [
        {"video_id": "v1", "timestamp": 10.0, "camera_id": "gate-1", "path": "a.jpg"},
        {"video_id": "v2", "timestamp": 20.0, "camera_id": "gate-2", "path": "b.jpg"},
    ]
    lexical = [
        {"video_id": "v2", "timestamp": 20.0},
        {"video_id": "v3", "timestamp": 30.0},
    ]

    via_wrapper = reciprocal_rank_fusion(visual, lexical, k=60, w_visual=1.0, w_lexical=0.8)

    # Reproduce the wrapper's lexical backfill, then fuse directly.
    lexical_norm = []
    for h in lexical:
        nh = h.copy()
        nh["camera_id"] = None
        nh["path"] = None
        lexical_norm.append(nh)
    via_direct = fuse_modalities([visual, lexical_norm], [1.0, 0.8], 60)

    assert via_wrapper == via_direct
    # Lexical-only hit (v3) surfaces with camera_id/path == None.
    v3 = next(r for r in via_wrapper if r["video_id"] == "v3")
    assert v3["camera_id"] is None and v3["path"] is None
