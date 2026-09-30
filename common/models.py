from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, Column, ForeignKey, LargeBinary, String, Float, Integer, Text, DateTime, JSON, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR
from sqlalchemy.orm import DeclarativeBase

class Base(DeclarativeBase):
    pass

class Video(Base):
    __tablename__ = "videos"
    id = Column(String, primary_key=True, index=True)
    filename = Column(String)
    camera_id = Column(String, index=True, nullable=True)
    status = Column(String, default="processing")
    uploaded_by = Column(String, nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)
    duration_seconds = Column(Float, nullable=True)

class DetectedObject(Base):
    __tablename__ = "detected_objects"
    id = Column(Integer, primary_key=True, autoincrement=True)
    video_id = Column(String, index=True)
    timestamp = Column(Float)
    label = Column(String, index=True)
    confidence = Column(Float)

class VideoProcessingStage(Base):
    """Per-model progress for one upload. No stack traces."""

    __tablename__ = "video_processing_stages"
    id = Column(Integer, primary_key=True, autoincrement=True)
    video_id = Column(String, index=True, nullable=False)
    stage = Column(String, nullable=False)
    status = Column(String, nullable=False)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    error_code = Column(String, nullable=True)
    metric_count = Column(Integer, nullable=True)
    __table_args__ = (UniqueConstraint("video_id", "stage", name="uq_video_processing_stage"),)


class AudioTranscript(Base):
    __tablename__ = "audio_transcripts"
    id = Column(Integer, primary_key=True, autoincrement=True)
    video_id = Column(String, index=True)
    start_time = Column(Float)
    end_time = Column(Float)
    text = Column(Text)
    text_search_vector = Column(TSVECTOR)

    __table_args__ = (
        Index('ix_audio_transcripts_text_search_vector', 'text_search_vector', postgresql_using='gin'),
    )

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, unique=True, index=True, nullable=False)
    email = Column(String, unique=True, index=True, nullable=True)
    hashed_password = Column(String, nullable=False)
    full_name = Column(String, nullable=True)
    role = Column(String, default="viewer", nullable=False)  # admin | investigator | analyst | viewer
    requested_role = Column(String, nullable=True)  # viewer | analyst | investigator; never authorizes
    account_status = Column(String, default="active", index=True)  # pending_email_verification | pending_approval | active | suspended | disabled | rejected
    email_verified = Column(Boolean, default=True, nullable=False)
    email_verified_at = Column(DateTime, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    approved_by_admin_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    rejection_reason = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    last_login_at = Column(DateTime, nullable=True)
    failed_login_attempts = Column(Integer, default=0)
    locked_until = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    suspended_at = Column(DateTime, nullable=True)
    suspended_by_admin_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'investigator', 'analyst', 'viewer')", name="ck_users_role"),
        CheckConstraint(
            "requested_role IS NULL OR requested_role IN ('viewer', 'analyst', 'investigator')",
            name="ck_users_requested_role",
        ),
    )


