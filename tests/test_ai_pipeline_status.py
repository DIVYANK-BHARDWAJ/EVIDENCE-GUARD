"""Stage status and summary wording. Models are not downloaded here."""

from common.models import AudioTranscript, DetectedObject, Video, VideoProcessingStage
from core.pipeline_status import build_ai_status, overall_video_status, speech_explanation
from core.summarizer import summarize_video


def test_indexed_only_when_required_stages_finish():
    assert overall_video_status("complete", "complete", "not_applicable") == "indexed"
    assert overall_video_status("complete", "complete", "no_speech") == "indexed"
    assert overall_video_status("complete", "complete", "complete") == "indexed"
    assert overall_video_status("complete", "failed", "complete") == "partially_indexed"
    assert overall_video_status("failed", "failed", "failed") == "failed"
    assert overall_video_status("complete", "complete", "pending") == "processing"


def test_summary_names_frame_counts_and_speech(db_session):
    db_session.add_all([
        DetectedObject(video_id="v-speech", timestamp=2.0, label="person", confidence=0.9),
        AudioTranscript(video_id="v-speech", start_time=1.0, end_time=3.0, text="package near the entrance"),
    ])
    db_session.commit()
    result = summarize_video("v-speech", db=db_session, backend="local")
    assert "detected in 1 sampled frames" in result["summary"]
    assert "0:02 — person" in result["summary"]
    assert "package near the entrance" in result["summary"]
    assert "Semantic search — CLIP" in result["summary"]
    assert result["speech_state"] == ""


def test_summary_says_when_transcription_failed(db_session):
    db_session.add(DetectedObject(video_id="v-fail", timestamp=1.0, label="person", confidence=0.8))
    db_session.add(VideoProcessingStage(video_id="v-fail", stage="audio_whisper", status="failed", error_code="WHISPER_TRANSCRIPTION_FAILED"))
    db_session.commit()
    assert speech_explanation(db_session, "v-fail", 0) == "Transcription failed."
    text = summarize_video("v-fail", db=db_session, backend="local")["summary"]
    assert "Transcription failed." in text


def test_summary_distinguishes_no_audio_from_no_speech(db_session):
    db_session.add(DetectedObject(video_id="v-silent", timestamp=1.0, label="car", confidence=0.8))
    db_session.add(VideoProcessingStage(video_id="v-silent", stage="audio_whisper", status="not_applicable"))
    db_session.add(DetectedObject(video_id="v-quiet", timestamp=1.0, label="car", confidence=0.8))
    db_session.add(VideoProcessingStage(video_id="v-quiet", stage="audio_whisper", status="no_speech"))
    db_session.commit()
    assert "No audio stream" in summarize_video("v-silent", db=db_session, backend="local")["summary"]
    assert "No speech detected." in summarize_video("v-quiet", db=db_session, backend="local")["summary"]


def test_ai_status_endpoint(client, auth_headers, db_session):
    video_id = "12345678-1234-1234-1234-123456789abc"
    db_session.add(Video(id=video_id, filename="clip.mp4", status="indexed"))
    db_session.add(DetectedObject(video_id=video_id, timestamp=1.0, label="person", confidence=0.9))
    db_session.add(VideoProcessingStage(video_id=video_id, stage="audio_whisper", status="not_applicable", metric_count=0))
    db_session.add(VideoProcessingStage(video_id=video_id, stage="vision_clip", status="complete", metric_count=4))
    db_session.commit()
    response = client.get(f"/videos/{video_id}/ai-status", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["yolo"]["status"] == "complete"
    assert body["yolo"]["detections"] == 1
    assert body["whisper"]["status"] == "not_applicable"
    assert body["clip"]["status"] == "complete"
    assert "error_code" not in body["yolo"]
