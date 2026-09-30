import hashlib
import io
import os
import zipfile
from datetime import datetime, timedelta

import pytest

from api.auth import create_access_token, hash_password
from api.permissions import (
    ADMIN_PERMISSIONS,
    ANALYST_PERMISSIONS,
    INVESTIGATOR_PERMISSIONS,
    VIEWER_PERMISSIONS,
)
from common.models import AuditLog, User, UserPermissionGrant, UserScope, Video
from mcp_server.server import _authorized_user


VIDEO_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def token_for(db_session, username, role):
    db_session.add(User(username=username, hashed_password=hash_password("password"), role=role))
    db_session.commit()
    return {"Authorization": f"Bearer {create_access_token(username, role)}"}


def seed_video(db_session, video_id, camera_id="gate-north"):
    db_session.add(Video(id=video_id, filename="cam.mp4", camera_id=camera_id, status="indexed"))
    db_session.commit()


def write_source(video_id, payload=b"ORIGINAL-EVIDENCE-BYTES"):
    os.makedirs("uploads", exist_ok=True)
    path = os.path.join("uploads", f"{video_id}.mp4")
    with open(path, "wb") as handle:
        handle.write(payload)
    return path


@pytest.fixture(autouse=True)
def timestamped_export_clip(monkeypatch):
    monkeypatch.setattr(
        "services.casework._cut_timestamped_clip",
        lambda video_id, start_ts, end_ts: b"TIMESTAMPED-CLIP",
    )


def export_body(video_id=VIDEO_ID, case_id="KSP-2026-014", **extra):
    body = {
        "video_id": video_id,
        "case_id": case_id,
        "reason": "Incident review packet",
        "start_ts": 1,
        "end_ts": 11,
        "source_ts": 6,
        "export_original": False,
    }
    body.update(extra)
    return body


def test_viewer_permissions_are_strict_subset_of_analyst():
    assert VIEWER_PERMISSIONS < ANALYST_PERMISSIONS
    assert ANALYST_PERMISSIONS < INVESTIGATOR_PERMISSIONS
    assert ANALYST_PERMISSIONS < ADMIN_PERMISSIONS
    assert "evidence.export_original" not in ANALYST_PERMISSIONS
    assert "evidence.upload" in ANALYST_PERMISSIONS
    assert "evidence.library" in ANALYST_PERMISSIONS
    assert "evidence.reindex" not in ANALYST_PERMISSIONS
    assert "evidence.reindex" in INVESTIGATOR_PERMISSIONS
    assert all("delete" not in permission for permission in ANALYST_PERMISSIONS)


def test_analyst_can_open_library_and_viewer_cannot(client, db_session):
    analyst = token_for(db_session, "library-analyst", "analyst")
    viewer = token_for(db_session, "library-viewer", "viewer")
    assert client.get("/videos", headers=analyst).status_code == 200
    assert client.get("/videos", headers=viewer).status_code == 403


def test_viewer_cannot_call_analyst_endpoints(client, db_session):
    headers = token_for(db_session, "viewer-denied", "viewer")
    seed_video(db_session, VIDEO_ID)
    observation = client.post("/review/observations", headers=headers, json={
        "video_id": VIDEO_ID, "case_id": "KSP-2026-014", "start_ts": 0, "end_ts": 5, "body": "note"
    })
    export = client.post("/review/exports", headers=headers, json=export_body())
    report = client.post("/review/reports", headers=headers, json={"case_id": "KSP-2026-014", "video_ids": [VIDEO_ID]})
    assert observation.status_code == 403
    assert export.status_code == 403
    assert report.status_code == 403
    assert any(row.action == "export_denied" for row in db_session.query(AuditLog).all())


def test_admin_can_create_analyst(client, db_session):
    headers = token_for(db_session, "admin-analyst", "admin")
    response = client.post(
        "/auth/users",
        headers=headers,
        json={"username": "new-analyst", "password": "password", "role": "analyst"},
    )
    assert response.status_code == 201
    assert response.json()["role"] == "analyst"


