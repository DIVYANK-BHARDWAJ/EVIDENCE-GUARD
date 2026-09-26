"""Regression coverage for Celery worker task discovery."""

from workers.celery_app import celery_app


def test_worker_includes_video_and_audio_task_modules():
    # Regression: ISSUE-004 — uploaded videos were discarded as unregistered tasks
    # Found by /qa on 2026-07-22
    # Report: .gstack/qa-reports/qa-report-127-0-0-1-2026-07-22.md
    assert set(celery_app.conf.include) >= {
        "workers.vision_tasks",
        "workers.audio_tasks",
    }
