"""Authenticated reconstruction review. Geometry is not an identity match."""

import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest

from api.auth import create_access_token, hash_password
from common.models import AuditLog, FaceReconstructionJob, User, Video
from services.reconstruction_mesh import build_head_mesh, glb_is_valid, pose_coverage, quality_label, shape_consistency, write_glb, write_obj


class _BoxDetector:
    """Test stand-in. It marks a center box so export tests do not depend on Haar."""

    empty = False

    def detectMultiScale(self, gray, scaleFactor=1.1, minNeighbors=4, minSize=(48, 48)):
        height, width = gray.shape[:2]
        return [(width // 5, height // 5, width // 2, height // 2)]


def _headers(db_session, username, role):
    db_session.add(User(username=username, hashed_password=hash_password("password"), role=role, account_status="active"))
    db_session.commit()
    return {"Authorization": f"Bearer {create_access_token(username, role)}"}


def _video(db_session, folder: Path, kind: str) -> Video:
    video = Video(id=str(uuid.uuid4()), filename=f"{kind}.avi", camera_id=None, status="indexed", uploaded_by="testuser")
    db_session.add(video)
    db_session.commit()
    path = folder / f"{video.id}.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 8, (160, 120))
    if not writer.isOpened():
        pytest.skip("OpenCV could not write a test video")
    for index in range(40 if kind == "clear" else 8):
        if kind == "clear":
            frame = np.random.default_rng(index).integers(40, 210, (120, 160, 3), dtype=np.uint8)
        else:
            frame = np.zeros((120, 160, 3), dtype=np.uint8)
        writer.write(frame)
    writer.release()
    return video


def test_quality_math_is_not_identity_confidence():
    assert quality_label(0.91) == "HIGH"
    assert quality_label(0.66) == "MEDIUM"
    assert quality_label(0.2) == "LOW"
    assert pose_coverage([0, -25, 30]) == "GOOD"
    assert pose_coverage([0, 2, -4]) == "LIMITED"
    consistent = shape_consistency([np.array([0.5, 0.5]), np.array([0.52, 0.48])])
    assert consistent > 0.9


def test_glb_and_obj_export(tmp_path):
    texture = np.random.default_rng(1).integers(0, 255, (32, 32, 3), dtype=np.uint8)
    mesh = build_head_mesh(texture, rows=6, cols=8)
    write_obj(tmp_path, mesh)
    write_glb(tmp_path, mesh, None)
    assert (tmp_path / "mesh.obj").stat().st_size > 32
    assert glb_is_valid(tmp_path / "mesh.glb")
    write_glb(tmp_path, mesh, (tmp_path / "mesh.obj").read_bytes()[:16])
    assert glb_is_valid(tmp_path / "mesh.glb")


def test_completed_job_assets_require_auth(client, db_session, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setenv("RECONSTRUCTION_INLINE", "1")
    monkeypatch.setenv("RECONSTRUCTION_DIR", str(tmp_path / "recon"))
    video = _video(db_session, tmp_path, "clear")
    monkeypatch.setattr("services.reconstruction_jobs.deca_runtime.ready", lambda: False)
    monkeypatch.setattr("services.reconstruction_jobs._cascade", lambda: _BoxDetector())
    monkeypatch.setattr("services.reconstruction_jobs.find_upload", lambda video_id: str(tmp_path / f"{video_id}.avi"))
    created = client.post("/3d-face/jobs", json={"video_id": video.id}, headers=auth_headers)
    assert created.status_code == 202, created.text
    body = created.json()
    assert body["status"] == "complete", (body.get("error_code"), body.get("error_message"))
    assert body["quality_label"] in {"HIGH", "MEDIUM", "LOW"}
    assert "identity" not in (body.get("summary") or {})
    assert body["summary"]["engine"] == "monocular-relief"
    assert body["summary"]["deca_version"] is None
    assert body["summary"]["identity_recognition"] is False
    code = body["job_id"]
    glb = client.get(f"/3d-face/jobs/{code}/mesh.glb", headers=auth_headers)
    assert glb.status_code == 200
    assert glb.headers["cache-control"] == "private, no-store"
    assert glb.content[:4] == b"glTF"
    assert client.get(f"/3d-face/jobs/{code}/mesh.glb").status_code == 401
    obj = client.get(f"/3d-face/jobs/{code}/mesh.obj", headers=auth_headers)
    assert obj.status_code == 200 and b"v " in obj.content
    frame = client.get(f"/3d-face/jobs/{code}/frames/0", headers=auth_headers)
    assert frame.status_code == 200
    assert client.get(f"/3d-face/jobs/{code}/frames/0").status_code == 401
    meta = client.get(f"/3d-face/jobs/{code}/metadata", headers=auth_headers)
    text = meta.text.lower()
    assert "reconstruction_quality" in text
    assert "embedding" not in text
    assert "facenet" not in text
    assert "uploads" not in text
    assert client.get("/3d-face/jobs/not-a-job/mesh.glb", headers=auth_headers).status_code == 404
    assert client.get("/3d-face/jobs/FG-3D-../mesh.glb", headers=auth_headers).status_code == 404


def test_poor_frames_fail_without_a_mesh(client, db_session, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setenv("RECONSTRUCTION_INLINE", "1")
    monkeypatch.setenv("RECONSTRUCTION_DIR", str(tmp_path / "recon"))
    video = _video(db_session, tmp_path, "dark")
    monkeypatch.setattr("services.reconstruction_jobs.find_upload", lambda video_id: str(tmp_path / f"{video_id}.avi"))
    created = client.post("/3d-face/jobs", json={"video_id": video.id}, headers=auth_headers)
    assert created.status_code == 202
    body = created.json()
    assert body["status"] == "failed"
    assert body["error_code"] == "INSUFFICIENT_GOOD_FRAMES"
    assert "stack" not in (body["error_message"] or "").lower()
    assert client.get(f"/3d-face/jobs/{body['job_id']}/mesh.glb", headers=auth_headers).status_code == 409


def test_expired_and_deleted_outputs_keep_the_video(client, db_session, auth_headers, tmp_path, monkeypatch):
    monkeypatch.setenv("RECONSTRUCTION_DIR", str(tmp_path / "recon"))
    video = Video(id=str(uuid.uuid4()), filename="keep.avi", status="indexed", uploaded_by="testuser")
    db_session.add(video)
    upload = tmp_path / f"{video.id}.avi"
    upload.write_bytes(b"original-evidence")
    job = FaceReconstructionJob(
        id=str(uuid.uuid4()),
        public_code="FG-3D-AB12",
        video_id=video.id,
        requested_by="testuser",
        status="complete",
        stage="complete",
        quality_label="HIGH",
        expires_at=datetime.utcnow() - timedelta(days=1),
        summary_json="{}",
    )
    db_session.add(job)
    db_session.commit()
    folder = tmp_path / "recon" / job.id
    folder.mkdir(parents=True)
    (folder / "mesh.glb").write_bytes(b"glTF-expired")
    (folder / "mesh.obj").write_bytes(b"v 0 0 0\n")
    expired = client.get("/3d-face/jobs/FG-3D-AB12/mesh.glb", headers=auth_headers)
    assert expired.status_code == 410
    assert not (folder / "mesh.glb").exists()
    assert upload.read_bytes() == b"original-evidence"

    live = FaceReconstructionJob(
        id=str(uuid.uuid4()),
        public_code="FG-3D-CD34",
        video_id=video.id,
        requested_by="testuser",
        status="complete",
        stage="complete",
        expires_at=datetime.utcnow() + timedelta(days=3),
    )
    db_session.add(live)
    db_session.commit()
    live_dir = tmp_path / "recon" / live.id
    live_dir.mkdir()
    (live_dir / "texture.png").write_bytes(b"png")
    viewer = _headers(db_session, "viewer-recon", "viewer")
    assert client.delete("/3d-face/jobs/FG-3D-CD34", headers=viewer).status_code == 403
    removed = client.delete("/3d-face/jobs/FG-3D-CD34", headers=auth_headers)
    assert removed.status_code == 200
    assert removed.json()["video_retained"] is True
    assert db_session.query(Video).filter(Video.id == video.id).first() is not None
    assert upload.exists()
    assert not live_dir.exists()
    assert client.get("/3d-face/jobs/FG-3D-CD34", headers=auth_headers).status_code == 404
    actions = {row.action for row in db_session.query(AuditLog).all()}
    assert "deca_reconstruction_deleted" in actions


def test_deca_checkpoint_is_installed_and_flame_is_separate():
    from services.deca_runtime import asset_status, engine_note, ready

    status = asset_status()
    assert status["code"] is True
    assert status["checkpoint"] is True
    assert status["landmarks"] is True
    assert ready() is status["flame_model"]
    if not status["flame_model"]:
        assert "generic_model.pkl" in engine_note()
        assert "flame.is.tue.mpg.de" in engine_note()


def test_reconstruction_code_does_not_touch_identity_models():
    root = Path("services/reconstruction_jobs.py").read_text(encoding="utf-8")
    mesh = Path("services/reconstruction_mesh.py").read_text(encoding="utf-8")
    api = Path("api/reconstruction.py").read_text(encoding="utf-8")
    runtime = Path("services/deca_runtime.py").read_text(encoding="utf-8")
    face_mesh = Path("services/face_mesh_runtime.py").read_text(encoding="utf-8")
    combined = root + mesh + api + runtime + face_mesh
    assert "resnet50_ft" not in combined
    assert "face_auth" not in combined
    assert "FaceProfile" not in combined
    page = Path("static/index.html").read_text(encoding="utf-8")
    assert "RECONSTRUCTION NOTICE" in page
    assert "RECONSTRUCTION QUALITY" in page
    assert "Download GLB" in page
