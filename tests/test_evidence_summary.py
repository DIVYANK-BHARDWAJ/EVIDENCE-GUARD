"""Grounded timeline checks. No model downloads."""

from core.evidence import build_segments, describe_boxes, temporal_tracks, validate_summary
from core.summarizer import summarize_video
from common.models import AudioTranscript, DetectedObject


def test_box_position_names_side_and_overlap():
    boxes = [
        {"label": "person", "cx": 0.2, "cy": 0.5, "x1": 0.05, "y1": 0.2, "x2": 0.35, "y2": 0.9},
        {"label": "backpack", "cx": 0.22, "cy": 0.45, "x1": 0.15, "y1": 0.3, "x2": 0.3, "y2": 0.6},
    ]
    text = describe_boxes(boxes)
    assert "left side of the frame" in text
    assert "backpack overlaps the person detection" in text
    assert "walking" not in text
    assert "carrying" not in text

    from core.evidence import build_segments
    segments = build_segments([{
        "start": 0.0,
        "end": 5.0,
        "transcript": "",
        "moments": [
            {"time": 1.0, "labels": [{"label": "person", "count": 1}], "boxes": [
                {"label": "person", "cx": 0.2, "cy": 0.5, "x1": 0.05, "y1": 0.2, "x2": 0.35, "y2": 0.9},
            ]},
            {"time": 2.5, "labels": [{"label": "person", "count": 1}], "boxes": [
                {"label": "person", "cx": 0.7, "cy": 0.5, "x1": 0.55, "y1": 0.2, "x2": 0.85, "y2": 0.9},
            ]},
        ],
    }])
    assert "moves from the left side of the frame" in segments[0]["text"]
    assert "right side of the frame" in segments[0]["text"]
    moments = [{"time": float(t), "labels": [{"label": "potted plant", "count": 1}]} for t in range(13)]
    tracks = temporal_tracks(moments)
    assert len(tracks) == 1
    assert tracks[0]["observations"] == 13
    assert tracks[0]["label"] == "potted plant"


def test_summary_quotes_speech_and_rejects_invented_actions(db_session):
    db_session.add_all([
        DetectedObject(video_id="clip", timestamp=3.0, label="person", confidence=0.9),
        DetectedObject(video_id="clip", timestamp=4.0, label="person", confidence=0.8),
        DetectedObject(video_id="clip", timestamp=4.0, label="backpack", confidence=0.7),
        AudioTranscript(video_id="clip", start_time=3.0, end_time=5.0, text="Put the bag near the door"),
    ])
    db_session.commit()
    result = summarize_video("clip", db=db_session, backend="local")
    summary = result["summary"]
    assert "Put the bag near the door" in summary
    assert "DETAILED TIMELINE" in summary
    assert "not separate objects" in summary
    assert "carrying" not in summary.lower().split("limitations")[0]
    assert "walking" not in summary.lower()
    assert validate_summary(summary, result["segments"]) == []


def test_external_brief_stays_off_without_a_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from core.summarizer import write_external_brief
    result = write_external_brief([], None)
    assert result["brief_status"] == "not_configured"
    assert result["brief"] is None


def test_external_brief_rejects_invented_speech(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from core import summarizer as summarizer_module
    monkeypatch.setattr(summarizer_module, "_openai_brief", lambda prompt, key: 'Someone said "I stole the car" while walking.')
    segments = build_segments([{
        "start": 0.0,
        "end": 2.0,
        "transcript": "",
        "moments": [{"time": 1.0, "labels": [{"label": "person", "count": 1}]}],
    }])
    result = summarizer_module.write_external_brief(segments, "No audio stream in the source video.")
    assert result["brief_status"] == "rejected"
    assert result["brief"] is None
    segments = build_segments([{
        "start": 0.0,
        "end": 5.0,
        "transcript": "hello there",
        "moments": [{"time": 1.0, "labels": [{"label": "person", "count": 1}]}],
    }])
    bad = 'The person said "I stole the car" while walking.'
    problems = validate_summary(bad, segments)
    assert any("speech not in transcript" in item for item in problems)
    assert any("walking" in item for item in problems)
