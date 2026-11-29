"""CSRF tokens, a small in-memory rate limiter and security headers."""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from flask import Response, session

CSRF_SESSION_KEY = "csrf"
CSRF_HEADER = "X-CSRF-Token"

# Strict policy: only our own scripts and styles; no inline code; no framing.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def csrf_token() -> str:
    """The session's CSRF token (created on first use)."""
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def csrf_valid(candidate: str | None) -> bool:
    """Constant-time check of a submitted token against the session's."""
    expected = session.get(CSRF_SESSION_KEY)
    return bool(expected and candidate and hmac.compare_digest(expected, candidate))


def add_security_headers(response: Response) -> Response:
    """Set conservative security headers on every response."""
    response.headers.setdefault("Content-Security-Policy", CSP)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if response.mimetype == "application/json" or response.mimetype == "text/html":
        response.headers.setdefault("Cache-Control", "no-store")
    return response


class RateLimiter:
    """Allow at most ``limit`` events per ``window_s`` seconds per key (per process)."""

    def __init__(self, limit: int, window_s: float = 60.0) -> None:
        self.limit = limit
        self.window_s = window_s
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        """Record an event for ``key`` and return False if it is over the limit."""
        now = time.monotonic()
        with self._lock:
            events = self._events[key]
            while events and now - events[0] > self.window_s:
                events.popleft()
            if len(events) >= self.limit:
                return False
            events.append(now)
            return True

    def retry_after(self, key: str) -> int:
        """Seconds until the oldest event leaves the window."""
        with self._lock:
            events = self._events.get(key)
            if not events:
                return 0
            return max(1, int(self.window_s - (time.monotonic() - events[0])) + 1)
