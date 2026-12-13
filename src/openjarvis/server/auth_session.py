"""Owner session cookies for the hosted OpenJarvis deployment.

The cookie is an HMAC of an expiry, not a copy of the passphrase. Browsers
send it as ``HttpOnly``; non-browser clients keep using
``Authorization: Bearer``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections.abc import Iterable
from urllib.parse import urlsplit

COOKIE_NAME = "oj_session"
_DEFAULT_SESSION_TTL_DAYS = 7
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def session_max_age() -> int:
    """Cookie and token lifetime in seconds.

    ``OPENJARVIS_SESSION_TTL_DAYS`` overrides the default of 7 days.
    """
    raw = os.environ.get("OPENJARVIS_SESSION_TTL_DAYS", "").strip()
    if not raw:
        days = float(_DEFAULT_SESSION_TTL_DAYS)
    else:
        try:
            days = float(raw)
        except ValueError:
            days = float(_DEFAULT_SESSION_TTL_DAYS)
    if days <= 0:
        days = float(_DEFAULT_SESSION_TTL_DAYS)
    return max(60, int(days * 24 * 60 * 60))


# Importers that still read the constant see the default lifetime.
SESSION_MAX_AGE = _DEFAULT_SESSION_TTL_DAYS * 24 * 60 * 60


def hosted_session_secret() -> str:
    """Secret used to sign new cookies. Empty when login cannot mint one."""
    for name in (
        "OPENJARVIS_SESSION_SECRET",
        "OPENJARVIS_API_KEY",
        "OPENJARVIS_OWNER_PASSPHRASE",
        "OPENJARVIS_OWNER_KEY",
    ):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def session_secrets(*extra: str) -> list[str]:
    """Every secret that may verify a cookie already in the wild."""
    found: list[str] = []
    for value in (
        os.environ.get("OPENJARVIS_SESSION_SECRET", ""),
        os.environ.get("OPENJARVIS_API_KEY", ""),
        os.environ.get("OPENJARVIS_OWNER_PASSPHRASE", ""),
        os.environ.get("OPENJARVIS_OWNER_KEY", ""),
        *extra,
    ):
        cleaned = value.strip()
        if cleaned and cleaned not in found:
            found.append(cleaned)
    return found


def owner_passphrases() -> list[str]:
    found: list[str] = []
    for name in ("OPENJARVIS_OWNER_PASSPHRASE", "OPENJARVIS_OWNER_KEY"):
        value = os.environ.get(name, "").strip()
        if value and value not in found:
            found.append(value)
    return found


def passphrase_matches(presented: str) -> bool:
    """Constant-time check against every configured owner passphrase."""
    candidates = owner_passphrases()
    if not candidates or not presented:
        return False
    try:
        presented_bytes = presented.encode("utf-8")
    except UnicodeEncodeError:
        return False
    ok = False
    for candidate in candidates:
        try:
            expected = candidate.encode("utf-8")
        except UnicodeEncodeError:
            continue
        ok = secrets.compare_digest(presented_bytes, expected) or ok
    return ok


def sign_session(secret: str, *, now: float | None = None) -> str:
    """Return ``v1.<expiry>.<hex hmac>``."""
    if not secret:
        raise ValueError("empty session secret")
    current = int(time.time() if now is None else now)
    expires_at = current + session_max_age()
    payload = f"v1.{expires_at}"
    signature = hmac.new(
        secret.encode("utf-8"),
        payload.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    token = f"{payload}.{signature}"
    from openjarvis.server.security_store import record_session

    record_session(token, created_at=float(current), expires_at=float(expires_at))
    return token


def verify_session(
    token: str,
    secrets_list: Iterable[str],
    *,
    now: float | None = None,
) -> bool:
    """True when *token* is well formed, unexpired, and signed by a secret."""
    if not token or token.count(".") != 2:
        return False
    version, expiry_text, signature = token.split(".")
    if version != "v1" or not expiry_text.isdigit() or not signature:
        return False
    expiry = int(expiry_text)
    current = int(time.time() if now is None else now)
    if expiry < current or expiry > current + session_max_age() + 120:
        return False
    payload = f"v1.{expiry_text}".encode("ascii")
    ok = False
    for secret in secrets_list:
        if not secret:
            continue
        expected = hmac.new(
            secret.encode("utf-8"),
            payload,
            hashlib.sha256,
        ).hexdigest()
        ok = hmac.compare_digest(expected, signature) or ok
    if not ok:
        return False
    from openjarvis.server.security_store import session_is_active

    return session_is_active(token, now=float(current))


def session_token_from_cookie_header(header: str) -> str:
    if not header:
        return ""
    for part in header.split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE_NAME and value:
            return value
    return ""


def header_value(headers: object, name: str) -> str:
    """Read one header from a Starlette mapping or a plain dict."""
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if getter is None:
        return ""
    direct = getter(name)
    if direct:
        return str(direct)
    lowered = name.lower()
    items = getattr(headers, "items", None)
    if items is None:
        return ""
    for key, value in items():
        if str(key).lower() == lowered and value:
            return str(value)
    return ""


def origin_is_allowed(origin: str, host: str) -> bool:
    """True when *origin* is this host or an explicit allow-list entry."""
    if not origin or not host:
        return False
    parsed = urlsplit(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    if parsed.username or parsed.password:
        return False
    if parsed.netloc == host:
        return True
    allowed: set[str] = set()
    for env_name in ("OPENJARVIS_ALLOWED_ORIGINS", "OPENJARVIS_CORS_ORIGINS"):
        for part in os.environ.get(env_name, "").split(","):
            item = part.strip().rstrip("/")
            if item:
                allowed.add(item)
    return origin.rstrip("/") in allowed


def cookie_mutation_allowed(method: str, origin: str, host: str) -> bool:
    """CSRF check for cookie-authenticated state changes.

    Safe methods pass. Unsafe methods need an Origin that matches the host
    or ``OPENJARVIS_ALLOWED_ORIGINS`` / ``OPENJARVIS_CORS_ORIGINS``. A missing
    Origin is rejected so a browser form cannot ride the cookie.
    """
    if method.upper() not in _UNSAFE_METHODS:
        return True
    return origin_is_allowed(origin, host)


def client_address(host: str | None, forwarded_for: str) -> str:
    """Rate-limit key. Prefer the last X-Forwarded-For hop Caddy appended."""
    if forwarded_for:
        hops = [part.strip() for part in forwarded_for.split(",") if part.strip()]
        if hops:
            return hops[-1]
    return host or "unknown"


def login_rate_limited(
    key: str,
    *,
    now: float | None = None,
    limit: int = 8,
    window: float = 300.0,
) -> bool:
    """Record a login attempt and return True when the caller is over budget.

    Counters live in SQLite, so a restart does not clear a lockout.
    """
    from openjarvis.server.security_store import login_attempt_limited

    return login_attempt_limited(key, now=now, limit=limit, window=window)


def reset_login_rate_limit() -> None:
    """Test helper. Clears the persistent failure table."""
    from openjarvis.server.security_store import clear_auth_failures

    clear_auth_failures()
