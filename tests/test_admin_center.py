"""Admin control center: roles, cameras, Face ID, and scoped cleanup."""

from datetime import datetime, timedelta

import pytest
from qdrant_client.models import Distance, PointStruct, VectorParams

from api.auth import create_access_token, hash_password
from common.models import (
    AudioTranscript,
    AuditLog,
    Camera,
    CameraTransition,
    DetectedObject,
    EmailVerificationChallenge,
    FaceProfile,
    LoginChallenge,
    User,
    Video,
)
from test_face_auth import FakeFaceService, _enroll, _jpeg, _login_frame


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def add_user(db, username, role="viewer", status="active", email=None):
    user = User(
        username=username,
        hashed_password=hash_password("correct-horse-battery"),
        role=role,
        account_status=status,
        email=email or f"{username}@example.com",
        email_verified=True,
        is_active=True,
        full_name=username,
    )
    db.add(user)
    db.commit()
    return user


def headers_for(user):
    return bearer(create_access_token(user.username, user.role))


@pytest.fixture
def face_ready(monkeypatch):
    monkeypatch.setenv("FACE_AUTH_ENABLED", "true")
    monkeypatch.setenv("FACE_LIVENESS_ENABLED", "false")
    monkeypatch.setattr("api.face_auth.get_face_service", lambda: FakeFaceService())


def test_only_admin_can_list_operators(client, db_session):
    admin = add_user(db_session, "list-admin", role="admin")
    investigator = add_user(db_session, "list-inv", role="investigator")
    analyst = add_user(db_session, "list-analyst", role="analyst")
    viewer = add_user(db_session, "list-viewer", role="viewer")
    assert client.get("/admin/users", headers=headers_for(admin)).status_code == 200
    for user in (investigator, analyst, viewer):
        response = client.get("/admin/users", headers=headers_for(user))
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "ADMIN_REQUIRED"


def test_admin_changes_role_and_non_admin_cannot(client, db_session):
    admin = add_user(db_session, "role-admin", role="admin")
    target = add_user(db_session, "role-target", role="viewer")
    changed = client.patch(
        f"/admin/users/{target.id}/role",
        json={"role": "investigator"},
        headers=headers_for(admin),
    )
    assert changed.status_code == 200
    db_session.refresh(target)
    assert target.role == "investigator"
    denied = client.patch(
        f"/admin/users/{target.id}/role",
        json={"role": "admin", "confirm": True},
        headers=headers_for(target),
    )
    assert denied.status_code == 403
    audit = db_session.query(AuditLog).filter(AuditLog.action == "admin_role_changed").all()
    assert any("viewer -> investigator" in (row.detail or "") for row in audit)


def test_public_registration_cannot_request_a_privileged_role(client):
    response = client.post("/auth/register", json={
        "username": "sneaky",
        "email": "sneaky@example.com",
        "password": "correct-horse-battery",
        "full_name": "Sneaky",
        "role": "admin",
    })
    assert response.status_code == 422


def test_promotion_to_admin_requires_confirmation(client, db_session):
    admin = add_user(db_session, "promote-admin", role="admin")
    target = add_user(db_session, "promote-target", role="viewer")
    missing = client.patch(
        f"/admin/users/{target.id}/role",
        json={"role": "admin"},
        headers=headers_for(admin),
    )
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "CONFIRMATION_REQUIRED"
    confirmed = client.patch(
        f"/admin/users/{target.id}/role",
        json={"role": "admin", "confirm": True},
        headers=headers_for(admin),
    )
    assert confirmed.status_code == 200


def test_last_active_admin_cannot_be_demoted_or_disabled(client, db_session):
    admin = add_user(db_session, "solo-admin", role="admin")
    others = db_session.query(User).filter(User.role == "admin", User.id != admin.id).all()
    for other in others:
        cleared = client.patch(
            f"/admin/users/{other.id}/role",
            json={"role": "viewer", "confirm": True},
            headers=headers_for(admin),
        )
        assert cleared.status_code == 200
    demoted = client.patch(
        f"/admin/users/{admin.id}/role",
        json={"role": "viewer", "confirm": True},
        headers=headers_for(admin),
    )
    assert demoted.status_code == 409
    assert demoted.json()["detail"]["code"] == "LAST_ADMIN_PROTECTION"
    disabled = client.post(f"/admin/users/{admin.id}/disable", headers=headers_for(admin))
    assert disabled.status_code == 400


