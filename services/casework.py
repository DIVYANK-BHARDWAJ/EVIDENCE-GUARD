"""Analyst casework: observations, watermarked exports, and case reports.

These helpers never modify source video files or overwrite evidence metadata.
"""

import csv
import glob
import hashlib
import io
import json
import os
import secrets
import subprocess
import uuid
import zipfile
from datetime import datetime, timedelta

from api.access import camera_is_authorized, case_is_authorized
from api.auth import log_action
from api.pdf_text import build_text_pdf
from api.permissions import user_has_permission
from common.models import (
    AudioTranscript,
    CaseNote,
    CaseReport,
    CaseTimelineClip,
    DetectedObject,
    EvidenceExport,
    MetadataRevision,
    PersonObservation,
    User,
    UserPermissionGrant,
    Video,
)

AI_DISCLAIMER = (
    "AI results are candidate retrieval aids and require human review. "
    "The system does not assign a confirmed identity."
)
OBSERVATION_STATUSES = ("unreviewed", "confirmed_observation", "rejected")
EXPORT_POLICY = (
    "This export is watermarked, limited to evidence you are authorized to view, "
    "and does not modify the source file. A confirmed observation is not a confirmed identity."
)
EXPORT_ROOT = os.path.abspath(os.path.join("uploads", "exports"))
REPORT_ROOT = os.path.abspath(os.path.join("uploads", "reports"))


class CaseworkError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def watermark_line(username: str, case_id: str, video_id: str, when: datetime | None = None) -> str:
    stamp = (when or datetime.utcnow()).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"WATERMARK {username} | {stamp} | CASE {case_id} | VIDEO {video_id}"


def _require(db, user: User, permission: str, deny_action: str | None = None) -> None:
    if user_has_permission(db, user, permission):
        return
    if deny_action:
        log_action(db, user.username, deny_action, f"missing {permission}")
    raise CaseworkError(403, f"Missing permission: {permission}")


def _video_or_error(db, user: User, video_id: str) -> Video:
    video = db.query(Video).filter(Video.id == video_id).first()
    if video is None:
        raise CaseworkError(404, "Video not found")
    if not camera_is_authorized(db, user, video.camera_id):
        raise CaseworkError(403, "Not authorized for this camera")
    return video


def _require_case(db, user: User, case_id: str) -> str:
    case_id = (case_id or "").strip()
    if not case_id:
        raise CaseworkError(400, "A case or incident reference is required")
    if not case_is_authorized(db, user, case_id):
        raise CaseworkError(403, "Not authorized for this case")
    return case_id


def build_match_signals(db, user: User, video: Video, timestamp: float, duration: float = 0.0) -> dict:
    detections = (
        db.query(DetectedObject)
        .filter(DetectedObject.video_id == video.id)
        .all()
    )
    nearby = [
        {"label": row.label, "timestamp": row.timestamp, "confidence": row.confidence}
        for row in detections
        if row.timestamp is not None and abs(row.timestamp - timestamp) <= 2.0
    ]
    transcripts = (
        db.query(AudioTranscript)
        .filter(AudioTranscript.video_id == video.id)
        .all()
    )
    terms = []
    for row in transcripts:
        start = row.start_time or 0.0
        end = row.end_time if row.end_time is not None else start
        if start <= timestamp <= end or abs(start - timestamp) <= 2.0:
            terms.append({"start_time": start, "end_time": end, "text": row.text})
    face_enabled = os.getenv("FACE_MATCH_CANDIDATE_ENABLED", "").lower() in {"1", "true", "yes"}
    extended = user_has_permission(db, user, "observation.review")
    payload = {
        "video_id": video.id,
        "camera_id": video.camera_id,
        "source_timestamp": timestamp,
        "duration": duration,
        "identity_inference": False,
        "confirmed_identity": False,
        "disclaimer": AI_DISCLAIMER,
        "signals": {
            "time": timestamp,
            "camera_id": video.camera_id,
            "object_detections": nearby,
            "transcript_terms": terms,
        },
    }
    if extended:
        payload["signals"]["route_clue"] = video.camera_id
        payload["signals"]["appearance_clues"] = [item["label"] for item in nearby]
        payload["signals"]["face_match_candidate_enabled"] = face_enabled
        payload["signals"]["face_match_candidate_score"] = None
        payload["signals"]["face_match_note"] = (
            "Face-match candidate scoring is enabled, but a score is never a confirmed identity."
            if face_enabled
            else "Face-match candidate scoring is not enabled."
        )
    return payload


