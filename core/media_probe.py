"""Inspect a media file's streams without decoding the whole video."""

from __future__ import annotations

import glob
import json
import os
import subprocess


def find_upload(video_id: str, root: str = "uploads") -> str | None:
    matches = sorted(glob.glob(os.path.join(root, f"{video_id}.*")))
    matches = [path for path in matches if not os.path.basename(path).startswith("audio_")]
    return matches[0] if matches else None


def probe_media(path: str) -> dict:
    """Return duration, video size, and whether an audio stream exists.

    Missing ffprobe or a bad file is a probe failure, not a silent success.
    """
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,sample_rate,width,height,r_frame_rate",
        "-of",
        "json",
        path,
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        return {"ok": False, "error": "ffprobe is not installed", "audio_present": False, "cause": exc}
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "ffprobe failed").strip()
        return {"ok": False, "error": detail[-400:], "audio_present": False}
    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError:
        return {"ok": False, "error": "ffprobe returned invalid JSON", "audio_present": False}
    streams = payload.get("streams") or []
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    duration = 0.0
    try:
        duration = float((payload.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    return {
        "ok": True,
        "duration": duration,
        "audio_present": audio is not None,
        "audio_codec": audio.get("codec_name") if audio else None,
        "sample_rate": audio.get("sample_rate") if audio else None,
        "width": video.get("width") if video else None,
        "height": video.get("height") if video else None,
        "fps": video.get("r_frame_rate") if video else None,
        "video_codec": video.get("codec_name") if video else None,
    }