def test_analyst_casework_export_report_and_source_unchanged(client, db_session):
    headers = token_for(db_session, "case-analyst", "analyst")
    seed_video(db_session, VIDEO_ID)
    source = write_source(VIDEO_ID)
    before = open(source, "rb").read()
    video_before = db_session.query(Video).filter(Video.id == VIDEO_ID).one()
    filename, camera = video_before.filename, video_before.camera_id

    observation = client.post("/review/observations", headers=headers, json={
        "video_id": VIDEO_ID,
        "case_id": "KSP-2026-014",
        "start_ts": 1,
        "end_ts": 9,
        "body": "Person in dark jacket at the gate. Not an identity.",
    })
    assert observation.status_code == 201
    assert observation.json()["confirmed_identity"] is False
    assert observation.json()["metadata_modified"] is False
    reviewed = client.patch(
        f"/review/observations/{observation.json()['id']}",
        headers=headers,
        json={"status": "confirmed_observation"},
    )
    assert reviewed.status_code == 200
    assert reviewed.json()["status"] == "confirmed_observation"
    assert reviewed.json()["confirmed_identity"] is False

    note = client.post("/review/cases/KSP-2026-014/notes", headers=headers, json={"body": "Timeline context only.", "video_id": VIDEO_ID, "timestamp": 6})
    assert note.status_code == 201
    clip = client.post("/review/cases/KSP-2026-014/timeline", headers=headers, json={
        "video_id": VIDEO_ID, "start_ts": 1, "end_ts": 11, "source_ts": 6
    })
    assert clip.status_code == 201

    signals = client.get(f"/review/match-signals?video_id={VIDEO_ID}&timestamp=6&duration=10", headers=headers)
    assert signals.status_code == 200
    assert signals.json()["confirmed_identity"] is False
    assert signals.json()["signals"]["face_match_candidate_score"] is None

    exported = client.post("/review/exports", headers=headers, json=export_body())
    assert exported.status_code == 201
    export_payload = exported.json()
    assert export_payload["source_modified"] is False
    assert "case-analyst" in export_payload["watermark"]
    assert "KSP-2026-014" in export_payload["watermark"]
    assert VIDEO_ID in export_payload["watermark"]
    downloaded = client.get(export_payload["download_path"], headers=headers)
    assert downloaded.status_code == 200
    assert hashlib.sha256(downloaded.content).hexdigest() == export_payload["content_hash"]
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as package:
        report = package.read("report.txt").decode()
        assert "WATERMARK.txt" not in package.namelist()
        assert "case-analyst" in report
        assert "ORIGINAL-EVIDENCE-BYTES" not in report
        assert package.read("clip.mp4") == b"TIMESTAMPED-CLIP"
    reused = client.get(export_payload["download_path"], headers=headers)
    assert reused.status_code == 410

    report = client.post("/review/reports", headers=headers, json={"case_id": "KSP-2026-014", "video_ids": [VIDEO_ID]})
    assert report.status_code == 201
    report_payload = report.json()
    pdf = client.get(report_payload["download_path"], headers=headers)
    assert pdf.status_code == 200
    assert b"candidate retrieval aids" in pdf.content
    assert b"KSP-2026-014" in pdf.content
    assert b"confirmed_observation" in pdf.content
    manifest = client.get(report_payload["download_path"] + "&format=json", headers=headers)
    assert manifest.status_code == 200
    assert manifest.json()["confirmed_identity"] is False
    assert VIDEO_ID in manifest.text
    assert OTHER_ID not in manifest.text

    revision = client.post("/review/metadata-revisions", headers=headers, json={
        "video_id": VIDEO_ID,
        "field_name": "camera_id",
        "proposed_value": "other-gate",
        "reason": "Clock offset needs review",
    })
    assert revision.status_code == 201
    assert revision.json()["metadata_modified"] is False

    db_session.expire_all()
    video = db_session.query(Video).filter(Video.id == VIDEO_ID).one()
    assert video.filename == filename
    assert video.camera_id == camera
    assert open(source, "rb").read() == before

    actions = {row.action for row in db_session.query(AuditLog).filter(AuditLog.username == "case-analyst").all()}
    for required in ("export_requested", "export_approved", "export_generated", "export_downloaded", "report_generated", "report_downloaded"):
        assert required in actions
    os.remove(source)