def test_second_admin_can_suspend_and_login_is_blocked(client, db_session, face_ready):
    keeper = add_user(db_session, "keeper-admin", role="admin")
    target = add_user(db_session, "suspend-target", role="admin")
    assert _enroll(client, create_access_token(keeper.username, "admin"), target.id).status_code == 200
    suspended = client.post(f"/admin/users/{target.id}/suspend", headers=headers_for(keeper))
    assert suspended.status_code == 200
    password = client.post("/auth/token", data={"username": "suspend-target", "password": "correct-horse-battery"})
    assert password.status_code == 403
    face = _login_frame(client, b"ID0probe")
    assert face.status_code == 403
    assert client.post(f"/admin/users/{target.id}/reactivate", headers=headers_for(keeper)).status_code == 200
    audit = db_session.query(AuditLog).filter(AuditLog.action == "admin_user_suspended").count()
    assert audit == 1


def test_admin_face_enroll_replace_and_remove(client, db_session, face_ready):
    admin = add_user(db_session, "face-boss", role="admin")
    target = add_user(db_session, "face-mate", role="investigator")
    viewer = add_user(db_session, "face-viewer", role="viewer")
    denied = client.post(
        f"/admin/users/{target.id}/face/enroll",
        data={"consent": "true", "replace": "false"},
        files=[("samples", _jpeg(b"ID1sample"))],
        headers=headers_for(viewer),
    )
    assert denied.status_code == 403
    missing_consent = client.post(
        f"/admin/users/{target.id}/face/enroll",
        data={"consent": "false"},
        files=[("samples", _jpeg(bytes([index]))) for index in range(5)],
        headers=headers_for(admin),
    )
    assert missing_consent.status_code == 400
    enrolled = client.post(
        f"/admin/users/{target.id}/face/enroll",
        data={"consent": "true", "replace": "false"},
        files=[("samples", _jpeg(b"ID1" + bytes([index]))) for index in range(5)],
        headers=headers_for(admin),
    )
    assert enrolled.status_code == 200
    profile = db_session.query(FaceProfile).filter(FaceProfile.user_id == target.id).one()
    assert profile.enrolled_by_admin_id == admin.id
    assert profile.is_active is True
    replaced = client.post(
        f"/admin/users/{target.id}/face/enroll",
        data={"consent": "true", "replace": "true"},
        files=[("samples", _jpeg(b"ID2" + bytes([index]))) for index in range(5)],
        headers=headers_for(admin),
    )
    assert replaced.status_code == 200
    assert replaced.json()["replaced"] is True
    db_session.refresh(profile)
    removed = client.delete(f"/admin/users/{target.id}/face", headers=headers_for(admin))
    assert removed.status_code == 200
    db_session.refresh(profile)
    assert profile.is_active is False
    assert _login_frame(client, b"ID2probe").status_code == 401
    actions = {row.action for row in db_session.query(AuditLog).all()}
    assert "face_enrolled" in actions
    assert "face_replaced" in actions
    assert "face_removed" in actions


