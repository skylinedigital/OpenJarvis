"""Decide whether NVIDIA NIM ids belong in ``GET /v1/models``.

A dead or unconfigured NIM endpoint must not advertise models the server
cannot call. A configured key plus a host that is not explicitly disabled
keeps the engine's own listing, including a configured default.
"""

from __future__ import annotations

import os
import socket
import time
from urllib.parse import urlparse

_DISABLED_PORTS = {0, 9}
_CACHE: dict[str, tuple[float, bool]] = {}
_CACHE_SECONDS = 30.0


def _nvidia_key_configured() -> bool:
    for name in ("NVIDIA_API_KEY", "NIM_API_KEY"):
        if os.environ.get(name, "").strip():
            return True
    return False


def _parsed_host(raw: str) -> tuple[str, int | None]:
    text = raw.strip()
    if not text:
        return "", None
    if "://" not in text:
        text = "http://" + text
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    return host, parsed.port


def nim_host_disabled(raw: str | None = None) -> bool:
    """True for an explicit blackhole such as ``127.0.0.1:9``."""
    host_raw = os.environ.get("NIM_HOST", "") if raw is None else raw
    if not str(host_raw).strip():
        return False
    host, port = _parsed_host(str(host_raw))
    if not host or host in {"disabled", "none", "off"}:
        return True
    return port in _DISABLED_PORTS


def _endpoint(raw: str) -> tuple[str, int]:
    host, port = _parsed_host(raw)
    if port is None:
        lowered = raw.strip().lower()
        port = 443 if lowered.startswith("https://") else 80
    return host, port


def _reachable(raw: str) -> bool:
    now = time.monotonic()
    cached = _CACHE.get(raw)
    if cached is not None and now - cached[0] < _CACHE_SECONDS:
        return cached[1]
    host, port = _endpoint(raw)
    ok = False
    if host:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                ok = True
        except OSError:
            ok = False
    _CACHE[raw] = (now, ok)
    return ok


def nim_listing_enabled() -> bool:
    """False when NIM is unkeyed or the configured host cannot be used."""
    host = os.environ.get("NIM_HOST", "").strip()
    if nim_host_disabled(host):
        return False
    if not _nvidia_key_configured():
        return False
    if not host:
        return True
    return _reachable(host)


def clear_nim_reachability_cache() -> None:
    _CACHE.clear()
