from datetime import datetime

from sqlalchemy import Column, String, Float, Integer, Text, DateTime, JSON, Index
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
    hashed_password = Column(String, nullable=False)
    role = Column(String, default="viewer")  # admin | investigator | viewer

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