def test_camera_registry_is_admin_only_and_evidence_is_scoped(client, db_session, mock_qdrant):
    admin = add_user(db_session, "cam-admin", role="admin")
    investigator = add_user(db_session, "cam-inv", role="investigator")
    created = client.post("/admin/cameras", json={
        "camera_id": "gate-north",
        "name": "North Gate CCTV",
        "description": "Main entry",
        "location_label": "North Gate",
    }, headers=headers_for(admin))
    assert created.status_code == 201
    duplicate = client.post("/admin/cameras", json={"camera_id": "gate-north", "name": "Again"}, headers=headers_for(admin))
    assert duplicate.status_code == 409
    forbidden = client.post("/admin/cameras", json={"camera_id": "side-door", "name": "Side"}, headers=headers_for(investigator))
    assert forbidden.status_code == 403
    edited = client.patch("/admin/cameras/gate-north", json={"name": "North Gate"}, headers=headers_for(admin))
    assert edited.status_code == 200
    client.post("/admin/cameras", json={"camera_id": "warehouse", "name": "Warehouse"}, headers=headers_for(admin))

    id_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    id_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    video_a = Video(id=id_a, filename="a.mp4", camera_id="gate-north", status="ready")
    video_b = Video(id=id_b, filename="b.mp4", camera_id="warehouse", status="ready")
    db_session.add_all([video_a, video_b])
    db_session.add(DetectedObject(video_id=video_a.id, timestamp=1, label="person", confidence=0.9))
    db_session.add(DetectedObject(video_id=video_b.id, timestamp=1, label="car", confidence=0.9))
    db_session.add(AudioTranscript(video_id=video_a.id, start_time=0, end_time=1, text="north"))
    db_session.add(AudioTranscript(video_id=video_b.id, start_time=0, end_time=1, text="warehouse"))
    db_session.add(CameraTransition(source_camera_id="gate-north", target_camera_id="warehouse", avg_transit_seconds=10, transit_probability=0.5))
    db_session.commit()
    import os
    os.makedirs("uploads", exist_ok=True)
    open(f"uploads/{id_a}.mp4", "wb").close()
    open(f"uploads/{id_b}.mp4", "wb").close()
    vector = [0.01] * 512
    mock_qdrant.create_collection(
        collection_name="video_frames",
        vectors_config=VectorParams(size=512, distance=Distance.COSINE),
    )
    mock_qdrant.upsert(collection_name="video_frames", points=[
        PointStruct(id=11, vector=vector, payload={"camera_id": "gate-north", "video_id": id_a}),
        PointStruct(id=22, vector=vector, payload={"camera_id": "warehouse", "video_id": id_b}),
    ])

    plain_delete = client.delete("/admin/cameras/gate-north?confirmation=NOPE", headers=headers_for(admin))
    assert plain_delete.status_code == 400
    kept = client.delete("/admin/cameras/warehouse?confirmation=warehouse", headers=headers_for(admin))
    assert kept.status_code == 200
    assert kept.json()["evidence_preserved"] == 1
    assert db_session.query(Video).filter(Video.id == id_b).count() == 1

    client.post("/admin/cameras", json={"camera_id": "warehouse", "name": "Warehouse"}, headers=headers_for(admin))
    evidence = client.delete(
        "/admin/cameras/gate-north/evidence",
        params={"confirmation": "DELETE gate-north"},
        headers=headers_for(admin),
    )
    assert evidence.status_code == 200
    assert db_session.query(Video).filter(Video.camera_id == "gate-north").count() == 0
    db_session.expire_all()
    assert db_session.query(DetectedObject).filter(DetectedObject.video_id == id_a).count() == 0
    assert db_session.query(AudioTranscript).filter(AudioTranscript.video_id == id_a).count() == 0
    assert db_session.query(Video).filter(Video.id == id_b).count() == 1
    assert db_session.query(DetectedObject).filter(DetectedObject.video_id == id_b).count() == 1
    remaining = mock_qdrant.scroll(collection_name="video_frames", limit=10)[0]
    assert [point.payload.get("camera_id") for point in remaining] == ["warehouse"]
    assert not os.path.exists(f"uploads/{id_a}.mp4")
    assert os.path.exists(f"uploads/{id_b}.mp4")
    os.remove(f"uploads/{id_b}.mp4")
    actions = {row.action for row in db_session.query(AuditLog).all()}
    assert "camera_created" in actions
    assert "camera_evidence_deleted" in actions


def test_deactivate_camera_blocks_upload(client, db_session):
    admin = add_user(db_session, "deact-admin", role="admin")
    investigator = add_user(db_session, "deact-inv", role="investigator")
    assert client.post("/admin/cameras", json={"camera_id": "parking", "name": "Parking"}, headers=headers_for(admin)).status_code == 201
    assert client.post("/admin/cameras/parking/deactivate", headers=headers_for(investigator)).status_code == 403
    assert client.post("/admin/cameras/parking/deactivate", headers=headers_for(admin)).status_code == 200
    upload = client.post(
        "/videos",
        data={"camera_id": "parking"},
        files={"file": ("clip.mp4", b"not-a-real-video", "video/mp4")},
        headers=headers_for(investigator),
    )
    assert upload.status_code == 403


