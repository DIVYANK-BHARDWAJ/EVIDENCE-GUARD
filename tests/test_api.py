import os
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from common.models import Video, User
from api.auth import hash_password, create_access_token

def test_list_videos_unauthorized(client):
    response = client.get("/videos")
    assert response.status_code == 401

def test_list_videos_authorized(client, auth_headers, db_session):
    # Seed a video
    video = Video(id="11111111-1111-4111-8111-111111111111", filename="test.mp4", camera_id="camera-1", status="indexed")
    db_session.add(video)
    db_session.commit()

    response = client.get("/videos", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert "videos" in data
    assert len(data["videos"]) == 1
    assert data["videos"][0]["video_id"] == "11111111-1111-4111-8111-111111111111"

def test_get_video_clip_not_found(client, auth_headers):
    response = client.get("/videos/missing-id/clip", headers=auth_headers)
    assert response.status_code == 404
    assert response.json()["detail"] == "Video not found"

@patch("asyncio.create_subprocess_exec")
def test_get_video_clip_success(mock_subprocess, client, auth_headers, db_session):
    # 1. Seed video in DB
    video = Video(id="11111111-1111-4111-8111-111111111111", filename="test.mp4", camera_id="camera-1", status="indexed")
    db_session.add(video)
    db_session.commit()

    # 2. Create raw input file
    os.makedirs("uploads", exist_ok=True)
    input_file = "uploads/11111111-1111-4111-8111-111111111111.mp4"
    with open(input_file, "w") as f:
        f.write("fake raw video data")

    # 3. Setup mock subprocess
    mock_process = AsyncMock()
    mock_process.communicate.return_value = (b"", b"")
    mock_process.returncode = 0
    mock_subprocess.return_value = mock_process

    # FFmpeg writes to a temp path (last cmd arg) which the endpoint renames into the cache.
    cache_dir = "uploads/cache"
    os.makedirs(cache_dir, exist_ok=True)
    cache_path = os.path.join(cache_dir, "11111111-1111-4111-8111-111111111111_0.00_10.00.mp4")

    def side_effect(*args, **kwargs):
        with open(args[-1], "w") as f:
            f.write("fake clip data")
        return mock_process

    mock_subprocess.side_effect = side_effect

    try:
        response = client.get("/videos/11111111-1111-4111-8111-111111111111/clip?start=0&end=10", headers=auth_headers)
        assert response.status_code == 200
        assert response.content == b"fake clip data"
        assert mock_subprocess.called
    finally:
        # Cleanup files
        if os.path.exists(input_file):
            os.remove(input_file)
        if os.path.exists(cache_path):
            os.remove(cache_path)

@pytest.fixture
def viewer_headers(db_session):
    viewer = User(username="viewer-user", hashed_password=hash_password("password"), role="viewer")
    db_session.add(viewer)
    db_session.commit()
    token = create_access_token("viewer-user", "viewer")
    return {"Authorization": f"Bearer {token}"}

def test_upload_video_dispatches_pipeline(client, auth_headers, db_session, monkeypatch):
    import api.main as main_mod
    fake_task = MagicMock()
    monkeypatch.setattr(main_mod, "process_video_task", fake_task)

    response = client.post(
        "/videos",
        files={"file": ("cam.mp4", b"fake video bytes", "video/mp4")},
        data={"camera_id": "gate-1"},
        headers=auth_headers,
    )
    assert response.status_code == 200
    body = response.json()
    video_id = body["video_id"]
    assert body["camera_id"] == "gate-1"

    try:
        video = db_session.query(Video).filter(Video.id == video_id).first()
        assert video is not None
        assert video.status == "processing"
        assert video.camera_id == "gate-1"
        assert video.uploaded_by == "testuser"

        fake_task.delay.assert_called_once()
        args = fake_task.delay.call_args.args
        assert args[1] == video_id
        assert args[2] == "gate-1"
    finally:
        uploaded = f"uploads/{video_id}.mp4"
        if os.path.exists(uploaded):
            os.remove(uploaded)

def test_upload_rejects_unsupported_extension(client, auth_headers):
    response = client.post(
        "/videos",
        files={"file": ("notes.txt", b"not a video", "text/plain")},
        headers=auth_headers,
    )
    assert response.status_code == 400

def test_upload_viewer_role_forbidden(client, viewer_headers):
    response = client.post(
        "/videos",
        files={"file": ("cam.mp4", b"fake video bytes", "video/mp4")},
        headers=viewer_headers,
    )
    assert response.status_code == 403

@patch("asyncio.create_subprocess_exec")
def test_get_video_clip_cache_hit_skips_ffmpeg(mock_subprocess, client, auth_headers, db_session):
    video = Video(id="22222222-2222-4222-8222-222222222222", filename="test.mp4", camera_id="camera-1", status="indexed")
    db_session.add(video)
    db_session.commit()

    os.makedirs("uploads/cache", exist_ok=True)
    input_file = "uploads/22222222-2222-4222-8222-222222222222.mp4"
    cache_path = "uploads/cache/22222222-2222-4222-8222-222222222222_0.00_10.00.mp4"
    with open(input_file, "w") as f:
        f.write("fake raw video data")
    with open(cache_path, "w") as f:
        f.write("cached clip data")

    try:
        response = client.get("/videos/22222222-2222-4222-8222-222222222222/clip?start=0&end=10", headers=auth_headers)
        assert response.status_code == 200
        assert response.content == b"cached clip data"
        mock_subprocess.assert_not_called()
    finally:
        for path in (input_file, cache_path):
            if os.path.exists(path):
                os.remove(path)

@patch("asyncio.create_subprocess_exec")
def test_get_video_clip_ffmpeg_failure_500(mock_subprocess, client, auth_headers, db_session):
    video = Video(id="33333333-3333-4333-8333-333333333333", filename="test.mp4", camera_id="camera-1", status="indexed")
    db_session.add(video)
    db_session.commit()

    input_file = "uploads/33333333-3333-4333-8333-333333333333.mp4"
    with open(input_file, "w") as f:
        f.write("fake raw video data")

    mock_process = AsyncMock()
    mock_process.communicate.return_value = (b"", b"corrupt input stream")
    mock_process.returncode = 1
    mock_subprocess.return_value = mock_process

    try:
        response = client.get("/videos/33333333-3333-4333-8333-333333333333/clip?start=0&end=10", headers=auth_headers)
        assert response.status_code == 500
        assert response.json()["detail"] == "Failed to cut video segment"
    finally:
        if os.path.exists(input_file):
            os.remove(input_file)

def test_upload_oversize_rejected_413(client, auth_headers, monkeypatch):
    import api.main as main_mod
    monkeypatch.setattr(main_mod, "MAX_UPLOAD_BYTES", 10)
    response = client.post(
        "/videos",
        files={"file": ("big.mp4", b"x" * 64, "video/mp4")},
        headers=auth_headers,
    )
    assert response.status_code == 413
    # The partial upload must be cleaned up
    import glob as _glob
    leftovers = [p for p in _glob.glob("uploads/*.mp4") if os.path.getsize(p) <= 64]
    assert leftovers == []

def test_get_video_clip_raw_file_missing_404(client, auth_headers, db_session):
    video = Video(id="44444444-4444-4444-8444-444444444444", filename="gone.mp4", camera_id="camera-1", status="indexed")
    db_session.add(video)
    db_session.commit()
    response = client.get("/videos/44444444-4444-4444-8444-444444444444/clip", headers=auth_headers)
    assert response.status_code == 404
    assert response.json()["detail"] == "Raw video file not found"

@patch("asyncio.create_subprocess_exec")
def test_get_video_clip_duration_clamped_to_60s(mock_subprocess, client, auth_headers, db_session):
    video = Video(id="55555555-5555-4555-8555-555555555555", filename="test.mp4", camera_id="camera-1", status="indexed")
    db_session.add(video)
    db_session.commit()

    input_file = "uploads/55555555-5555-4555-8555-555555555555.mp4"
    with open(input_file, "w") as f:
        f.write("fake raw video data")

    os.makedirs("uploads/cache", exist_ok=True)
    cache_path = "uploads/cache/55555555-5555-4555-8555-555555555555_0.00_60.00.mp4"

    mock_process = AsyncMock()
    mock_process.communicate.return_value = (b"", b"")
    mock_process.returncode = 0

    def side_effect(*args, **kwargs):
        with open(args[-1], "w") as f:
            f.write("clamped clip")
        return mock_process

    mock_subprocess.side_effect = side_effect

    try:
        response = client.get("/videos/55555555-5555-4555-8555-555555555555/clip?start=0&end=120", headers=auth_headers)
        assert response.status_code == 200
        cmd_args = mock_subprocess.call_args.args
        t_index = cmd_args.index("-t")
        assert float(cmd_args[t_index + 1]) == 60.0
    finally:
        for path in (input_file, cache_path):
            if os.path.exists(path):
                os.remove(path)

def test_prune_clip_cache_removes_oldest(tmp_path, monkeypatch):
    import time
    import api.main as main_mod

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(main_mod, "CACHE_DIR", str(cache_dir))
    monkeypatch.setattr(main_mod, "MAX_CACHE_FILES", 2)

    now = time.time()
    for i, name in enumerate(["oldest.mp4", "middle.mp4", "newest.mp4"]):
        p = cache_dir / name
        p.write_text("clip")
        os.utime(p, (now + i, now + i))

    main_mod.prune_clip_cache()

    remaining = sorted(f.name for f in cache_dir.iterdir())
    assert remaining == ["middle.mp4", "newest.mp4"]

def test_clip_unauthorized_401(client, db_session):
    video = Video(id="66666666-6666-4666-8666-666666666666", filename="x.mp4", camera_id="c", status="indexed")
    db_session.add(video)
    db_session.commit()
    response = client.get("/videos/66666666-6666-4666-8666-666666666666/clip")
    assert response.status_code == 401

def test_clip_rejects_path_traversal_id(client, auth_headers):
    response = client.get("/videos/..%2F..%2Fetc%2Fpasswd/clip", headers=auth_headers)
    assert response.status_code == 404
