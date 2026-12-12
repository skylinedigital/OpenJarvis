"""Operator UI theme preferences.

The file lives at ``$OPENJARVIS_HOME/ui_theme.json``. Routes are mounted at
``/v1/ui/theme`` so :class:`openjarvis.server.auth_middleware.AuthMiddleware`
covers them: ``oj_session`` plus an Origin check on writes, or
``Authorization: Bearer`` with ``OPENJARVIS_API_KEY``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_THEME_NAME = "ui_theme.json"
_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_ACCENT_TOKENS = frozenset(
    {"preset", "gold", "emerald", "cyan", "violet", "cobalt", "amber"}
)

PresetId = Literal[
    "classic",
    "executive-glass",
    "tactical-hud",
    "daylight-editorial",
    "nordic-minimal",
    "midnight-neon",
]
Density = Literal["compact", "comfortable", "spacious"]
Radius = Literal["sharp", "balanced", "rounded"]
NavStyle = Literal["sidebar", "floating-rail", "top-bar"]
FontPairing = Literal["system", "geometric", "editorial", "mono-hud"]


def _normalize_accent(value: str) -> str:
    if value in _ACCENT_TOKENS:
        return value
    if not isinstance(value, str) or not _HEX.match(value):
        raise ValueError("accent must be a known token or #rgb/#rrggbb hex")
    digits = value[1:]
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    return f"#{digits.lower()}"


class UiTheme(BaseModel):
    """Allowlisted operator theme. Unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid")

    preset: PresetId = "classic"
    accent: str = "preset"
    density: Density = "comfortable"
    radius: Radius = "balanced"
    nav_style: NavStyle = Field(default="sidebar", alias="navStyle")
    font_pairing: FontPairing = Field(default="system", alias="fontPairing")

    @field_validator("accent")
    @classmethod
    def _check_accent(cls, value: str) -> str:
        return _normalize_accent(value)


DEFAULT_THEME = UiTheme()


def theme_path() -> Path:
    """Path of the theme file under the OpenJarvis home directory."""
    return get_config_dir() / _THEME_NAME


def load_theme(path: Path | None = None) -> UiTheme:
    """Return the saved theme, or the classic default if unset or invalid."""
    target = path or theme_path()
    if not target.is_file():
        return DEFAULT_THEME
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return UiTheme.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValidationError, ValueError):
        logger.warning("Ignoring invalid UI theme file at %s", target)
        return DEFAULT_THEME


def save_theme(theme: UiTheme, path: Path | None = None) -> None:
    """Atomically write *theme* as JSON. The previous file is replaced."""
    target = path or theme_path()
    payload = json.dumps(theme.model_dump(by_alias=True), indent=2, sort_keys=True)
    payload += "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent, prefix=".ui_theme.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def clear_theme(path: Path | None = None) -> None:
    """Delete the theme file if it exists."""
    target = path or theme_path()
    try:
        target.unlink(missing_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Could not reset theme") from exc


def _public(theme: UiTheme) -> dict[str, str]:
    return theme.model_dump(by_alias=True)


router = APIRouter(prefix="/v1/ui", tags=["ui"])


@router.get("/theme")
def get_ui_theme() -> dict[str, str]:
    """Return the saved theme, or the classic default when unset."""
    with _lock:
        return _public(load_theme())


@router.put("/theme")
def put_ui_theme(theme: UiTheme) -> dict[str, str]:
    """Validate and persist a theme configuration."""
    with _lock:
        save_theme(theme)
        return _public(theme)


@router.delete("/theme")
def delete_ui_theme() -> dict[str, str]:
    """Delete the saved theme and return the classic default."""
    with _lock:
        clear_theme()
        return _public(DEFAULT_THEME)
