"""MCP server exposing the video search system as agent-callable tools.

This mirrors NVIDIA's VSS blueprint, which exposes its search agent over the
Model Context Protocol (MCP). Agent hosts (Claude Desktop, IDE agents, etc.)
connect over stdio and can call:

  * ``search_videos``   — hybrid semantic + lexical video-segment search.
  * ``list_cameras``    — distinct camera ids known to the system.
  * ``summarize_video`` — timeline summary of a video's indexed activity.

The tool logic is intentionally thin: it opens a DB session + qdrant client the
same way the HTTP API does (via ``common.database`` accessors) and delegates the
actual retrieval to :func:`core.search.search_segments`.

Run it with::

    python -m mcp_server.server
"""
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import FastMCP

# Import the accessors lazily-friendly: these are cheap module-level imports and
# do NOT trigger model/DB connections until a tool is actually called.
from common.database import SessionLocal, get_qdrant_client


def _authorized_user(db, username: str, permission: str):
    """Load an operator and enforce an explicit permission for an MCP tool call."""
    from api.permissions import user_has_permission
    from common.models import User

    if not username or not str(username).strip():
        raise PermissionError("actor_username is required")
    user = db.query(User).filter(User.username == username).first()
    if user is None or not user_has_permission(db, user, permission):
        raise PermissionError(f"Missing permission: {permission}")
    return user


def run_search(
    query: str,
    camera_id: Optional[str] = None,
    start_ts: Optional[float] = None,
    end_ts: Optional[float] = None,
    object_label: Optional[str] = None,
    limit: int = 5,
    actor_username: Optional[str] = None,
) -> Dict[str, Any]:
    """Backing logic for the ``search_videos`` tool.

    Opens a DB session + qdrant client via the same ``common.database``
    accessors the HTTP API uses, delegates to :func:`core.search.search_segments`,
    and always closes the session. Kept as a plain module-level function so it is
    unit-testable without the MCP runtime.
    """
    # Imported here so the module import stays light and so tests that
    # monkeypatch ``core.search.search_segments`` patch the same object we call.
    from core import search as search_module

    from api.access import camera_is_authorized, filter_hits_by_scope

    qdrant = get_qdrant_client()
    db = SessionLocal()
    try:
        actor = _authorized_user(db, actor_username, "evidence.search") if actor_username is not None else None
        if actor is not None and camera_id and not camera_is_authorized(db, actor, camera_id):
            raise PermissionError("Not authorized for this camera")
        result = search_module.search_segments(
            query,
            qdrant=qdrant,
            db=db,
            camera_id=camera_id,
            start_ts=start_ts,
            end_ts=end_ts,
            object_label=object_label,
            limit=limit,
        )
        if actor is not None:
            result["results"] = filter_hits_by_scope(db, actor, result.get("results") or [])
            result["identity_inference"] = False
            result["confirmed_identity"] = False
        return result
    finally:
        db.close()


def run_list_cameras(actor_username: Optional[str] = None) -> List[str]:
    """Backing logic for the ``list_cameras`` tool.

    Returns the distinct, non-null ``camera_id`` values recorded on ingested
    videos, sorted for stable output. Always closes the DB session.
    """
    from common.models import Video

    from api.access import camera_ids_for_user

    db = SessionLocal()
    try:
        actor = _authorized_user(db, actor_username, "evidence.view") if actor_username is not None else None
        rows = (
            db.query(Video.camera_id)
            .filter(Video.camera_id.isnot(None))
            .distinct()
            .all()
        )
        cameras = sorted(cid for (cid,) in rows if cid)
        if actor is not None:
            allowed = camera_ids_for_user(db, actor)
            if allowed is not None:
                cameras = [cid for cid in cameras if cid in allowed]
        return cameras
    finally:
        db.close()


def run_summarize(
    video_id: str,
    chunk_seconds: float = 30.0,
    backend: Optional[str] = None,
    actor_username: Optional[str] = None,
) -> Dict[str, Any]:
    """Backing logic for the ``summarize_video`` tool.

    Opens a DB session via ``common.database`` and delegates to
    :func:`core.summarizer.summarize_video`. Always closes the session. Kept as a
    plain function so it is unit-testable without the MCP runtime.
    """
    from core import summarizer as summarizer_module

    from api.access import require_video_readable
    from common.models import Video

    db = SessionLocal()
    try:
        if actor_username is not None:
            actor = _authorized_user(db, actor_username, "evidence.view")
            video = db.query(Video).filter(Video.id == video_id).first()
            require_video_readable(db, actor, video)
        return summarizer_module.summarize_video(
            video_id, db=db, chunk_seconds=chunk_seconds, backend=backend
        )
    finally:
        db.close()


