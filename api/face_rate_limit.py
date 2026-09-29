"""Login attempt limits for operator face authentication.

Redis is used when REDIS_URL is set. Tests and a Redis outage fall back to
an in-process window so password login is unaffected.
"""

from __future__ import annotations

import os
import threading
import time

_lock = threading.Lock()
_hits: dict[str, list[float]] = {}


def reset_rate_limits() -> None:
    with _lock:
        _hits.clear()


def allow(key: str, limit: int = 5, window_seconds: int = 60) -> bool:
    redis_url = os.getenv("REDIS_URL", "").strip()
    if redis_url:
        try:
            return _allow_redis(redis_url, key, limit, window_seconds)
        except Exception:
            pass
    return _allow_memory(key, limit, window_seconds)


def _allow_memory(key: str, limit: int, window_seconds: int) -> bool:
    now = time.time()
    with _lock:
        recent = [stamp for stamp in _hits.get(key, []) if now - stamp < window_seconds]
        if len(recent) >= limit:
            _hits[key] = recent
            return False
        recent.append(now)
        _hits[key] = recent
        return True


def _allow_redis(redis_url: str, key: str, limit: int, window_seconds: int) -> bool:
    import redis

    client = redis.Redis.from_url(redis_url, socket_connect_timeout=0.4, socket_timeout=0.4)
    namespaced = f"face-login:{key}"
    count = int(client.incr(namespaced))
    if count == 1:
        client.expire(namespaced, window_seconds)
    return count <= limit