def test_analyst_export_is_limited_to_assigned_scope(client, db_session):
    headers = token_for(db_session, "scoped-analyst", "analyst")
    seed_video(db_session, VIDEO_ID, "gate-north")
    seed_video(db_session, OTHER_ID, "custody-block")
    db_session.add(UserScope(username="scoped-analyst", scope_type="camera", scope_id="gate-north"))
    db_session.add(UserScope(username="scoped-analyst", scope_type="case", scope_id="KSP-2026-014"))
    db_session.commit()
    denied_camera = client.post("/review/exports", headers=headers, json=export_body(video_id=OTHER_ID))
    denied_case = client.post("/review/exports", headers=headers, json=export_body(case_id="OTHER-CASE"))
    assert denied_camera.status_code == 403
    assert denied_case.status_code == 403
    allowed = client.post("/review/exports", headers=headers, json=export_body())
    assert allowed.status_code == 201
    report = client.post("/review/reports", headers=headers, json={"case_id": "KSP-2026-014", "video_ids": [OTHER_ID]})
    assert report.status_code == 403


def test_analyst_cannot_delete_or_export_original(client, db_session):
    headers = token_for(db_session, "delete-analyst", "analyst")
    seed_video(db_session, VIDEO_ID)
    source = write_source(VIDEO_ID)
    before = open(source, "rb").read()
    created = client.post("/review/observations", headers=headers, json={
        "video_id": VIDEO_ID, "case_id": "KSP-2026-014", "start_ts": 0, "end_ts": 4, "body": "Keep this row."
    })
    observation_id = created.json()["id"]
    assert client.delete(f"/review/observations/{observation_id}", headers=headers).status_code == 403
    assert client.delete("/review/reports/1", headers=headers).status_code == 403
    assert client.delete("/review/exports/1", headers=headers).status_code == 403
    assert client.delete(f"/videos/{VIDEO_ID}", headers=headers).status_code == 403
    assert client.delete("/auth/audit/1", headers=headers).status_code == 403
    assert client.delete("/review/cases/KSP-2026-014", headers=headers).status_code == 403
    original = client.post("/review/exports", headers=headers, json=export_body(export_original=True))
    assert original.status_code == 403
    assert open(source, "rb").read() == before
    actions = {row.action for row in db_session.query(AuditLog).filter(AuditLog.username == "delete-analyst").all()}
    assert "delete_denied" in actions
    assert "export_denied" in actions
    os.remove(source)


def test_original_export_requires_explicit_grant_and_does_not_modify_source(client, db_session):
    admin = token_for(db_session, "grant-admin", "admin")
    headers = token_for(db_session, "grant-analyst", "analyst")
    seed_video(db_session, VIDEO_ID)
    source = write_source(VIDEO_ID, b"RAW-ORIGINAL")
    granted = client.post(
        "/review/permission-grants",
        headers=admin,
        json={"username": "grant-analyst", "permission": "evidence.export_original"},
    )
    assert granted.status_code == 201
    exported = client.post("/review/exports", headers=headers, json=export_body(export_original=True))
    assert exported.status_code == 201
    package = client.get(exported.json()["download_path"], headers=headers)
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        assert archive.read("clip.mp4") == b"TIMESTAMPED-CLIP"
        assert b"RAW-ORIGINAL" in archive.read(f"{VIDEO_ID}.mp4")
        assert "report.txt" in archive.namelist()
    assert open(source, "rb").read() == b"RAW-ORIGINAL"
    assert db_session.query(UserPermissionGrant).filter(UserPermissionGrant.permission == "evidence.export_original").count() == 1
    os.remove(source)


def test_export_expiry_is_audited(client, db_session):
    from common.models import EvidenceExport

    headers = token_for(db_session, "expiry-analyst", "analyst")
    seed_video(db_session, VIDEO_ID)
    exported = client.post("/review/exports", headers=headers, json=export_body())
    row = db_session.query(EvidenceExport).filter(EvidenceExport.id == exported.json()["id"]).one()
    row.expires_at = datetime.utcnow() - timedelta(hours=2)
    db_session.commit()
    response = client.get(exported.json()["download_path"], headers=headers)
    assert response.status_code == 410
    assert any(item.action == "export_expired" for item in db_session.query(AuditLog).all())


def test_mcp_denies_viewer_export_and_analyst_delete(db_session):
    token_for(db_session, "mcp-viewer", "viewer")
    token_for(db_session, "mcp-analyst", "analyst")
    with pytest_raises_permission():
        _authorized_user(db_session, "mcp-viewer", "evidence.export_clip")
    with pytest_raises_permission():
        _authorized_user(db_session, "mcp-analyst", "evidence.delete")
    assert _authorized_user(db_session, "mcp-viewer", "evidence.search").role == "viewer"
    assert _authorized_user(db_session, "mcp-analyst", "report.generate").role == "analyst"


def pytest_raises_permission():
    import pytest
    return pytest.raises(PermissionError)