def build_server() -> FastMCP:
    """Construct and return the ``video-search`` FastMCP server.

    Registers the ``search_videos`` and ``list_cameras`` tools. The returned
    instance can be ``.run()`` for stdio transport, or introspected in tests.
    """
    mcp = FastMCP("video-search")

    @mcp.tool()
    def search_videos(
        query: str,
        actor_username: str,
        camera_id: Optional[str] = None,
        start_ts: Optional[float] = None,
        end_ts: Optional[float] = None,
        object_label: Optional[str] = None,
        limit: int = 5,
    ) -> Dict[str, Any]:
        """Search indexed video segments with hybrid semantic + lexical retrieval.

        Args:
            query: Natural-language search text. May embed inline filters such as
                ``camera:front object:person after:100 before:200``.
            camera_id: Restrict to a single camera (overrides any inline camera:).
            start_ts: Only match segments at or after this timestamp (seconds).
            end_ts: Only match segments at or before this timestamp (seconds).
            actor_username: Operator who must hold ``evidence.search``. Camera scope is enforced.
            object_label: Require a detected object of this label near the hit.
            limit: Maximum number of fused results to return (default 5).

        Returns:
            A dict with keys ``query``, ``parsed_text``, ``filters`` and
            ``results`` (a list of matched segments with clip URLs).
        """
        return run_search(
            query,
            camera_id=camera_id,
            start_ts=start_ts,
            end_ts=end_ts,
            object_label=object_label,
            limit=limit,
            actor_username=actor_username,
        )

    @mcp.tool()
    def list_cameras(actor_username: str) -> List[str]:
        """List the distinct camera ids the actor is authorized to see.

        Returns:
            A sorted list of camera id strings from ingested videos.
        """
        return run_list_cameras(actor_username=actor_username)

    @mcp.tool()
    def summarize_video(
        video_id: str,
        actor_username: str,
        chunk_seconds: float = 30.0,
        backend: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Summarize a video's indexed activity into a timeline narrative.

        Chunks the video's transcripts + object detections into per-segment
        captions and aggregates them, mirroring NVIDIA VSS's summarization step.

        Args:
            video_id: The id of an ingested video.
            actor_username: Operator who must hold ``evidence.view`` for this video.
            chunk_seconds: Length of each timeline segment in seconds (default 30).
            backend: 'local' (offline, default) or 'anthropic' (needs
                ANTHROPIC_API_KEY). Defaults to the SUMMARIZE_BACKEND env var.

        Returns:
            A dict with ``video_id``, ``chunk_seconds``, ``backend``, ``chunks``
            and a ``summary`` string.
        """
        return run_summarize(
            video_id,
            chunk_seconds=chunk_seconds,
            backend=backend,
            actor_username=actor_username,
        )

    @mcp.tool()
    def export_authorized_clip(
        actor_username: str,
        video_id: str,
        case_id: str,
        reason: str,
        start_ts: float,
        end_ts: float,
        source_ts: float,
        export_original: bool = False,
    ) -> Dict[str, Any]:
        """Export an authorized clip for an analyst. Viewers are denied. Source files are not modified."""
        from services.casework import CaseworkError, create_export

        db = SessionLocal()
        try:
            actor = _authorized_user(db, actor_username, "evidence.export_clip")
            return create_export(
                db,
                actor,
                {
                    "video_id": video_id,
                    "case_id": case_id,
                    "reason": reason,
                    "start_ts": start_ts,
                    "end_ts": end_ts,
                    "source_ts": source_ts,
                    "export_original": export_original,
                },
            )
        except CaseworkError as exc:
            raise PermissionError(exc.detail) from exc
        finally:
            db.close()

    @mcp.tool()
    def generate_case_report(actor_username: str, case_id: str, video_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        """Generate a watermarked case report. Requires ``report.generate``."""
        from services.casework import CaseworkError, generate_report

        db = SessionLocal()
        try:
            actor = _authorized_user(db, actor_username, "report.generate")
            return generate_report(db, actor, {"case_id": case_id, "video_ids": video_ids or []})
        except CaseworkError as exc:
            raise PermissionError(exc.detail) from exc
        finally:
            db.close()

    return mcp


if __name__ == "__main__":
    build_server().run()
