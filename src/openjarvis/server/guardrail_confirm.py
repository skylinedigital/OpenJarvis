"""Step-up check for autonomy, approval-gate, and budget mutations.

High-risk writes must carry ``X-OpenJarvis-Confirm: confirm-guardrail-change``.
When ``OPENJARVIS_ADMIN_KEY`` is set, they must also carry that secret in
``X-OpenJarvis-Admin-Key``. The comparison is constant-time.
"""

from __future__ import annotations

import hashlib
import os
import secrets

from fastapi import HTTPException

CONFIRM_HEADER = "x-openjarvis-confirm"
CONFIRM_VALUE = "confirm-guardrail-change"
ADMIN_HEADER = "x-openjarvis-admin-key"


def _const_eq(presented: str, expected: str) -> bool:
    """Compare two strings without leaking which one was longer."""
    try:
        left = hashlib.sha256(presented.encode("utf-8")).digest()
        right = hashlib.sha256(expected.encode("utf-8")).digest()
    except UnicodeEncodeError:
        return False
    return secrets.compare_digest(left, right)


def _header(headers: object, name: str) -> str:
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


def require_guardrail_confirmation(headers: object) -> None:
    """Reject the request unless the step-up header (and admin key) match."""
    confirm = _header(headers, CONFIRM_HEADER)
    if not _const_eq(confirm, CONFIRM_VALUE):
        raise HTTPException(
            status_code=403,
            detail=(
                "This change requires "
                "X-OpenJarvis-Confirm: confirm-guardrail-change"
            ),
        )
    admin = os.environ.get("OPENJARVIS_ADMIN_KEY", "").strip()
    if not admin:
        return
    presented = _header(headers, ADMIN_HEADER)
    if not _const_eq(presented, admin):
        raise HTTPException(
            status_code=403,
            detail="This change requires X-OpenJarvis-Admin-Key",
        )


def is_truthy(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def is_falsey(value: object) -> bool:
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value == 0
    if isinstance(value, str):
        return value.strip().lower() in {"0", "false", "no", "off"}
    return False


def is_raise(new_value: float, current: float) -> bool:
    return float(new_value) > float(current) + 1e-9