class EmailVerificationChallenge(Base):
    __tablename__ = "email_verification_challenges"
    id = Column(Integer, primary_key=True, autoincrement=True)
    challenge_id = Column(String, unique=True, index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    code_hash = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    attempt_count = Column(Integer, default=0, nullable=False)
    resend_count = Column(Integer, default=0, nullable=False)
    last_sent_at = Column(DateTime, default=datetime.utcnow)
    verified_at = Column(DateTime, nullable=True)
    used = Column(Boolean, default=False, nullable=False)


class LoginChallenge(Base):
    __tablename__ = "login_challenges"
    id = Column(Integer, primary_key=True, autoincrement=True)
    challenge_id = Column(String, unique=True, index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    otp_hash = Column(String, nullable=False)
    authentication_method = Column(String, nullable=False)  # password | face
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    verified_at = Column(DateTime, nullable=True)
    attempt_count = Column(Integer, default=0, nullable=False)
    resend_count = Column(Integer, default=0, nullable=False)
    last_sent_at = Column(DateTime, default=datetime.utcnow)
    used = Column(Boolean, default=False, nullable=False)

class FaceProfile(Base):
    """Biometric template for operator login. Never used for evidence search."""

    __tablename__ = "face_profiles"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    embedding = Column(LargeBinary, nullable=False)
    embedding_dimension = Column(Integer, nullable=False)
    model_name = Column(String, nullable=False)
    model_version = Column(String, nullable=False)
    detector_name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    is_active = Column(Boolean, default=True, nullable=False)
    enrollment_sample_count = Column(Integer, nullable=False)
    encrypted = Column(Boolean, default=False, nullable=False)
    enrolled_by_admin_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    source_request_id = Column(String, nullable=True)


class FaceEnrollmentRequest(Base):
    """Pending operator Face ID request. The template is inactive until an admin approves it."""

    __tablename__ = "face_enrollment_requests"
    id = Column(Integer, primary_key=True, autoincrement=True)
    request_id = Column(String, unique=True, index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    status = Column(String, default="pending", index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    reviewed_at = Column(DateTime, nullable=True)
    reviewed_by_admin_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    rejection_reason = Column(Text, nullable=True)
    consent_confirmed = Column(Boolean, default=False, nullable=False)
    sample_count = Column(Integer, default=0, nullable=False)
    embedding = Column(LargeBinary, nullable=True)
    embedding_dimension = Column(Integer, nullable=True)
    model_name = Column(String, nullable=True)
    model_version = Column(String, nullable=True)
    detector_name = Column(String, nullable=True)
    encrypted = Column(Boolean, default=False, nullable=False)


class FaceEnrollmentSample(Base):
    __tablename__ = "face_enrollment_samples"
    id = Column(Integer, primary_key=True, autoincrement=True)
    request_pk = Column(Integer, ForeignKey("face_enrollment_requests.id", ondelete="CASCADE"), index=True, nullable=False)
    sample_index = Column(Integer, nullable=False)
    storage_path = Column(String, nullable=False)
    checksum = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    deleted_at = Column(DateTime, nullable=True)


class Camera(Base):
    """Registered evidence source. This is not a biometric identity record."""

    __tablename__ = "cameras"
    id = Column(Integer, primary_key=True, autoincrement=True)
    camera_id = Column(String, unique=True, index=True, nullable=False)
    name = Column(String, nullable=False, index=True)
    description = Column(Text, nullable=True)
    location_label = Column(String, nullable=True)
    status = Column(String, default="active", index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(String, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)


class UserCameraAccess(Base):
    __tablename__ = "user_camera_access"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    camera_id = Column(Integer, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True)
    permission = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "camera_id", name="uq_user_camera_access"),
    )


class DeletedAccountTombstone(Base):
    """Lookup record for a removed operator. It is not an account and holds no secrets."""

    __tablename__ = "deleted_account_tombstones"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username_fingerprint = Column(String, index=True, nullable=False)
    email_fingerprint = Column(String, index=True, nullable=True)
    deleted_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    deleted_by_admin_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_by_username = Column(String, nullable=True)
    original_role = Column(String, nullable=True)
    superseded_at = Column(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True)
    action = Column(String, index=True)  # login | upload | search | user_create
    detail = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

class VideoEvent(Base):
    __tablename__ = "video_events"
    id = Column(Integer, primary_key=True, autoincrement=True)
    video_id = Column(String, index=True)
    camera_id = Column(String, index=True)
    start_time = Column(Float)
    end_time = Column(Float)
    clip_centroids = Column(ARRAY(Float))
    yolo_tags = Column(JSON)

class CameraTransition(Base):
    __tablename__ = "camera_transitions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    source_camera_id = Column(String, index=True)
    target_camera_id = Column(String, index=True)
    avg_transit_seconds = Column(Float)
    transit_probability = Column(Float)


class UserScope(Base):
    """Camera or case grant. Empty grants mean the existing global-role access."""

    __tablename__ = "user_scopes"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    scope_type = Column(String, index=True, nullable=False)  # camera | case
    scope_id = Column(String, index=True, nullable=False)


class SavedSearch(Base):
    __tablename__ = "saved_searches"
    id = Column(Integer, primary_key=True, autoincrement=True)
    search_id = Column(String, unique=True, index=True, nullable=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True)
    username = Column(String, index=True, nullable=False)
    name = Column(String, nullable=True)
    query_text = Column(Text, nullable=False)
    camera_id = Column(String, nullable=True)
    object_label = Column(String, nullable=True)
    start_ts = Column(Float, nullable=True)
    end_ts = Column(Float, nullable=True)
    reranker_backend = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, nullable=True)


class ClipBookmark(Base):
    __tablename__ = "clip_bookmarks"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    video_id = Column(String, index=True, nullable=False)
    camera_id = Column(String, nullable=True)
    start_ts = Column(Float, nullable=False)
    end_ts = Column(Float, nullable=False)
    source_ts = Column(Float, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class EvidenceNote(Base):
    """Operator note tied to one video and one normalized timestamp. Not an AI observation."""

    __tablename__ = "evidence_notes"
    id = Column(Integer, primary_key=True, autoincrement=True)
    note_id = Column(String, unique=True, index=True, nullable=False)
    video_id = Column(String, ForeignKey("videos.id", ondelete="CASCADE"), index=True, nullable=False)
    timestamp_seconds = Column(Float, nullable=False, index=True)
    title = Column(String, nullable=True)
    content = Column(Text, nullable=False)
    created_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True)
    created_by_username = Column(String, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)
    deleted_at = Column(DateTime, nullable=True)
    deleted_by_username = Column(String, nullable=True)
    __table_args__ = (
        Index("ix_evidence_notes_video_time", "video_id", "timestamp_seconds"),
    )


class ReviewNote(Base):
    """Private review note. Not evidence metadata and not an investigative conclusion."""

    __tablename__ = "review_notes"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    video_id = Column(String, index=True, nullable=False)
    timestamp = Column(Float, nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class ComparisonSession(Base):
    __tablename__ = "comparison_sessions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    left_video_id = Column(String, nullable=False)
    left_camera_id = Column(String, nullable=True)
    left_start_ts = Column(Float, nullable=False)
    left_end_ts = Column(Float, nullable=False)
    left_source_ts = Column(Float, nullable=False)
    right_video_id = Column(String, nullable=False)
    right_camera_id = Column(String, nullable=True)
    right_start_ts = Column(Float, nullable=False)
    right_end_ts = Column(Float, nullable=False)
    right_source_ts = Column(Float, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class UserPermissionGrant(Base):
    """Explicit permission outside a role. Delete permissions are never stored here."""

    __tablename__ = "user_permission_grants"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    permission = Column(String, index=True, nullable=False)


class PersonObservation(Base):
    """Human observation linked to source evidence. Never an automatic identity."""

    __tablename__ = "person_observations"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    video_id = Column(String, index=True, nullable=False)
    camera_id = Column(String, nullable=True)
    case_id = Column(String, index=True, nullable=False)
    start_ts = Column(Float, nullable=False)
    end_ts = Column(Float, nullable=False)
    body = Column(Text, nullable=False)
    status = Column(String, default="unreviewed", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    reviewed_at = Column(DateTime, nullable=True)


class CaseNote(Base):
    __tablename__ = "case_notes"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    case_id = Column(String, index=True, nullable=False)
    video_id = Column(String, nullable=True)
    timestamp = Column(Float, nullable=True)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class CaseTimelineClip(Base):
    __tablename__ = "case_timeline_clips"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    case_id = Column(String, index=True, nullable=False)
    video_id = Column(String, index=True, nullable=False)
    camera_id = Column(String, nullable=True)
    start_ts = Column(Float, nullable=False)
    end_ts = Column(Float, nullable=False)
    source_ts = Column(Float, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class EvidenceExport(Base):
    __tablename__ = "evidence_exports"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    video_id = Column(String, index=True, nullable=False)
    camera_id = Column(String, nullable=True)
    case_id = Column(String, index=True, nullable=False)
    reason = Column(Text, nullable=False)
    start_ts = Column(Float, nullable=False)
    end_ts = Column(Float, nullable=False)
    source_ts = Column(Float, nullable=False)
    status = Column(String, index=True, nullable=False)
    watermark = Column(Text, nullable=True)
    content_hash = Column(String, nullable=True)
    artifact_path = Column(String, nullable=True)
    download_token = Column(String, nullable=True)
    token_used = Column(Boolean, default=False, nullable=False)
    export_original = Column(Boolean, default=False, nullable=False)
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class CaseReport(Base):
    __tablename__ = "case_reports"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    case_id = Column(String, index=True, nullable=False)
    watermark = Column(Text, nullable=False)
    content_hash = Column(String, nullable=True)
    artifact_path = Column(String, nullable=True)
    manifest_json = Column(Text, nullable=False)
    download_token = Column(String, nullable=True)
    token_used = Column(Boolean, default=False, nullable=False)
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class MetadataRevision(Base):
    """Append-only metadata correction. The source video row is not overwritten."""

    __tablename__ = "metadata_revisions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, index=True, nullable=False)
    video_id = Column(String, index=True, nullable=False)
    field_name = Column(String, nullable=False)
    original_value = Column(Text, nullable=True)
    proposed_value = Column(Text, nullable=False)
    reason = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class FaceReconstructionJob(Base):
    """Monocular 3D face-track geometry. This is not an identity record."""

    __tablename__ = "face_reconstruction_jobs"
    id = Column(String, primary_key=True)
    public_code = Column(String, unique=True, index=True, nullable=False)
    video_id = Column(String, index=True, nullable=False)
    track_label = Column(String, nullable=False, default="01")
    status = Column(String, index=True, nullable=False, default="queued")
    stage = Column(String, nullable=False, default="queued")
    requested_by = Column(String, nullable=False)
    quality_score = Column(Float, nullable=True)
    quality_label = Column(String, nullable=True)
    shape_consistency = Column(Float, nullable=True)
    shape_consistency_label = Column(String, nullable=True)
    pose_coverage = Column(String, nullable=True)
    error_code = Column(String, nullable=True)
    error_message = Column(Text, nullable=True)
    summary_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