def test_expired_auth_cleanup_keeps_users_and_active_challenges(client, db_session):
    admin = add_user(db_session, "clean-admin", role="admin")
    user = add_user(db_session, "clean-user", role="viewer")
    db_session.add(LoginChallenge(
        challenge_id="old-login",
        user_id=user.id,
        otp_hash="hash",
        authentication_method="password",
        expires_at=datetime.utcnow() - timedelta(minutes=5),
    ))
    db_session.add(LoginChallenge(
        challenge_id="new-login",
        user_id=user.id,
        otp_hash="hash",
        authentication_method="password",
        expires_at=datetime.utcnow() + timedelta(minutes=5),
    ))
    db_session.add(EmailVerificationChallenge(
        challenge_id="old-email",
        user_id=user.id,
        code_hash="hash",
        expires_at=datetime.utcnow() - timedelta(minutes=5),
    ))
    db_session.commit()
    response = client.post("/admin/cleanup/auth-challenges", headers=headers_for(admin))
    assert response.status_code == 200
    assert response.json()["login_challenges"] == 1
    assert db_session.query(LoginChallenge).filter(LoginChallenge.challenge_id == "new-login").count() == 1
    assert db_session.query(User).filter(User.username == "clean-user").count() == 1
    assert db_session.query(AuditLog).filter(AuditLog.action == "expired_auth_cleanup").count() == 1


def test_admin_can_delete_one_video_and_camera_footage(client, db_session, mock_qdrant):
    import os
    admin = add_user(db_session, "footage-admin", role="admin")
    analyst = add_user(db_session, "footage-analyst", role="analyst")
    keep_id = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    drop_id = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    other_id = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
    db_session.add_all([
        Video(id=keep_id, filename="keep.mp4", camera_id="cam 05", status="indexed"),
        Video(id=drop_id, filename="drop.mp4", camera_id="cam 05", status="indexed"),
        Video(id=other_id, filename="other.mp4", camera_id="cam 07", status="indexed"),
    ])
    db_session.add(DetectedObject(video_id=drop_id, timestamp=1, label="person", confidence=0.8))
    db_session.add(AudioTranscript(video_id=keep_id, start_time=0, end_time=1, text="keep"))
    db_session.commit()
    os.makedirs("uploads", exist_ok=True)
    for video_id in (keep_id, drop_id, other_id):
        open(f"uploads/{video_id}.mp4", "wb").close()
    vector = [0.01] * 512
    mock_qdrant.create_collection(collection_name="video_frames", vectors_config=VectorParams(size=512, distance=Distance.COSINE))
    mock_qdrant.upsert(collection_name="video_frames", points=[
        PointStruct(id=1, vector=vector, payload={"video_id": keep_id, "camera_id": "cam 05"}),
        PointStruct(id=2, vector=vector, payload={"video_id": drop_id, "camera_id": "cam 05"}),
        PointStruct(id=3, vector=vector, payload={"video_id": other_id, "camera_id": "cam 07"}),
    ])
    denied = client.delete(f"/videos/{drop_id}", headers=headers_for(analyst))
    assert denied.status_code == 403
    missing_confirm = client.delete(f"/videos/{drop_id}", headers=headers_for(admin))
    assert missing_confirm.status_code == 400
    deleted = client.delete(f"/videos/{drop_id}", params={"confirmation": drop_id}, headers=headers_for(admin))
    assert deleted.status_code == 200
    db_session.expire_all()
    assert db_session.query(Video).filter(Video.id == drop_id).count() == 0
    assert db_session.query(DetectedObject).filter(DetectedObject.video_id == drop_id).count() == 0
    assert db_session.query(Video).filter(Video.id == keep_id).count() == 1
    assert not os.path.exists(f"uploads/{drop_id}.mp4")
    assert os.path.exists(f"uploads/{keep_id}.mp4")
    footage = client.delete(
        "/videos/camera-footage",
        params={"camera_id": "cam 05", "confirmation": "DELETE cam 05"},
        headers=headers_for(admin),
    )
    assert footage.status_code == 200
    assert footage.json()["videos"] == 1
    db_session.expire_all()
    assert db_session.query(Video).filter(Video.camera_id == "cam 05").count() == 0
    assert db_session.query(Video).filter(Video.id == other_id).count() == 1
    remaining = mock_qdrant.scroll(collection_name="video_frames", limit=10)[0]
    assert [point.payload.get("camera_id") for point in remaining] == ["cam 07"]
    os.remove(f"uploads/{other_id}.mp4")


def test_admin_surface_has_no_sql_console_or_secrets(client, db_session):
    admin = add_user(db_session, "secret-admin", role="admin")
    assert client.post("/admin/sql", json={"query": "DROP TABLE users"}, headers=headers_for(admin)).status_code == 404
    overview = client.get("/admin/overview", headers=headers_for(admin))
    assert overview.status_code == 200
    blob = overview.text.lower()
    assert "database_url" not in blob
    assert "brevo" not in blob
    assert "jwt_secret" not in blob
    assert "password" not in blob
