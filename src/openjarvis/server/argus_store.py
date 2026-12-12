"""SQLite store for Argus portfolio agents.

The database lives at ``$OPENJARVIS_HOME/argus.db`` and uses WAL, matching
``thread_store``. Real agents, ventures, and assignments are never shipped
in the repo. They are imported at runtime from ``argus_seed.json`` or
``POST /v1/argus/import``.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

SEED_FILENAME = "argus_seed.json"
FALLBACK_MODEL = "openrouter/auto"

HIGH_STAKES_SLUGS = frozenset(
    {
        "sentinel",
        "red-team",
        "warden",
        "guardian",
        "blue-team",
        "architect",
        "atlas",
    }
)
GATED_ACTUATOR_SLUGS = frozenset({"forge", "build", "dispatch", "deploy"})

# Fresh installs keep the master kill switch off. Import forces the same
# value unless the caller explicitly opts into ``preserve_autonomy``.
DEFAULT_SETTINGS: dict[str, tuple[Any, str]] = {
    "autonomy_enabled": (
        False,
        "Master kill switch. Scheduled ticks stay idle while this is false.",
    ),
    "global_daily_budget_usd": (
        15.0,
        "Portfolio-wide USD spend cap for the current UTC day.",
    ),
    "max_queue_depth_per_agent": (
        3,
        "Open tasks allowed per agent before a scheduler tick skips it.",
    ),
    "max_tasks_per_cycle": (
        2,
        "Maximum tasks one scheduler tick may create.",
    ),
    "task_timeout_minutes": (
        15,
        "Wall-clock limit for a single model attempt.",
    ),
}

_OPEN_TASK_STATUSES = ("queued", "pending_approval", "running")
_TASK_STATUSES = (
    "queued",
    "pending_approval",
    "running",
    "completed",
    "failed",
    "cancelled",
)
_FINDING_PRIORITIES = ("P0", "P1", "P2")
_FINDING_STATUSES = ("open", "acknowledged", "resolved", "dismissed")

_store_lock = threading.Lock()
_store: ArgusStore | None = None


def default_model_for_slug(slug: str) -> str:
    """Return the cost-routing primary model for an agent slug.

    High-stakes reviewers use a stronger model. Gated actuators use a
    general model and still require approval. Every other monitor uses
    the inexpensive flash model.
    """
    key = (slug or "").strip().lower()
    if key in HIGH_STAKES_SLUGS:
        return "claude-sonnet-4-6"
    if key in GATED_ACTUATOR_SLUGS:
        return "gpt-4o"
    return "gemini-3.1-flash-lite"


def seed_path() -> Path:
    """Path of the optional private seed file under the OpenJarvis home."""
    return get_config_dir() / SEED_FILENAME


def start_of_utc_day(now: float | None = None) -> float:
    """Unix timestamp of 00:00 UTC on the day that contains *now*."""
    current = time.time() if now is None else now
    moment = datetime.fromtimestamp(current, tz=timezone.utc)
    start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp()


def _new_id() -> str:
    return uuid.uuid4().hex


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


def _as_float(value: Any, default: float) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _coerce_ts(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return default
        try:
            return float(text)
        except ValueError:
            pass
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            return datetime.fromisoformat(iso).timestamp()
        except ValueError:
            return default
    return default


def _dump_json(value: Any, fallback: str) -> str:
    if value is None:
        return fallback
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return fallback
        try:
            json.loads(stripped)
        except json.JSONDecodeError:
            return json.dumps(value)
        return stripped
    return json.dumps(value)


def _load_json(value: Any, fallback: Any) -> Any:
    if value is None or value == "":
        return fallback
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def _first_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _runtime_dict(data: dict[str, Any]) -> dict[str, Any]:
    runtime = data.get("runtime_config")
    if runtime is None:
        runtime = data.get("runtime_config_json")
    loaded = _load_json(runtime, {})
    return loaded if isinstance(loaded, dict) else {}


def _cron_from_payload(data: dict[str, Any], runtime: dict[str, Any]) -> str:
    direct = _first_text(data.get("cron_expr"))
    if direct:
        return direct
    for key in ("cron_expr", "cron", "schedule"):
        found = _first_text(runtime.get(key))
        if found:
            return found
    schedule = runtime.get("schedule")
    if isinstance(schedule, dict):
        for key in ("cron", "cron_expr", "expr"):
            found = _first_text(schedule.get(key))
            if found:
                return found
    return ""


class ArgusStore:
    """One WAL database of Argus agents, ventures, tasks, and spend."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._create_schema()
        self._ensure_default_settings()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0]).lower() if row else ""

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS argus_agents (
                id TEXT PRIMARY KEY,
                slug TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT '',
                system_prompt TEXT NOT NULL DEFAULT '',
                glyph TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT '',
                domain TEXT NOT NULL DEFAULT '',
                default_interval_ms INTEGER NOT NULL DEFAULT 0,
                cron_expr TEXT NOT NULL DEFAULT '',
                primary_model TEXT NOT NULL DEFAULT '',
                fallback_model TEXT NOT NULL DEFAULT 'openrouter/auto',
                max_daily_spend_usd REAL NOT NULL DEFAULT 5.0,
                consecutive_failure_limit INTEGER NOT NULL DEFAULT 3,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                requires_approval INTEGER NOT NULL DEFAULT 0,
                is_enabled INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'idle',
                last_run_at REAL,
                notes TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                runtime_config_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS argus_projects (
                id TEXT PRIMARY KEY,
                slug TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                health_score REAL,
                is_active INTEGER NOT NULL DEFAULT 1,
                notes TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS argus_assignments (
                id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                config_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                UNIQUE(agent_id, project_id)
            );

            CREATE TABLE IF NOT EXISTS argus_tasks (
                id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                project_id TEXT,
                prompt TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued',
                requires_approval INTEGER NOT NULL DEFAULT 0,
                model_used TEXT NOT NULL DEFAULT '',
                provider_used TEXT NOT NULL DEFAULT '',
                fallback_used INTEGER NOT NULL DEFAULT 0,
                output_text TEXT NOT NULL DEFAULT '',
                error_text TEXT NOT NULL DEFAULT '',
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                estimated_cost_usd REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                started_at REAL,
                completed_at REAL
            );

            CREATE TABLE IF NOT EXISTS argus_findings (
                id TEXT PRIMARY KEY,
                agent_id TEXT,
                project_id TEXT,
                task_id TEXT,
                priority TEXT NOT NULL DEFAULT 'P2',
                title TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS argus_settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS argus_spend_log (
                id TEXT PRIMARY KEY,
                agent_id TEXT,
                task_id TEXT,
                model TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_argus_tasks_agent
                ON argus_tasks(agent_id, status);
            CREATE INDEX IF NOT EXISTS idx_argus_findings_status
                ON argus_findings(status, priority);
            CREATE INDEX IF NOT EXISTS idx_argus_spend_created
                ON argus_spend_log(created_at);
            CREATE INDEX IF NOT EXISTS idx_argus_spend_agent
                ON argus_spend_log(agent_id, created_at);
            """
        )
        self._conn.commit()

    def _ensure_default_settings(self) -> None:
        now = time.time()
        for key, (value, description) in DEFAULT_SETTINGS.items():
            self._conn.execute(
                """
                INSERT OR IGNORE INTO argus_settings
                    (key, value_json, description, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (key, json.dumps(value), description, now),
            )
        self._conn.commit()

    def is_empty(self) -> bool:
        """True when no agents and no ventures have been imported yet."""
        with self._lock:
            return self._is_empty_locked()

    def _is_empty_locked(self) -> bool:
        agents = self._conn.execute("SELECT COUNT(*) FROM argus_agents").fetchone()[0]
        projects = self._conn.execute("SELECT COUNT(*) FROM argus_projects").fetchone()[
            0
        ]
        return int(agents) == 0 and int(projects) == 0

    def maybe_seed(self) -> dict[str, Any] | None:
        """Import ``argus_seed.json`` once, when the portfolio tables are empty.

        Autonomy is forced off. A missing or unreadable file is ignored so
        server startup still succeeds on a fresh install.
        """
        if not self.is_empty():
            return None
        path = seed_path()
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Argus seed file is unreadable: %s", path)
            return None
        if not isinstance(payload, dict):
            logger.warning("Argus seed file must be a JSON object: %s", path)
            return None
        return self.import_payload(payload, preserve_autonomy=False)

    def import_payload(
        self,
        payload: dict[str, Any],
        *,
        preserve_autonomy: bool = False,
    ) -> dict[str, Any]:
        """Upsert agents, ventures, assignments, and settings by id and slug.

        Re-importing the same document does not create duplicates. The master
        kill switch is forced off unless *preserve_autonomy* is true.
        """
        agents = payload.get("agents") or []
        projects = payload.get("projects") or []
        assignments = payload.get("assignments") or []
        settings = payload.get("argus_settings") or payload.get("settings") or []
        skipped: list[dict[str, str]] = []
        counts = {"agents": 0, "projects": 0, "assignments": 0, "settings": 0}

        with self._lock:
            for item in agents:
                if not isinstance(item, dict):
                    skipped.append({"kind": "agent", "reason": "not an object"})
                    continue
                try:
                    self._upsert_agent_locked(item)
                except (sqlite3.Error, TypeError, ValueError) as exc:
                    skipped.append({"kind": "agent", "reason": str(exc)})
                    continue
                counts["agents"] += 1
            for item in projects:
                if not isinstance(item, dict):
                    skipped.append({"kind": "project", "reason": "not an object"})
                    continue
                try:
                    self._upsert_project_locked(item)
                except (sqlite3.Error, TypeError, ValueError) as exc:
                    skipped.append({"kind": "project", "reason": str(exc)})
                    continue
                counts["projects"] += 1
            for item in assignments:
                if not isinstance(item, dict):
                    skipped.append({"kind": "assignment", "reason": "not an object"})
                    continue
                try:
                    if self._upsert_assignment_locked(item) is None:
                        skipped.append(
                            {
                                "kind": "assignment",
                                "reason": "agent or project was not found",
                            }
                        )
                        continue
                except (sqlite3.Error, TypeError, ValueError) as exc:
                    skipped.append({"kind": "assignment", "reason": str(exc)})
                    continue
                counts["assignments"] += 1
            for item in settings:
                if not isinstance(item, dict) or not item.get("key"):
                    skipped.append({"kind": "setting", "reason": "missing key"})
                    continue
                self._upsert_setting_locked(
                    str(item["key"]),
                    item.get("value"),
                    str(item.get("description") or ""),
                    _coerce_ts(item.get("updated_at"), time.time()),
                )
                counts["settings"] += 1
            if not preserve_autonomy:
                self._upsert_setting_locked(
                    "autonomy_enabled",
                    False,
                    DEFAULT_SETTINGS["autonomy_enabled"][1],
                    time.time(),
                )
            self._conn.commit()
            autonomy = _as_bool(self._setting_value_locked("autonomy_enabled"), False)

        return {
            **counts,
            "skipped": skipped,
            "autonomy_enabled": autonomy,
            "preserve_autonomy": bool(preserve_autonomy),
        }

    def _upsert_agent_locked(self, data: dict[str, Any]) -> None:
        slug = _first_text(data.get("slug"))
        if not slug:
            raise ValueError("agent slug is required")
        agent_id = _first_text(data.get("id")) or slug
        runtime = _runtime_dict(data)
        existing = self._take_agent_row(agent_id, slug)
        now = time.time()
        created = _coerce_ts(
            data.get("created_at"),
            float(existing["created_at"]) if existing else now,
        )
        updated = _coerce_ts(data.get("updated_at"), now)
        primary = _first_text(
            data.get("primary_model"),
            runtime.get("primary_model"),
            existing["primary_model"] if existing else "",
        ) or default_model_for_slug(slug)
        fallback = (
            _first_text(
                data.get("fallback_model"),
                runtime.get("fallback_model"),
                existing["fallback_model"] if existing else "",
            )
            or FALLBACK_MODEL
        )
        if "requires_approval" in data:
            requires = _as_bool(data.get("requires_approval"))
        elif "requires_approval" in runtime:
            requires = _as_bool(runtime.get("requires_approval"))
        elif existing is not None:
            requires = bool(existing["requires_approval"])
        else:
            requires = slug.lower() in GATED_ACTUATOR_SLUGS
        if "is_enabled" in data:
            enabled = _as_bool(data.get("is_enabled"), True)
        elif existing is not None:
            enabled = bool(existing["is_enabled"])
        else:
            enabled = True
        cron_expr = _cron_from_payload(data, runtime)
        if not cron_expr and existing is not None:
            cron_expr = str(existing["cron_expr"] or "")
        metadata = data.get("metadata", data.get("metadata_json"))
        if metadata is None and existing is not None:
            metadata = existing["metadata_json"]
        if data.get("runtime_config") is None and existing is not None:
            runtime_json = str(existing["runtime_config_json"])
        else:
            runtime_json = _dump_json(data.get("runtime_config", runtime), "{}")
        fields = {
            "id": agent_id,
            "slug": slug,
            "name": _text_field(data, "name", existing, "name"),
            "role": _text_field(data, "role", existing, "role"),
            "system_prompt": _text_field(
                data, "system_prompt", existing, "system_prompt"
            ),
            "glyph": _text_field(data, "glyph", existing, "glyph"),
            "color": _text_field(data, "color", existing, "color"),
            "domain": _text_field(data, "domain", existing, "domain"),
            "default_interval_ms": _as_int(
                data.get("default_interval_ms"),
                int(existing["default_interval_ms"]) if existing else 0,
            ),
            "cron_expr": cron_expr,
            "primary_model": primary,
            "fallback_model": fallback,
            "max_daily_spend_usd": _as_float(
                data.get("max_daily_spend_usd"),
                float(existing["max_daily_spend_usd"]) if existing else 5.0,
            ),
            "consecutive_failure_limit": _as_int(
                data.get("consecutive_failure_limit"),
                int(existing["consecutive_failure_limit"]) if existing else 3,
            ),
            "consecutive_failures": (
                int(existing["consecutive_failures"]) if existing else 0
            ),
            "requires_approval": int(requires),
            "is_enabled": int(enabled),
            "status": _text_field(data, "status", existing, "status") or "idle",
            "last_run_at": _coerce_ts(
                data.get("last_run_at"),
                float(existing["last_run_at"])
                if existing and existing["last_run_at"] is not None
                else None,
            ),
            "notes": _text_field(data, "notes", existing, "notes"),
            "metadata_json": _dump_json(metadata, "{}"),
            "runtime_config_json": runtime_json,
            "created_at": created if created is not None else now,
            "updated_at": updated if updated is not None else now,
        }
        if existing is None:
            columns = ", ".join(fields)
            placeholders = ", ".join("?" for _ in fields)
            self._conn.execute(
                f"INSERT INTO argus_agents ({columns}) VALUES ({placeholders})",
                tuple(fields.values()),
            )
            return
        assignments = ", ".join(f"{key} = ?" for key in fields if key != "id")
        self._conn.execute(
            f"UPDATE argus_agents SET {assignments} WHERE id = ?",
            tuple(value for key, value in fields.items() if key != "id")
            + (fields["id"],),
        )

    def _take_agent_row(self, agent_id: str, slug: str) -> sqlite3.Row | None:
        by_id = self._conn.execute(
            "SELECT * FROM argus_agents WHERE id = ?",
            (agent_id,),
        ).fetchone()
        by_slug = self._conn.execute(
            "SELECT * FROM argus_agents WHERE slug = ?",
            (slug,),
        ).fetchone()
        if by_id is not None and by_slug is not None and by_id["id"] != by_slug["id"]:
            self._retarget_agent(by_slug["id"], by_id["id"])
            self._conn.execute(
                "DELETE FROM argus_agents WHERE id = ?",
                (by_slug["id"],),
            )
            return self._conn.execute(
                "SELECT * FROM argus_agents WHERE id = ?",
                (by_id["id"],),
            ).fetchone()
        if by_slug is not None and by_slug["id"] != agent_id:
            self._retarget_agent(by_slug["id"], agent_id)
            self._conn.execute(
                "UPDATE argus_agents SET id = ? WHERE id = ?",
                (agent_id, by_slug["id"]),
            )
            return self._conn.execute(
                "SELECT * FROM argus_agents WHERE id = ?",
                (agent_id,),
            ).fetchone()
        return by_id or by_slug

    def _retarget_agent(self, old_id: str, new_id: str) -> None:
        for table in (
            "argus_assignments",
            "argus_tasks",
            "argus_findings",
            "argus_spend_log",
        ):
            self._conn.execute(
                f"UPDATE {table} SET agent_id = ? WHERE agent_id = ?",
                (new_id, old_id),
            )

    def _upsert_project_locked(self, data: dict[str, Any]) -> None:
        slug = _first_text(data.get("slug"))
        if not slug:
            raise ValueError("project slug is required")
        project_id = _first_text(data.get("id")) or slug
        existing = self._take_project_row(project_id, slug)
        now = time.time()
        metadata = data.get("metadata", data.get("metadata_json"))
        if metadata is None and existing is not None:
            metadata = existing["metadata_json"]
        tags = data.get("tags", data.get("tags_json"))
        if tags is None and existing is not None:
            tags = existing["tags_json"]
        health = data.get("health_score", None)
        if "health_score" not in data and existing is not None:
            health_value = existing["health_score"]
        elif health is None or health == "":
            health_value = None
        else:
            health_value = _as_float(health, 0.0)
        if "is_active" in data:
            active = _as_bool(data.get("is_active"), True)
        elif existing is not None:
            active = bool(existing["is_active"])
        else:
            active = True
        fields = {
            "id": project_id,
            "slug": slug,
            "name": _text_field(data, "name", existing, "name") or slug,
            "category": _text_field(data, "category", existing, "category"),
            "description": _text_field(data, "description", existing, "description"),
            "url": _text_field(data, "url", existing, "url"),
            "health_score": health_value,
            "is_active": int(active),
            "notes": _text_field(data, "notes", existing, "notes"),
            "tags_json": _dump_json(tags if tags is not None else [], "[]"),
            "metadata_json": _dump_json(metadata, "{}"),
            "created_at": _coerce_ts(
                data.get("created_at"),
                float(existing["created_at"]) if existing else now,
            )
            or now,
            "updated_at": _coerce_ts(data.get("updated_at"), now) or now,
        }
        if existing is None:
            columns = ", ".join(fields)
            placeholders = ", ".join("?" for _ in fields)
            self._conn.execute(
                f"INSERT INTO argus_projects ({columns}) VALUES ({placeholders})",
                tuple(fields.values()),
            )
            return
        assignments = ", ".join(f"{key} = ?" for key in fields if key != "id")
        self._conn.execute(
            f"UPDATE argus_projects SET {assignments} WHERE id = ?",
            tuple(value for key, value in fields.items() if key != "id")
            + (fields["id"],),
        )

    def _take_project_row(self, project_id: str, slug: str) -> sqlite3.Row | None:
        by_id = self._conn.execute(
            "SELECT * FROM argus_projects WHERE id = ?",
            (project_id,),
        ).fetchone()
        by_slug = self._conn.execute(
            "SELECT * FROM argus_projects WHERE slug = ?",
            (slug,),
        ).fetchone()
        if by_id is not None and by_slug is not None and by_id["id"] != by_slug["id"]:
            self._retarget_project(by_slug["id"], by_id["id"])
            self._conn.execute(
                "DELETE FROM argus_projects WHERE id = ?",
                (by_slug["id"],),
            )
            return self._conn.execute(
                "SELECT * FROM argus_projects WHERE id = ?",
                (by_id["id"],),
            ).fetchone()
        if by_slug is not None and by_slug["id"] != project_id:
            self._retarget_project(by_slug["id"], project_id)
            self._conn.execute(
                "UPDATE argus_projects SET id = ? WHERE id = ?",
                (project_id, by_slug["id"]),
            )
            return self._conn.execute(
                "SELECT * FROM argus_projects WHERE id = ?",
                (project_id,),
            ).fetchone()
        return by_id or by_slug

    def _retarget_project(self, old_id: str, new_id: str) -> None:
        for table in ("argus_assignments", "argus_tasks", "argus_findings"):
            self._conn.execute(
                f"UPDATE {table} SET project_id = ? WHERE project_id = ?",
                (new_id, old_id),
            )

    def _upsert_assignment_locked(self, data: dict[str, Any]) -> str | None:
        agent_id = self._resolve_agent_id(
            _first_text(data.get("agent_id")),
            _first_text(data.get("agent_slug")),
        )
        project_id = self._resolve_project_id(
            _first_text(data.get("project_id")),
            _first_text(data.get("project_slug")),
        )
        if not agent_id or not project_id:
            return None
        assignment_id = _first_text(data.get("id")) or _new_id()
        by_id = self._conn.execute(
            "SELECT * FROM argus_assignments WHERE id = ?",
            (assignment_id,),
        ).fetchone()
        by_pair = self._conn.execute(
            """
            SELECT * FROM argus_assignments
            WHERE agent_id = ? AND project_id = ?
            """,
            (agent_id, project_id),
        ).fetchone()
        if by_id is not None and by_pair is not None and by_id["id"] != by_pair["id"]:
            self._conn.execute(
                "DELETE FROM argus_assignments WHERE id = ?",
                (by_pair["id"],),
            )
            by_pair = None
        existing = by_id or by_pair
        now = time.time()
        config = data.get("config", data.get("config_json"))
        if config is None and existing is not None:
            config_json = str(existing["config_json"])
        else:
            config_json = _dump_json(config if config is not None else {}, "{}")
        if "is_active" in data:
            active = _as_bool(data.get("is_active"), True)
        elif existing is not None:
            active = bool(existing["is_active"])
        else:
            active = True
        priority = _as_int(
            data.get("priority"),
            int(existing["priority"]) if existing else 0,
        )
        created = (
            _coerce_ts(
                data.get("created_at"),
                float(existing["created_at"]) if existing else now,
            )
            or now
        )
        if existing is None:
            self._conn.execute(
                """
                INSERT INTO argus_assignments
                    (id, agent_id, project_id, priority, is_active,
                     config_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assignment_id,
                    agent_id,
                    project_id,
                    priority,
                    int(active),
                    config_json,
                    created,
                ),
            )
            return assignment_id
        target_id = _first_text(data.get("id")) or str(existing["id"])
        self._conn.execute(
            """
            UPDATE argus_assignments
            SET id = ?, agent_id = ?, project_id = ?, priority = ?,
                is_active = ?, config_json = ?, created_at = ?
            WHERE id = ?
            """,
            (
                target_id,
                agent_id,
                project_id,
                priority,
                int(active),
                config_json,
                created,
                existing["id"],
            ),
        )
        return target_id

    def _resolve_agent_id(self, agent_id: str, slug: str) -> str:
        if agent_id:
            row = self._conn.execute(
                "SELECT id FROM argus_agents WHERE id = ? OR slug = ?",
                (agent_id, agent_id),
            ).fetchone()
            if row is not None:
                return str(row["id"])
        if slug:
            row = self._conn.execute(
                "SELECT id FROM argus_agents WHERE slug = ? OR id = ?",
                (slug, slug),
            ).fetchone()
            if row is not None:
                return str(row["id"])
        return ""

    def _resolve_project_id(self, project_id: str, slug: str) -> str:
        if project_id:
            row = self._conn.execute(
                "SELECT id FROM argus_projects WHERE id = ? OR slug = ?",
                (project_id, project_id),
            ).fetchone()
            if row is not None:
                return str(row["id"])
        if slug:
            row = self._conn.execute(
                "SELECT id FROM argus_projects WHERE slug = ? OR id = ?",
                (slug, slug),
            ).fetchone()
            if row is not None:
                return str(row["id"])
        return ""

    def _upsert_setting_locked(
        self,
        key: str,
        value: Any,
        description: str,
        updated_at: float | None,
    ) -> None:
        now = updated_at if updated_at is not None else time.time()
        existing = self._conn.execute(
            "SELECT description FROM argus_settings WHERE key = ?",
            (key,),
        ).fetchone()
        kept = description or (str(existing["description"]) if existing else "")
        self._conn.execute(
            """
            INSERT INTO argus_settings (key, value_json, description, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                description = excluded.description,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(value), kept, now),
        )

    def _setting_value_locked(self, key: str) -> Any:
        row = self._conn.execute(
            "SELECT value_json FROM argus_settings WHERE key = ?",
            (key,),
        ).fetchone()
        if row is None:
            default = DEFAULT_SETTINGS.get(key)
            return default[0] if default else None
        return _load_json(row["value_json"], None)

    def settings_map(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value_json FROM argus_settings"
            ).fetchall()
        values = {str(row["key"]): _load_json(row["value_json"], None) for row in rows}
        for key, (value, _description) in DEFAULT_SETTINGS.items():
            values.setdefault(key, value)
        values["autonomy_enabled"] = _as_bool(values.get("autonomy_enabled"), False)
        return values

    def list_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT key, value_json, description, updated_at
                FROM argus_settings ORDER BY key
                """
            ).fetchall()
        items = [
            {
                "key": str(row["key"]),
                "value": _load_json(row["value_json"], None),
                "description": str(row["description"] or ""),
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]
        values = {item["key"]: item["value"] for item in items}
        for key, (value, description) in DEFAULT_SETTINGS.items():
            if key not in values:
                items.append(
                    {
                        "key": key,
                        "value": value,
                        "description": description,
                        "updated_at": None,
                    }
                )
                values[key] = value
        values["autonomy_enabled"] = _as_bool(values.get("autonomy_enabled"), False)
        return {"values": values, "items": items}

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "autonomy_enabled": lambda value: _as_bool(value, False),
            "global_daily_budget_usd": lambda value: max(0.0, _as_float(value, 15.0)),
            "max_queue_depth_per_agent": lambda value: max(0, _as_int(value, 3)),
            "max_tasks_per_cycle": lambda value: max(0, _as_int(value, 2)),
            "task_timeout_minutes": lambda value: max(1, _as_int(value, 15)),
        }
        with self._lock:
            for key, caster in allowed.items():
                if key not in updates:
                    continue
                description = DEFAULT_SETTINGS[key][1]
                self._upsert_setting_locked(
                    key,
                    caster(updates[key]),
                    description,
                    time.time(),
                )
            self._conn.commit()
        return self.list_settings()

    def list_agents(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM argus_agents ORDER BY name, slug"
            ).fetchall()
        return [_agent_from_row(row) for row in rows]

    def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM argus_agents WHERE id = ? OR slug = ?",
                (agent_id, agent_id),
            ).fetchone()
        return _agent_from_row(row) if row else None

    def update_agent(self, agent_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        current = self.get_agent(agent_id)
        if current is None:
            raise KeyError(agent_id)
        allowed = {
            "name",
            "role",
            "system_prompt",
            "glyph",
            "color",
            "domain",
            "default_interval_ms",
            "cron_expr",
            "primary_model",
            "fallback_model",
            "max_daily_spend_usd",
            "consecutive_failure_limit",
            "requires_approval",
            "is_enabled",
            "status",
            "notes",
        }
        sets: list[str] = []
        values: list[Any] = []
        for key, value in updates.items():
            if key not in allowed:
                continue
            if key in {"requires_approval", "is_enabled"}:
                value = int(_as_bool(value))
            elif key in {"default_interval_ms", "consecutive_failure_limit"}:
                value = _as_int(value, int(current[key]))
            elif key == "max_daily_spend_usd":
                value = max(0.0, _as_float(value, float(current[key])))
            elif value is None:
                value = ""
            else:
                value = value
            sets.append(f"{key} = ?")
            values.append(value)
        enabling = "is_enabled" in updates and _as_bool(updates.get("is_enabled"))
        if enabling:
            sets.append("consecutive_failures = ?")
            values.append(0)
            if current.get("status") == "disabled" and "status" not in updates:
                sets.append("status = ?")
                values.append("idle")
        if not sets:
            return current
        sets.append("updated_at = ?")
        values.append(time.time())
        values.append(current["id"])
        with self._lock:
            self._conn.execute(
                f"UPDATE argus_agents SET {', '.join(sets)} WHERE id = ?",
                tuple(values),
            )
            self._conn.commit()
        updated = self.get_agent(current["id"])
        if updated is None:  # pragma: no cover
            raise KeyError(agent_id)
        return updated

    def record_agent_run(
        self,
        agent_id: str,
        *,
        success: bool,
        when: float | None = None,
    ) -> dict[str, Any]:
        """Update the strike counter and disable the agent after the limit."""
        agent = self.get_agent(agent_id)
        if agent is None:
            raise KeyError(agent_id)
        now = time.time() if when is None else when
        if success:
            failures = 0
            status = "idle"
            enabled = bool(agent["is_enabled"])
        else:
            failures = int(agent["consecutive_failures"]) + 1
            limit = int(agent["consecutive_failure_limit"] or 3)
            if failures >= limit:
                status = "disabled"
                enabled = False
            else:
                status = "error"
                enabled = bool(agent["is_enabled"])
        with self._lock:
            self._conn.execute(
                """
                UPDATE argus_agents
                SET consecutive_failures = ?, is_enabled = ?, status = ?,
                    last_run_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (failures, int(enabled), status, now, now, agent["id"]),
            )
            self._conn.commit()
        updated = self.get_agent(agent["id"])
        if updated is None:  # pragma: no cover
            raise KeyError(agent_id)
        return updated

    def touch_agent_schedule(self, agent_id: str, when: float | None = None) -> None:
        now = time.time() if when is None else when
        with self._lock:
            self._conn.execute(
                """
                UPDATE argus_agents
                SET last_run_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, agent_id),
            )
            self._conn.commit()

    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM argus_projects ORDER BY category, name, slug"
            ).fetchall()
        return [_project_from_row(row) for row in rows]

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM argus_projects WHERE id = ? OR slug = ?",
                (project_id, project_id),
            ).fetchone()
        return _project_from_row(row) if row else None

    def create_project(self, data: dict[str, Any]) -> dict[str, Any]:
        name = _first_text(data.get("name"))
        if not name:
            raise ValueError("project name is required")
        slug = _first_text(data.get("slug")) or _slugify(name)
        project_id = _first_text(data.get("id")) or _new_id()
        payload = {
            "id": project_id,
            "slug": slug,
            "name": name,
            "category": data.get("category") or "",
            "description": data.get("description") or "",
            "url": data.get("url") or "",
            "health_score": data.get("health_score"),
            "is_active": data.get("is_active", True),
            "notes": data.get("notes") or "",
            "tags": data.get("tags") or [],
            "metadata": data.get("metadata") or {},
        }
        with self._lock:
            self._upsert_project_locked(payload)
            self._conn.commit()
        created = self.get_project(project_id)
        if created is None:  # pragma: no cover
            raise RuntimeError("project missing after insert")
        return created

    def update_project(
        self,
        project_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        current = self.get_project(project_id)
        if current is None:
            raise KeyError(project_id)
        merged = {
            "id": current["id"],
            "slug": updates.get("slug", current["slug"]),
            "name": updates.get("name", current["name"]),
            "category": updates.get("category", current["category"]),
            "description": updates.get("description", current["description"]),
            "url": updates.get("url", current["url"]),
            "health_score": updates.get("health_score", current["health_score"]),
            "is_active": updates.get("is_active", current["is_active"]),
            "notes": updates.get("notes", current["notes"]),
            "tags": updates.get("tags", current["tags"]),
            "metadata": updates.get("metadata", current["metadata"]),
            "created_at": current["created_at"],
        }
        with self._lock:
            self._upsert_project_locked(merged)
            self._conn.commit()
        updated = self.get_project(current["id"])
        if updated is None:  # pragma: no cover
            raise KeyError(project_id)
        return updated

    def list_assignments(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT a.*, ag.slug AS agent_slug, ag.name AS agent_name,
                       p.slug AS project_slug, p.name AS project_name,
                       p.category AS project_category
                FROM argus_assignments a
                LEFT JOIN argus_agents ag ON ag.id = a.agent_id
                LEFT JOIN argus_projects p ON p.id = a.project_id
                ORDER BY a.priority DESC, a.created_at ASC
                """
            ).fetchall()
        return [_assignment_from_row(row) for row in rows]

    def create_assignment(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            assignment_id = self._upsert_assignment_locked(data)
            if assignment_id is None:
                raise KeyError("agent or project was not found")
            self._conn.commit()
        created = self.get_assignment(assignment_id)
        if created is None:  # pragma: no cover
            raise RuntimeError("assignment missing after insert")
        return created

    def get_assignment(self, assignment_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT a.*, ag.slug AS agent_slug, ag.name AS agent_name,
                       p.slug AS project_slug, p.name AS project_name,
                       p.category AS project_category
                FROM argus_assignments a
                LEFT JOIN argus_agents ag ON ag.id = a.agent_id
                LEFT JOIN argus_projects p ON p.id = a.project_id
                WHERE a.id = ?
                """,
                (assignment_id,),
            ).fetchone()
        return _assignment_from_row(row) if row else None

    def delete_assignment(self, assignment_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM argus_assignments WHERE id = ?",
                (assignment_id,),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def top_project_for_agent(self, agent_id: str) -> dict[str, Any] | None:
        agent = self.get_agent(agent_id)
        if agent is None:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT p.*
                FROM argus_assignments a
                JOIN argus_projects p ON p.id = a.project_id
                WHERE a.agent_id = ? AND a.is_active = 1 AND p.is_active = 1
                ORDER BY a.priority DESC, a.created_at ASC
                LIMIT 1
                """,
                (agent["id"],),
            ).fetchone()
        return _project_from_row(row) if row else None

    def create_task(
        self,
        *,
        agent_id: str,
        project_id: str | None,
        prompt: str,
        status: str,
        requires_approval: bool,
    ) -> dict[str, Any]:
        if status not in _TASK_STATUSES:
            raise ValueError(f"unsupported task status: {status}")
        agent = self.get_agent(agent_id)
        if agent is None:
            raise KeyError(agent_id)
        now = time.time()
        task_id = _new_id()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO argus_tasks (
                    id, agent_id, project_id, prompt, status, requires_approval,
                    model_used, provider_used, fallback_used, output_text,
                    error_text, input_tokens, output_tokens, estimated_cost_usd,
                    created_at, started_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, '', '', 0, '', '', 0, 0, 0, ?, NULL, NULL)
                """,
                (
                    task_id,
                    agent["id"],
                    project_id,
                    prompt,
                    status,
                    int(requires_approval),
                    now,
                ),
            )
            self._conn.commit()
        created = self.get_task(task_id)
        if created is None:  # pragma: no cover
            raise RuntimeError("task missing after insert")
        return created

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM argus_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
        return _task_from_row(row) if row else None

    def list_tasks(
        self,
        *,
        status: str | None = None,
        agent_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if agent_id:
            agent = self.get_agent(agent_id)
            clauses.append("agent_id = ?")
            params.append(agent["id"] if agent else agent_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM argus_tasks
                {where}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_task_from_row(row) for row in rows]

    def update_task(self, task_id: str, **fields: Any) -> dict[str, Any]:
        current = self.get_task(task_id)
        if current is None:
            raise KeyError(task_id)
        allowed = {
            "status",
            "model_used",
            "provider_used",
            "fallback_used",
            "output_text",
            "error_text",
            "input_tokens",
            "output_tokens",
            "estimated_cost_usd",
            "started_at",
            "completed_at",
            "prompt",
        }
        sets: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "status" and value not in _TASK_STATUSES:
                raise ValueError(f"unsupported task status: {value}")
            if key == "fallback_used":
                value = int(_as_bool(value))
            sets.append(f"{key} = ?")
            values.append(value)
        if not sets:
            return current
        values.append(task_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE argus_tasks SET {', '.join(sets)} WHERE id = ?",
                tuple(values),
            )
            self._conn.commit()
        updated = self.get_task(task_id)
        if updated is None:  # pragma: no cover
            raise KeyError(task_id)
        return updated

    def count_open_tasks(self, agent_id: str) -> int:
        agent = self.get_agent(agent_id)
        if agent is None:
            return 0
        marks = ", ".join("?" for _ in _OPEN_TASK_STATUSES)
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT COUNT(*) AS n FROM argus_tasks
                WHERE agent_id = ? AND status IN ({marks})
                """,
                (agent["id"], *_OPEN_TASK_STATUSES),
            ).fetchone()
        return int(row["n"]) if row else 0

    def add_finding(
        self,
        *,
        agent_id: str | None,
        project_id: str | None,
        task_id: str | None,
        priority: str,
        title: str,
        summary: str,
    ) -> dict[str, Any]:
        clean_priority = priority if priority in _FINDING_PRIORITIES else "P2"
        now = time.time()
        finding_id = _new_id()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO argus_findings (
                    id, agent_id, project_id, task_id, priority, title,
                    summary, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
                """,
                (
                    finding_id,
                    agent_id,
                    project_id,
                    task_id,
                    clean_priority,
                    title.strip(),
                    summary.strip(),
                    now,
                    now,
                ),
            )
            self._conn.commit()
        created = self.get_finding(finding_id)
        if created is None:  # pragma: no cover
            raise RuntimeError("finding missing after insert")
        return created

    def get_finding(self, finding_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM argus_findings WHERE id = ?",
                (finding_id,),
            ).fetchone()
        return _finding_from_row(row) if row else None

    def list_findings(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        agent_id: str | None = None,
        project_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if priority:
            clauses.append("priority = ?")
            params.append(priority)
        if agent_id:
            agent = self.get_agent(agent_id)
            clauses.append("agent_id = ?")
            params.append(agent["id"] if agent else agent_id)
        if project_id:
            project = self.get_project(project_id)
            clauses.append("project_id = ?")
            params.append(project["id"] if project else project_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM argus_findings
                {where}
                ORDER BY
                    CASE priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END,
                    created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_finding_from_row(row) for row in rows]

    def update_finding(
        self,
        finding_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        current = self.get_finding(finding_id)
        if current is None:
            raise KeyError(finding_id)
        status = updates.get("status", current["status"])
        if status not in _FINDING_STATUSES:
            raise ValueError(f"unsupported finding status: {status}")
        priority = updates.get("priority", current["priority"])
        if priority not in _FINDING_PRIORITIES:
            raise ValueError(f"unsupported finding priority: {priority}")
        title = updates.get("title", current["title"])
        summary = updates.get("summary", current["summary"])
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE argus_findings
                SET status = ?, priority = ?, title = ?, summary = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, priority, title, summary, now, finding_id),
            )
            self._conn.commit()
        updated = self.get_finding(finding_id)
        if updated is None:  # pragma: no cover
            raise KeyError(finding_id)
        return updated

    def add_spend(
        self,
        *,
        agent_id: str | None,
        task_id: str | None,
        model: str,
        provider: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        created_at: float | None = None,
    ) -> dict[str, Any]:
        now = time.time() if created_at is None else created_at
        spend_id = _new_id()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO argus_spend_log (
                    id, agent_id, task_id, model, provider, input_tokens,
                    output_tokens, cost_usd, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    spend_id,
                    agent_id,
                    task_id,
                    model,
                    provider,
                    int(input_tokens),
                    int(output_tokens),
                    float(cost_usd),
                    now,
                ),
            )
            self._conn.commit()
        return {
            "id": spend_id,
            "agent_id": agent_id,
            "task_id": task_id,
            "model": model,
            "provider": provider,
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "cost_usd": float(cost_usd),
            "created_at": now,
        }

    def spend_since(self, since: float, agent_id: str | None = None) -> float:
        with self._lock:
            if agent_id:
                row = self._conn.execute(
                    """
                    SELECT COALESCE(SUM(cost_usd), 0) AS total
                    FROM argus_spend_log
                    WHERE created_at >= ? AND agent_id = ?
                    """,
                    (since, agent_id),
                ).fetchone()
            else:
                row = self._conn.execute(
                    """
                    SELECT COALESCE(SUM(cost_usd), 0) AS total
                    FROM argus_spend_log
                    WHERE created_at >= ?
                    """,
                    (since,),
                ).fetchone()
        return float(row["total"]) if row else 0.0

    def summary(self, now: float | None = None) -> dict[str, Any]:
        settings = self.settings_map()
        day = start_of_utc_day(now)
        with self._lock:
            agents = int(
                self._conn.execute("SELECT COUNT(*) FROM argus_agents").fetchone()[0]
            )
            ventures = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM argus_projects WHERE is_active = 1"
                ).fetchone()[0]
            )
            assignments = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM argus_assignments WHERE is_active = 1"
                ).fetchone()[0]
            )
            pending = int(
                self._conn.execute(
                    """
                    SELECT COUNT(*) FROM argus_tasks
                    WHERE status = 'pending_approval'
                    """
                ).fetchone()[0]
            )
            finding_rows = self._conn.execute(
                """
                SELECT priority, COUNT(*) AS n
                FROM argus_findings
                WHERE status = 'open'
                GROUP BY priority
                """
            ).fetchall()
        open_findings = {priority: 0 for priority in _FINDING_PRIORITIES}
        for row in finding_rows:
            priority = str(row["priority"])
            if priority in open_findings:
                open_findings[priority] = int(row["n"])
        budget = _as_float(settings.get("global_daily_budget_usd"), 15.0)
        return {
            "agents": agents,
            "active_ventures": ventures,
            "assignments": assignments,
            "open_findings": open_findings,
            "pending_approvals": pending,
            "today_spend_usd": self.spend_since(day),
            "global_daily_budget_usd": budget,
            "autonomy_enabled": _as_bool(settings.get("autonomy_enabled"), False),
        }

    def count_rows(self) -> dict[str, int]:
        """Live table counts for the portfolio store."""
        queries = {
            "agents": "SELECT COUNT(*) AS n FROM argus_agents",
            "projects": "SELECT COUNT(*) AS n FROM argus_projects",
            "assignments": "SELECT COUNT(*) AS n FROM argus_assignments",
            "tasks": "SELECT COUNT(*) AS n FROM argus_tasks",
        }
        with self._lock:
            return {
                key: int(self._conn.execute(sql).fetchone()["n"])
                for key, sql in queries.items()
            }


def _text_field(
    data: dict[str, Any],
    key: str,
    existing: sqlite3.Row | None,
    column: str,
) -> str:
    if key in data and data[key] is not None:
        return str(data[key])
    if existing is not None:
        return str(existing[column] or "")
    return ""


def _slugify(value: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in value.strip())
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("-") or _new_id()


def _agent_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "role": row["role"],
        "system_prompt": row["system_prompt"],
        "glyph": row["glyph"],
        "color": row["color"],
        "domain": row["domain"],
        "default_interval_ms": int(row["default_interval_ms"] or 0),
        "cron_expr": row["cron_expr"] or "",
        "primary_model": row["primary_model"] or "",
        "fallback_model": row["fallback_model"] or FALLBACK_MODEL,
        "max_daily_spend_usd": float(row["max_daily_spend_usd"] or 0),
        "consecutive_failure_limit": int(row["consecutive_failure_limit"] or 3),
        "consecutive_failures": int(row["consecutive_failures"] or 0),
        "requires_approval": bool(row["requires_approval"]),
        "is_enabled": bool(row["is_enabled"]),
        "status": row["status"] or "idle",
        "last_run_at": row["last_run_at"],
        "notes": row["notes"] or "",
        "metadata": _load_json(row["metadata_json"], {}),
        "runtime_config": _load_json(row["runtime_config_json"], {}),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _project_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "category": row["category"] or "",
        "description": row["description"] or "",
        "url": row["url"] or "",
        "health_score": row["health_score"],
        "is_active": bool(row["is_active"]),
        "notes": row["notes"] or "",
        "tags": _load_json(row["tags_json"], []),
        "metadata": _load_json(row["metadata_json"], {}),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _assignment_from_row(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "agent_id": row["agent_id"],
        "project_id": row["project_id"],
        "agent_slug": row["agent_slug"] if "agent_slug" in keys else "",
        "agent_name": row["agent_name"] if "agent_name" in keys else "",
        "project_slug": row["project_slug"] if "project_slug" in keys else "",
        "project_name": row["project_name"] if "project_name" in keys else "",
        "project_category": (
            row["project_category"] if "project_category" in keys else ""
        ),
        "priority": int(row["priority"] or 0),
        "is_active": bool(row["is_active"]),
        "config": _load_json(row["config_json"], {}),
        "created_at": row["created_at"],
    }


def _task_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "agent_id": row["agent_id"],
        "project_id": row["project_id"],
        "prompt": row["prompt"] or "",
        "status": row["status"],
        "requires_approval": bool(row["requires_approval"]),
        "model_used": row["model_used"] or "",
        "provider_used": row["provider_used"] or "",
        "fallback_used": bool(row["fallback_used"]),
        "output_text": row["output_text"] or "",
        "error_text": row["error_text"] or "",
        "input_tokens": int(row["input_tokens"] or 0),
        "output_tokens": int(row["output_tokens"] or 0),
        "estimated_cost_usd": float(row["estimated_cost_usd"] or 0),
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "completed_at": row["completed_at"],
    }


def _finding_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "agent_id": row["agent_id"],
        "project_id": row["project_id"],
        "task_id": row["task_id"],
        "priority": row["priority"],
        "title": row["title"],
        "summary": row["summary"] or "",
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def reset_argus_store() -> None:
    """Drop the cached connection so tests can point at a new home."""
    global _store
    with _store_lock:
        if _store is not None:
            _store.close()
        _store = None


def get_argus_store() -> ArgusStore:
    """Return the process-wide store, seeding it once when the DB is empty."""
    global _store
    path = get_config_dir() / "argus.db"
    with _store_lock:
        if _store is None or _store.path != path:
            if _store is not None:
                _store.close()
            _store = ArgusStore(path)
            _store.maybe_seed()
        return _store
