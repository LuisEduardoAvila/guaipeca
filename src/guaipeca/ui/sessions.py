"""In-memory UI sessions.

A session id is opaque and per-process: it is created on a successful login,
mapped to an expiry server-side, and revoked on logout. Restarting the process
empties the store, so a cookie copied from a previous run authenticates
nothing. The cookie never carries the shared token.
"""

from __future__ import annotations

import secrets
import threading
import time

DEFAULT_TTL_SECONDS = 12 * 3600
DEFAULT_MAX_SESSIONS = 64


class SessionStore:
    """Lock-protected id -> expiry map with insertion-order eviction."""

    def __init__(
        self,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        clock=time.monotonic,
    ):
        self._ttl_seconds = ttl_seconds
        self._max_sessions = max_sessions
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, float] = {}

    def create(self) -> str:
        """Create a session, prune expired ids, and evict the oldest."""
        with self._lock:
            now = self._clock()
            self._prune(now)
            session_id = secrets.token_urlsafe(32)
            self._sessions[session_id] = now + self._ttl_seconds
            while len(self._sessions) > self._max_sessions:
                oldest = next(iter(self._sessions))
                self._sessions.pop(oldest, None)
            return session_id

    def valid(self, session_id: str | None) -> bool:
        """True when *session_id* exists and has not expired."""
        if not session_id:
            return False
        with self._lock:
            expiry = self._sessions.get(session_id)
            if expiry is None:
                return False
            if expiry <= self._clock():
                self._sessions.pop(session_id, None)
                return False
            return True

    def revoke(self, session_id: str | None) -> None:
        """Drop one session; a missing id is not an error."""
        if not session_id:
            return
        with self._lock:
            self._sessions.pop(session_id, None)

    def clear(self) -> None:
        """Drop every session (used by tests and process shutdown)."""
        with self._lock:
            self._sessions.clear()

    def _prune(self, now: float) -> None:
        expired = [sid for sid, expiry in self._sessions.items() if expiry <= now]
        for sid in expired:
            self._sessions.pop(sid, None)
