"""Request body cap and per-client rate limit for ``/v1/*``.

Both checks are pure ASGI so a rejection still passes back through the
outer security-header middleware.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque

from openjarvis.server.auth_session import client_address

_DEFAULT_MAX_BODY = 10_485_760
_DEFAULT_RPM = 120
_WINDOW_SECONDS = 60.0


def max_body_bytes() -> int:
    raw = os.environ.get("OPENJARVIS_MAX_BODY_BYTES", "").strip()
    if not raw:
        return _DEFAULT_MAX_BODY
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_MAX_BODY
    if value <= 0:
        return _DEFAULT_MAX_BODY
    return value


def rate_limit_rpm() -> int:
    raw = os.environ.get("OPENJARVIS_RATE_LIMIT_RPM", "").strip()
    if not raw:
        return _DEFAULT_RPM
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_RPM
    if value <= 0:
        return _DEFAULT_RPM
    return value


def _header(scope: dict, name: str) -> str:
    target = name.lower().encode("latin-1")
    for key, value in scope.get("headers") or []:
        if key.lower() == target:
            return value.decode("latin-1")
    return ""


def _client_key(scope: dict) -> str:
    client = scope.get("client")
    host = client[0] if isinstance(client, (list, tuple)) and client else None
    return client_address(host, _header(scope, "x-forwarded-for"))


class RequestGuardMiddleware:
    """Reject oversized bodies with 413 and excess ``/v1`` calls with 429."""

    def __init__(self, app) -> None:  # noqa: ANN001
        self.app = app
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def _limited(self, key: str, rpm: int, now: float) -> int | None:
        """Return Retry-After seconds when *key* is over the window."""
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and now - bucket[0] >= _WINDOW_SECONDS:
                bucket.popleft()
            if len(bucket) >= rpm:
                retry = int(_WINDOW_SECONDS - (now - bucket[0])) + 1
                return max(1, retry)
            bucket.append(now)
            return None

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method") or "GET").upper()
        if method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        limit = max_body_bytes()
        declared = _header(scope, "content-length").strip()
        if declared:
            try:
                if int(declared) > limit:
                    await _send_json(send, 413, {"detail": "Request body is too large"})
                    return
            except ValueError:
                pass

        path = str(scope.get("path") or "/")
        limited_path = path == "/v1" or path.startswith("/v1/")
        if limited_path:
            retry = self._limited(
                _client_key(scope), rate_limit_rpm(), time.monotonic()
            )
            if retry is not None:
                await _send_json(
                    send,
                    429,
                    {"detail": "Rate limit exceeded"},
                    extra=[(b"retry-after", str(retry).encode("ascii"))],
                )
                return

        # Count chunked bodies as the app reads them. Do not buffer first:
        # reading ahead deadlocks streaming responses in the test client.
        total = 0

        async def limited_receive():  # noqa: ANN202
            nonlocal total
            message = await receive()
            if message["type"] != "http.request":
                return message
            total += len(message.get("body") or b"")
            if total > limit:
                return {"type": "http.disconnect"}
            return message

        await self.app(scope, limited_receive, send)


async def _send_json(send, status: int, payload: dict, extra: list | None = None):  # noqa: ANN001
    body = json.dumps(payload).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra:
        headers.extend(extra)
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body, "more_body": False})
