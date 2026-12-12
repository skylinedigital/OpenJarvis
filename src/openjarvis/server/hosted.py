"""Hosted-deployment flag shared by routes and auth."""

from __future__ import annotations

import os

_TRUTHY = {"1", "true", "yes", "on"}


def hosted_mode() -> bool:
    """True when this process is the public DigitalOcean deployment.

    Hosted mode refuses ``/v1/cloud/reload`` so a request body cannot change
    provider keys, and the web UI uses the owner session cookie.
    """
    return os.environ.get("OPENJARVIS_HOSTED_MODE", "").strip().lower() in _TRUTHY