def create_observation(db, user: User, body: dict) -> dict:
    _require(db, user, "observation.create")
    case_id = _require_case(db, user, body.get("case_id") or "")
    video = _video_or_error(db, user, body["video_id"])
    start_ts = float(body["start_ts"])
    end_ts = float(body["end_ts"])
    if end_ts <= start_ts:
        raise CaseworkError(400, "Observation time range needs a positive duration")
    text = (body.get("body") or "").strip()
    if not text:
        raise CaseworkError(400, "Observation text is required")
    status = body.get("status") or "unreviewed"
    if status not in OBSERVATION_STATUSES:
        raise CaseworkError(400, "Status must be unreviewed, confirmed_observation, or rejected")
    row = PersonObservation(
        username=user.username,
        video_id=video.id,
        camera_id=video.camera_id,
        case_id=case_id,
        start_ts=start_ts,
        end_ts=end_ts,
        body=text,
        status=status,
        reviewed_at=datetime.utcnow() if status != "unreviewed" else None,
    )
    db.add(row)
    db.flush()
    log_action(
        db,
        user.username,
        "observation_create",
        f"id={row.id} video={video.id} case={case_id} status={status}",
    )
    return _observation_payload(row)


def review_observation(db, user: User, observation_id: int, status: str) -> dict:
    _require(db, user, "observation.review")
    if status not in OBSERVATION_STATUSES:
        raise CaseworkError(400, "Status must be unreviewed, confirmed_observation, or rejected")
    row = db.query(PersonObservation).filter(PersonObservation.id == observation_id).first()
    if row is None:
        raise CaseworkError(404, "Observation not found")
    video = _video_or_error(db, user, row.video_id)
    if not case_is_authorized(db, user, row.case_id):
        raise CaseworkError(403, "Not authorized for this case")
    row.status = status
    row.reviewed_at = datetime.utcnow()
    row.camera_id = video.camera_id
    log_action(db, user.username, "observation_review", f"id={row.id} status={status}")
    return _observation_payload(row)


def list_observations(db, user: User, case_id: str | None = None) -> dict:
    _require(db, user, "observation.review")
    rows = db.query(PersonObservation).order_by(PersonObservation.created_at.desc()).all()
    visible = []
    for row in rows:
        if case_id and row.case_id != case_id:
            continue
        if not case_is_authorized(db, user, row.case_id):
            continue
        video = db.query(Video).filter(Video.id == row.video_id).first()
        if video is None or not camera_is_authorized(db, user, video.camera_id):
            continue
        visible.append(_observation_payload(row))
    return {
        "identity_inference": False,
        "confirmed_identity": False,
        "disclaimer": AI_DISCLAIMER,
        "observations": visible,
    }


def _observation_payload(row: PersonObservation) -> dict:
    return {
        "id": row.id,
        "video_id": row.video_id,
        "camera_id": row.camera_id,
        "case_id": row.case_id,
        "start_ts": row.start_ts,
        "end_ts": row.end_ts,
        "body": row.body,
        "status": row.status,
        "identity_inference": False,
        "confirmed_identity": False,
        "disclaimer": AI_DISCLAIMER,
        "metadata_modified": False,
    }


