"""Security middleware -- HTTP security headers on every response.

The middleware is raw ASGI, not ``BaseHTTPMiddleware``, so it can sit outside
authentication and rate limiting. ``401``, ``403``, ``429``, and ``500``
responses pick up the same headers as a normal ``200``.

OPTIONS preflight is left untouched so CORS answers stay valid.

``script-src`` is ``'self'`` only: no ``unsafe-inline`` and no ``unsafe-eval``.
``style-src`` keeps ``'unsafe-inline'`` because the shell paints a theme
before the stylesheet loads. ``connect-src 'self'`` keeps API and websocket
calls on this origin. ``media-src blob:`` lets synthesized speech play.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "SECURITY_HEADERS",
    "SecurityHeadersMiddleware",
    "create_security_middleware",
]

# microphone=(self): the chat UI records voice input from this same origin.
# An empty allowlist blocked its own feature.
_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "media-src 'self' blob:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-XSS-Protection": "1; mode=block",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=(self)",
    "Content-Security-Policy": _CSP,
}

_HEADER_BYTES = {
    name.lower().encode("latin-1"): value.encode("latin-1")
    for name, value in SECURITY_HEADERS.items()
}


class SecurityHeadersMiddleware:
    """Attach :data:`SECURITY_HEADERS` to every HTTP response except OPTIONS."""

    def __init__(self, app) -> None:  # noqa: ANN001
        self.app = app

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        if scope.get("type") != "http" or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return

        started = False

        async def send_with_headers(message: dict) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                existing = [
                    (key, value)
                    for key, value in message.get("headers") or []
                    if key.lower() not in _HEADER_BYTES
                ]
                existing.extend(_HEADER_BYTES.items())
                message = {**message, "headers": existing}
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            # Unhandled errors become a 500 outside the inner exception
            # middleware. Emit that response here so it still carries the headers.
            if started:
                raise
            body = b'{"detail":"Internal Server Error"}'
            headers = [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                *_HEADER_BYTES.items(),
            ]
            await send(
                {"type": "http.response.start", "status": 500, "headers": headers}
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})


def create_security_middleware() -> Any:
    """Return the security-header middleware, or None without Starlette."""
    try:
        import starlette  # noqa: F401
    except ImportError:
        return None
    return SecurityHeadersMiddleware
