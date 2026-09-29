from datetime import datetime

from sqlalchemy import Boolean, Column, ForeignKey, LargeBinary, String, Float, Integer, Text, DateTime, JSON, Index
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

class DetectedObject(Base):
    __tablename__ = "detected_objects"
    id = Column(Integer, primary_key=True, autoincrement=True)
    video_id = Column(String, index=True)
    timestamp = Column(Float)
    label = Column(String, index=True)
    confidence = Column(Float)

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
    role = Column(String, default="viewer")  # admin | investigator | analyst | viewer
    account_status = Column(String, default="active", index=True)  # pending_email_verification | pending_approval | active | suspended | disabled
    email_verified = Column(Boolean, default=True, nullable=False)
    email_verified_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    last_login_at = Column(DateTime, nullable=True)
    failed_login_attempts = Column(Integer, default=0)
    locked_until = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)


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
    username = Column(String, index=True, nullable=False)
    query_text = Column(Text, nullable=False)
    camera_id = Column(String, nullable=True)
    object_label = Column(String, nullable=True)
    start_ts = Column(Float, nullable=True)
    end_ts = Column(Float, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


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