def create_case_note(db, user: User, case_id: str, body: dict) -> dict:
    _require(db, user, "case.note.create")
    case_id = _require_case(db, user, case_id)
    text = (body.get("body") or "").strip()
    if not text:
        raise CaseworkError(400, "Case note text is required")
    video_id = body.get("video_id")
    if video_id:
        _video_or_error(db, user, video_id)
    row = CaseNote(
        username=user.username,
        case_id=case_id,
        video_id=video_id,
        timestamp=body.get("timestamp"),
        body=text,
    )
    db.add(row)
    db.flush()
    log_action(db, user.username, "case_note", f"id={row.id} case={case_id}")
    return {"id": row.id, "case_id": case_id, "metadata_modified": False}


def attach_timeline_clip(db, user: User, case_id: str, body: dict) -> dict:
    _require(db, user, "case.note.create")
    case_id = _require_case(db, user, case_id)
    video = _video_or_error(db, user, body["video_id"])
    start_ts = float(body["start_ts"])
    end_ts = float(body["end_ts"])
    if end_ts <= start_ts:
        raise CaseworkError(400, "Timeline clip needs a positive duration")
    row = CaseTimelineClip(
        username=user.username,
        case_id=case_id,
        video_id=video.id,
        camera_id=video.camera_id,
        start_ts=start_ts,
        end_ts=end_ts,
        source_ts=float(body["source_ts"]),
    )
    db.add(row)
    db.flush()
    log_action(db, user.username, "case_timeline", f"id={row.id} case={case_id} video={video.id}")
    return {
        "id": row.id,
        "case_id": case_id,
        "video_id": video.id,
        "camera_id": video.camera_id,
        "metadata_modified": False,
    }


def _source_path(video_id: str) -> str | None:
    matches = glob.glob(os.path.join("uploads", f"{video_id}.*"))
    return matches[0] if matches else None


def _cut_timestamped_clip(video_id: str, start_ts: float, end_ts: float) -> bytes:
    """Cut the requested window, reusing the playback clip cache when it already exists."""
    source = _source_path(video_id)
    if not source:
        raise CaseworkError(404, "Raw video file not found")
    start = max(0.0, float(start_ts))
    duration = float(end_ts) - start
    if duration <= 0:
        raise CaseworkError(400, "Export clip needs a positive duration")
    cache_dir = os.path.abspath(os.path.join("uploads", "cache"))
    os.makedirs(cache_dir, exist_ok=True)
    cache_path = os.path.join(cache_dir, f"{video_id}_{start:.2f}_{duration:.2f}.mp4")
    if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 0:
        with open(cache_path, "rb") as handle:
            return handle.read()
    tmp_path = f"{cache_path}.{uuid.uuid4().hex}.part"
    command = [
        "ffmpeg", "-y",
        "-ss", str(start),
        "-i", source,
        "-t", str(duration),
        "-c:v", "libx264",
        "-c:a", "aac",
        "-preset", "superfast",
        "-movflags", "+faststart",
        "-f", "mp4",
        tmp_path,
    ]
    try:
        completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if completed.returncode != 0 or not os.path.isfile(tmp_path):
            print(f"FFmpeg error: {completed.stderr.decode(errors='replace').strip()}")
            raise CaseworkError(500, "Failed to cut the timestamped clip")
        os.replace(tmp_path, cache_path)
        with open(cache_path, "rb") as handle:
            return handle.read()
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _safe_under(root: str, path: str) -> str:
    full = os.path.abspath(path)
    if os.path.commonpath([root, full]) != root or not os.path.isfile(full):
        raise CaseworkError(404, "Export artifact not found")
    return full


