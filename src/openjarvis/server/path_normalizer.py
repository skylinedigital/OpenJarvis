"""Collapse duplicate slashes and dot-segments before routing and auth.

A path such as ``//v1/chat`` or ``/v1/./secret`` must be judged as ``/v1/...``
so it cannot skip the auth middleware or fall through to the SPA catch-all.
"""

from __future__ import annotations

import re

_ENCODED_DOT = re.compile(r"%2e", re.IGNORECASE)


def normalize_http_path(path: str) -> str:
    """Return a single-slash absolute path with ``.`` and ``..`` resolved."""
    raw = path or "/"
    # Decode encoded dots only. Leave %2f encoded so it cannot become a slash.
    raw = _ENCODED_DOT.sub(".", raw)
    trailing = raw.endswith("/") and raw != "/"
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    normalized = "/" + "/".join(parts)
    if trailing and normalized != "/":
        normalized += "/"
    return normalized


def apply_normalized_path(scope: dict) -> str:
    """Rewrite ``scope['path']`` in place. Returns the normalized path."""
    path = scope.get("path") or "/"
    normalized = normalize_http_path(str(path))
    if normalized != path:
        scope["path"] = normalized
        scope["raw_path"] = normalized.encode("utf-8")
    return normalized


class PathNormalizationMiddleware:
    """Outermost-but-one ASGI wrapper. Runs before auth and rate limits."""

    def __init__(self, app) -> None:  # noqa: ANN001
        self.app = app

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        if scope.get("type") == "http":
            apply_normalized_path(scope)
        await self.app(scope, receive, send)