def create_export(db, user: User, body: dict) -> dict:
    export_original = bool(body.get("export_original"))
    if not user_has_permission(db, user, "evidence.export_clip"):
        log_action(db, user.username, "export_denied", "missing evidence.export_clip")
        raise CaseworkError(403, "Missing permission: evidence.export_clip")

    reason = (body.get("reason") or "").strip()
    if len(reason) < 3:
        raise CaseworkError(400, "An export reason is required")
    try:
        case_id = _require_case(db, user, body.get("case_id") or "")
    except CaseworkError as exc:
        if exc.status_code == 403:
            log_action(db, user.username, "export_denied", f"case={body.get('case_id')}")
        raise

    video = None
    try:
        video = _video_or_error(db, user, body["video_id"])
    except CaseworkError as exc:
        if exc.status_code == 403:
            log_action(db, user.username, "export_denied", f"video={body.get('video_id')} camera")
        raise

    start_ts = float(body["start_ts"])
    end_ts = float(body["end_ts"])
    source_ts = float(body["source_ts"])
    if end_ts <= start_ts:
        raise CaseworkError(400, "Export clip needs a positive duration")

    hours = int(body.get("expires_in_hours") or 24)
    if hours < 1 or hours > 168:
        raise CaseworkError(400, "Export expiry must be between 1 and 168 hours")

    stamp = datetime.utcnow()
    mark = watermark_line(user.username, case_id, video.id, stamp)
    row = EvidenceExport(
        username=user.username,
        video_id=video.id,
        camera_id=video.camera_id,
        case_id=case_id,
        reason=reason,
        start_ts=start_ts,
        end_ts=end_ts,
        source_ts=source_ts,
        status="requested",
        watermark=mark,
        download_token=secrets.token_urlsafe(24),
        token_used=False,
        export_original=export_original,
        expires_at=stamp + timedelta(hours=hours),
    )
    db.add(row)
    db.flush()
    log_action(db, user.username, "export_requested", f"id={row.id} video={video.id} case={case_id}")

    if export_original and not user_has_permission(db, user, "evidence.export_original"):
        row.status = "denied"
        log_action(db, user.username, "export_denied", f"id={row.id} missing evidence.export_original")
        raise CaseworkError(403, "Missing permission: evidence.export_original")

    row.status = "approved"
    log_action(db, user.username, "export_approved", f"id={row.id} video={video.id} case={case_id}")

    os.makedirs(EXPORT_ROOT, exist_ok=True)
    artifact = os.path.join(EXPORT_ROOT, f"{row.id}.zip")
    source = _source_path(video.id)
    clip_bytes = _cut_timestamped_clip(video.id, start_ts, end_ts)
    with zipfile.ZipFile(artifact, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr(
            "report.txt",
            "\n".join([
                mark,
                f"ANALYST {user.username}",
                f"EXPORTED {stamp.strftime('%Y-%m-%dT%H:%M:%SZ')}",
                f"CASE {case_id}",
                f"VIDEO {video.id}",
                f"CAMERA {video.camera_id or ''}",
                f"TIMESTAMP {source_ts}",
                f"RANGE {start_ts}-{end_ts}",
                f"REASON {reason}",
                "CLIP clip.mp4",
                EXPORT_POLICY,
                AI_DISCLAIMER,
            ]),
        )
        package.writestr("clip.mp4", clip_bytes)
        if export_original and source:
            package.write(source, arcname=os.path.basename(source))
    digest = hashlib.sha256(open(artifact, "rb").read()).hexdigest()
    row.artifact_path = artifact
    row.content_hash = digest
    row.status = "generated"
    log_action(db, user.username, "export_generated", f"id={row.id} sha256={digest} video={video.id}")
    return {
        "id": row.id,
        "status": row.status,
        "video_id": video.id,
        "camera_id": video.camera_id,
        "case_id": case_id,
        "source_timestamp": source_ts,
        "watermark": mark,
        "content_hash": digest,
        "expires_at": row.expires_at.isoformat() + "Z",
        "download_path": f"/review/exports/{row.id}/download?token={row.download_token}",
        "policy": EXPORT_POLICY,
        "identity_inference": False,
        "confirmed_identity": False,
        "metadata_modified": False,
        "source_modified": False,
    }


def download_export(db, user: User, export_id: int, token: str) -> str:
    _require(db, user, "evidence.export_clip", deny_action="export_denied")
    row = db.query(EvidenceExport).filter(EvidenceExport.id == export_id).first()
    if row is None or row.username != user.username:
        raise CaseworkError(404, "Export not found")
    if row.expires_at and row.expires_at < datetime.utcnow():
        row.status = "expired"
        log_action(db, user.username, "export_expired", f"id={row.id}")
        raise CaseworkError(410, "Export link has expired")
    if row.token_used or row.status == "downloaded":
        raise CaseworkError(410, "Export link has already been used")
    if not token or token != row.download_token or row.status != "generated":
        log_action(db, user.username, "export_denied", f"id={row.id} download")
        raise CaseworkError(403, "Export download was denied")
    path = _safe_under(EXPORT_ROOT, row.artifact_path or "")
    row.token_used = True
    row.status = "downloaded"
    log_action(db, user.username, "export_downloaded", f"id={row.id} sha256={row.content_hash}")
    return path


def _authorized_case_videos(db, user: User, case_id: str, requested_ids: list[str]) -> list[Video]:
    if requested_ids:
        videos = []
        for video_id in requested_ids:
            videos.append(_video_or_error(db, user, video_id))
        return videos
    ids = set()
    for row in db.query(PersonObservation).filter(PersonObservation.case_id == case_id).all():
        ids.add(row.video_id)
    for row in db.query(CaseTimelineClip).filter(CaseTimelineClip.case_id == case_id).all():
        ids.add(row.video_id)
    videos = []
    for video_id in ids:
        video = db.query(Video).filter(Video.id == video_id).first()
        if video is not None and camera_is_authorized(db, user, video.camera_id):
            videos.append(video)
    return videos


def generate_report(db, user: User, body: dict) -> dict:
    if not user_has_permission(db, user, "report.generate"):
        log_action(db, user.username, "report_denied", "missing report.generate")
        raise CaseworkError(403, "Missing permission: report.generate")
    case_id = _require_case(db, user, body.get("case_id") or "")
    requested = list(body.get("video_ids") or [])
    try:
        videos = _authorized_case_videos(db, user, case_id, requested)
    except CaseworkError as exc:
        if exc.status_code == 403:
            log_action(db, user.username, "report_denied", f"case={case_id}")
        raise

    observations = []
    for row in db.query(PersonObservation).filter(PersonObservation.case_id == case_id).all():
        if any(video.id == row.video_id for video in videos) or (
            not requested and camera_is_authorized(db, user, row.camera_id)
        ):
            if any(video.id == row.video_id for video in videos):
                observations.append(row)

    exports = (
        db.query(EvidenceExport)
        .filter(EvidenceExport.case_id == case_id, EvidenceExport.username == user.username)
        .all()
    )
    export_refs = [
        {"id": item.id, "video_id": item.video_id, "status": item.status, "content_hash": item.content_hash}
        for item in exports
        if item.status in {"generated", "downloaded", "approved"}
    ]
    stamp = datetime.utcnow()
    video_label = videos[0].id if videos else "none"
    mark = watermark_line(user.username, case_id, video_label, stamp)
    signal_blocks = []
    for video in videos:
        signal_blocks.append(build_match_signals(db, user, video, 0.0))

    manifest = {
        "case_id": case_id,
        "generated_by": user.username,
        "generated_at": stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "watermark": mark,
        "disclaimer": AI_DISCLAIMER,
        "videos": [
            {
                "video_id": video.id,
                "camera_id": video.camera_id,
                "clip_reference": f"/videos/{video.id}/clip",
            }
            for video in videos
        ],
        "observations": [
            {
                "id": row.id,
                "video_id": row.video_id,
                "camera_id": row.camera_id,
                "start_ts": row.start_ts,
                "end_ts": row.end_ts,
                "status": row.status,
                "body": row.body,
            }
            for row in observations
        ],
        "search_signals": signal_blocks,
        "export_audit": export_refs,
        "evidence_hashes": [item["content_hash"] for item in export_refs if item["content_hash"]],
        "identity_inference": False,
        "confirmed_identity": False,
    }
    lines = [
        "EvidenceGuard case report",
        mark,
        f"Case / incident: {case_id}",
        f"Generated by: {user.username}",
        f"Generated at: {manifest['generated_at']}",
        AI_DISCLAIMER,
        "Selected videos:",
    ]
    if not videos:
        lines.append("No authorized videos were attached to this case.")
    for video in videos:
        lines.append(
            f"Video {video.id} camera {video.camera_id or '-'} clip /videos/{video.id}/clip"
        )
    lines.append("Reviewed observations:")
    if not observations:
        lines.append("No reviewed observations in scope.")
    for row in observations:
        lines.append(
            f"Observation {row.id} status {row.status} video {row.video_id} "
            f"camera {row.camera_id or '-'} {row.start_ts}-{row.end_ts} {row.body}"
        )
    lines.append("Search and result explanation signals are candidate clues only.")
    for block in signal_blocks:
        signals = block["signals"]
        lines.append(
            f"Signals video {block['video_id']} camera {block['camera_id']} "
            f"objects {len(signals.get('object_detections') or [])} "
            f"transcripts {len(signals.get('transcript_terms') or [])}"
        )
    lines.append("Export audit references:")
    if not export_refs:
        lines.append("No export audit reference for this case yet.")
    for item in export_refs:
        lines.append(f"Export {item['id']} status {item['status']} sha256 {item['content_hash']}")
    lines.append("Evidence hashes:")
    lines.extend(manifest["evidence_hashes"] or ["No evidence hash recorded yet."])
    pdf = build_text_pdf(lines)
    digest = hashlib.sha256(pdf).hexdigest()
    os.makedirs(REPORT_ROOT, exist_ok=True)
    row = CaseReport(
        username=user.username,
        case_id=case_id,
        watermark=mark,
        content_hash=digest,
        manifest_json=json.dumps(manifest),
        download_token=secrets.token_urlsafe(24),
        token_used=False,
        expires_at=stamp + timedelta(hours=int(body.get("expires_in_hours") or 24)),
    )
    db.add(row)
    db.flush()
    artifact = os.path.join(REPORT_ROOT, f"{row.id}.pdf")
    with open(artifact, "wb") as handle:
        handle.write(pdf)
    row.artifact_path = artifact
    log_action(db, user.username, "report_generated", f"id={row.id} case={case_id} sha256={digest}")
    return {
        "id": row.id,
        "case_id": case_id,
        "watermark": mark,
        "content_hash": digest,
        "generated_by": user.username,
        "download_path": f"/review/reports/{row.id}/download?token={row.download_token}",
        "disclaimer": AI_DISCLAIMER,
        "identity_inference": False,
        "confirmed_identity": False,
        "metadata_modified": False,
        "source_modified": False,
    }


def download_report(db, user: User, report_id: int, token: str, fmt: str) -> tuple[bytes, str, str]:
    _require(db, user, "report.download")
    row = db.query(CaseReport).filter(CaseReport.id == report_id).first()
    if row is None or row.username != user.username:
        raise CaseworkError(404, "Report not found")
    if row.expires_at and row.expires_at < datetime.utcnow():
        log_action(db, user.username, "report_expired", f"id={row.id}")
        raise CaseworkError(410, "Report link has expired")
    if not token or token != row.download_token:
        log_action(db, user.username, "report_denied", f"id={row.id} download")
        raise CaseworkError(403, "Report download was denied")
    if fmt not in {"pdf", "json", "csv"}:
        raise CaseworkError(400, "Report format must be pdf, json, or csv")
    manifest = json.loads(row.manifest_json)
    if fmt == "pdf":
        path = _safe_under(REPORT_ROOT, row.artifact_path or "")
        payload = open(path, "rb").read()
        media = "application/pdf"
        filename = f"case-report-{row.id}.pdf"
    elif fmt == "json":
        payload = json.dumps(manifest, indent=2).encode("utf-8")
        media = "application/json"
        filename = f"case-report-{row.id}.json"
    else:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["watermark", row.watermark])
        writer.writerow(["disclaimer", AI_DISCLAIMER])
        writer.writerow(["case_id", "video_id", "camera_id", "observation_status", "evidence_hash"])
        hashes = manifest.get("evidence_hashes") or [""]
        observations = manifest.get("observations") or []
        videos = manifest.get("videos") or []
        if observations:
            for index, item in enumerate(observations):
                writer.writerow([
                    item.get("case_id") or manifest["case_id"],
                    item.get("video_id"),
                    item.get("camera_id"),
                    item.get("status"),
                    hashes[index] if index < len(hashes) else "",
                ])
        else:
            for video in videos:
                writer.writerow([manifest["case_id"], video.get("video_id"), video.get("camera_id"), "", hashes[0] if hashes else ""])
        payload = buffer.getvalue().encode("utf-8")
        media = "text/csv"
        filename = f"case-report-{row.id}.csv"
    log_action(db, user.username, "report_downloaded", f"id={row.id} format={fmt} sha256={row.content_hash}")
    return payload, media, filename


def propose_metadata_revision(db, user: User, body: dict) -> dict:
    _require(db, user, "observation.create")
    video = _video_or_error(db, user, body["video_id"])
    field_name = (body.get("field_name") or "").strip()
    if field_name not in {"camera_id", "filename"}:
        raise CaseworkError(400, "Only camera_id or filename can be proposed for revision")
    proposed = (body.get("proposed_value") or "").strip()
    reason = (body.get("reason") or "").strip()
    if not proposed or not reason:
        raise CaseworkError(400, "A proposed value and reason are required")
    original = getattr(video, field_name)
    row = MetadataRevision(
        username=user.username,
        video_id=video.id,
        field_name=field_name,
        original_value=None if original is None else str(original),
        proposed_value=proposed,
        reason=reason,
    )
    db.add(row)
    db.flush()
    log_action(db, user.username, "metadata_revision", f"id={row.id} video={video.id} field={field_name}")
    return {
        "id": row.id,
        "video_id": video.id,
        "field_name": field_name,
        "original_value": row.original_value,
        "proposed_value": proposed,
        "metadata_modified": False,
    }


def grant_permission(db, admin: User, username: str, permission: str) -> dict:
    _require(db, admin, "user.manage")
    if permission not in {"evidence.export_original"} or "delete" in permission:
        raise CaseworkError(400, "That permission cannot be granted")
    target = db.query(User).filter(User.username == username).first()
    if target is None:
        raise CaseworkError(404, "User not found")
    existing = (
        db.query(UserPermissionGrant)
        .filter(UserPermissionGrant.username == username, UserPermissionGrant.permission == permission)
        .first()
    )
    if existing is None:
        db.add(UserPermissionGrant(username=username, permission=permission))
        db.flush()
    log_action(db, admin.username, "permission_grant", f"user={username} permission={permission}")
    return {"username": username, "permission": permission}


def authorization_snapshot(db, user: User) -> dict:
    from api.access import camera_ids_for_user, case_ids_for_user
    from api.permissions import ROLE_PERMISSIONS

    granted = [
        row.permission
        for row in db.query(UserPermissionGrant).filter(UserPermissionGrant.username == user.username).all()
        if "delete" not in row.permission
    ]
    permissions = sorted(set(ROLE_PERMISSIONS.get(user.role, ())) | set(granted))
    cameras = camera_ids_for_user(db, user)
    cases = case_ids_for_user(db, user)
    return {
        "username": user.username,
        "role": user.role,
        "permissions": permissions,
        "cameras": None if cameras is None else sorted(cameras),
        "cases": None if cases is None else sorted(cases),
        "can_export": "evidence.export_clip" in permissions,
        "can_export_original": "evidence.export_original" in permissions,
        "can_report": "report.generate" in permissions,
    }
