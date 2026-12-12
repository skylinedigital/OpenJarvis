"""SQLite store for the Master Chief of Staff.

The database lives at ``$OPENJARVIS_HOME/cos.db`` and uses WAL. It holds
operator directives, executive briefs, and the CoS configuration. Live
portfolio data stays in Argus and the Memory Brain; this module ships no
private ventures, credentials, or agent prompts.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from openjarvis.core.paths import get_config_dir
from openjarvis.server.argus_store import start_of_utc_day

CODENAME = "MASTER_COS"
DEFAULT_MODEL = "claude-sonnet-4-6"
DEFAULT_FALLBACK = "openrouter/auto"
DEFAULT_TITLE = "Chief of Staff"
DEFAULT_DAILY_BUDGET_USD = 5.0
DEFAULT_BRIEF_FOCUS = (
    "Priorities, checklist health, spend versus budget, and decisions "
    "that need a person."
)
DEFAULT_SYSTEM_PROMPT = (
    "You are the Chief of Staff coordinating specialist portfolio agents. "
    "Turn an operator directive into a delegation plan, then synthesize "
    "their checklist results into one executive report. "
    "Never approve build, deploy, or other human-gated actions yourself. "
    "Use only the agents, projects, and findings provided. "
    "Do not invent organizations, people, or credentials. "
    "State priorities, owners, cost, and the decision a person must make."
)

DIRECTIVE_STATUSES = (
    "planning",
    "awaiting_confirmation",
    "executing",
    "completed",
    "partial",
    "failed",
    "cancelled",
)
BRIEF_PERIODS = ("daily", "on_demand", "mission")
_CONFIG_FIELDS = (
    "title",
    "model",
    "fallback_model",
    "system_prompt",
    "daily_budget_usd",
    "brief_focus",
)

_lock = threading.Lock()
_store: CosStore | None = None


def _new_id() -> str:
    return uuid.uuid4().hex


def _dump(value: Any, fallback: str) -> str:
    if value is None:
        return fallback
    return json.dumps(value)


def _load(value: Any, fallback: Any) -> Any:
    if value is None or value == "":
        return fallback
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


class CosStore:
    """One WAL database of CoS config, directives, and briefs."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._create_schema()
        self._ensure_config()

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
            CREATE TABLE IF NOT EXISTS cos_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                codename TEXT NOT NULL DEFAULT 'MASTER_COS',
                title TEXT NOT NULL DEFAULT 'Chief of Staff',
                model TEXT NOT NULL DEFAULT 'claude-sonnet-4-6',
                fallback_model TEXT NOT NULL DEFAULT 'openrouter/auto',
                system_prompt TEXT NOT NULL DEFAULT '',
                daily_budget_usd REAL NOT NULL DEFAULT 5.0,
                brief_focus TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS cos_directives (
                id TEXT PRIMARY KEY,
                directive TEXT NOT NULL,
                status TEXT NOT NULL,
                reasoning TEXT NOT NULL DEFAULT '',
                plan_json TEXT NOT NULL DEFAULT '[]',
                batch_ids_json TEXT NOT NULL DEFAULT '[]',
                estimated_cost_usd REAL NOT NULL DEFAULT 0,
                actual_cost_usd REAL NOT NULL DEFAULT 0,
                executive_summary TEXT NOT NULL DEFAULT '',
                brain_note_path TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                completed_at REAL
            );

            CREATE TABLE IF NOT EXISTS cos_briefs (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                period TEXT NOT NULL,
                summary_markdown TEXT NOT NULL DEFAULT '',
                top_priorities_json TEXT NOT NULL DEFAULT '[]',
                decisions_needed_json TEXT NOT NULL DEFAULT '[]',
                agent_health_json TEXT NOT NULL DEFAULT '[]',
                metrics_json TEXT NOT NULL DEFAULT '{}',
                brain_note_path TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS cos_spend (
                id TEXT PRIMARY KEY,
                model TEXT NOT NULL DEFAULT '',
                cost_usd REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_cos_directives_status
                ON cos_directives(status, created_at);
            CREATE INDEX IF NOT EXISTS idx_cos_briefs_created
                ON cos_briefs(created_at);
            CREATE INDEX IF NOT EXISTS idx_cos_spend_created
                ON cos_spend(created_at);
            """
        )
        self._conn.commit()

    def _ensure_config(self) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO cos_config (
                    id, codename, title, model, fallback_model, system_prompt,
                    daily_budget_usd, brief_focus, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    CODENAME,
                    DEFAULT_TITLE,
                    DEFAULT_MODEL,
                    DEFAULT_FALLBACK,
                    DEFAULT_SYSTEM_PROMPT,
                    DEFAULT_DAILY_BUDGET_USD,
                    DEFAULT_BRIEF_FOCUS,
                    now,
                ),
            )
            self._conn.commit()

    def get_config(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM cos_config WHERE id = 1").fetchone()
        if row is None:  # pragma: no cover
            self._ensure_config()
            return self.get_config()
        return _config_from_row(row)

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        current = self.get_config()
        sets = ["updated_at = ?"]
        values: list[Any] = [time.time()]
        for key in _CONFIG_FIELDS:
            if key not in updates or updates[key] is None:
                continue
            value = updates[key]
            if key == "daily_budget_usd":
                try:
                    value = float(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError("daily_budget_usd must be a number") from exc
                if value < 0:
                    raise ValueError("daily_budget_usd must be zero or more")
            else:
                value = str(value).strip()
                if not value:
                    raise ValueError(f"{key} is required")
            if value == current[key]:
                continue
            sets.append(f"{key} = ?")
            values.append(value)
        if len(sets) > 1:
            values.append(1)
            with self._lock:
                self._conn.execute(
                    f"UPDATE cos_config SET {', '.join(sets)} WHERE id = ?",
                    tuple(values),
                )
                self._conn.commit()
        return self.get_config()

    def create_directive(
        self,
        *,
        directive: str,
        status: str,
        reasoning: str = "",
        plan: list[dict[str, Any]] | None = None,
        estimated_cost_usd: float = 0.0,
    ) -> dict[str, Any]:
        if status not in DIRECTIVE_STATUSES:
            raise ValueError(f"unsupported directive status: {status}")
        now = time.time()
        directive_id = _new_id()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cos_directives (
                    id, directive, status, reasoning, plan_json, batch_ids_json,
                    estimated_cost_usd, actual_cost_usd, executive_summary,
                    brain_note_path, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, '[]', ?, 0, '', '', ?, ?, NULL)
                """,
                (
                    directive_id,
                    directive,
                    status,
                    reasoning or "",
                    _dump(plan or [], "[]"),
                    float(estimated_cost_usd),
                    now,
                    now,
                ),
            )
            self._conn.commit()
        created = self.get_directive(directive_id)
        if created is None:  # pragma: no cover
            raise RuntimeError("directive missing after insert")
        return created

    def get_directive(self, directive_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cos_directives WHERE id = ?",
                (directive_id,),
            ).fetchone()
        return _directive_from_row(row) if row else None

    def list_directives(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        params: list[Any] = []
        where = ""
        if status:
            if status not in DIRECTIVE_STATUSES:
                raise ValueError(f"unsupported directive status: {status}")
            where = "WHERE status = ?"
            params.append(status)
        params.append(max(1, min(int(limit), 200)))
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM cos_directives
                {where}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_directive_from_row(row) for row in rows]

    def update_directive(self, directive_id: str, **fields: Any) -> dict[str, Any]:
        current = self.get_directive(directive_id)
        if current is None:
            raise KeyError(directive_id)
        column = {
            "plan": "plan_json",
            "batch_ids": "batch_ids_json",
        }
        allowed = {
            "status",
            "reasoning",
            "plan",
            "batch_ids",
            "estimated_cost_usd",
            "actual_cost_usd",
            "executive_summary",
            "brain_note_path",
            "completed_at",
        }
        sets = ["updated_at = ?"]
        values: list[Any] = [time.time()]
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "status" and value not in DIRECTIVE_STATUSES:
                raise ValueError(f"unsupported directive status: {value}")
            if key in {"plan", "batch_ids"}:
                value = _dump(value, "[]")
            sets.append(f"{column.get(key, key)} = ?")
            values.append(value)
        values.append(directive_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE cos_directives SET {', '.join(sets)} WHERE id = ?",
                tuple(values),
            )
            self._conn.commit()
        updated = self.get_directive(directive_id)
        if updated is None:  # pragma: no cover
            raise KeyError(directive_id)
        return updated

    def claim_for_execution(self, directive_id: str) -> dict[str, Any] | None:
        """Move awaiting_confirmation -> executing exactly once."""
        now = time.time()
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE cos_directives
                SET status = 'executing', updated_at = ?
                WHERE id = ? AND status = 'awaiting_confirmation'
                """,
                (now, directive_id),
            )
            self._conn.commit()
            if cursor.rowcount != 1:
                return None
        return self.get_directive(directive_id)

    def add_brief(
        self,
        *,
        title: str,
        period: str,
        summary_markdown: str,
        top_priorities: list[Any],
        decisions_needed: list[Any],
        agent_health: list[Any],
        metrics: dict[str, Any],
        brain_note_path: str = "",
    ) -> dict[str, Any]:
        if period not in BRIEF_PERIODS:
            raise ValueError(f"unsupported brief period: {period}")
        now = time.time()
        brief_id = _new_id()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cos_briefs (
                    id, title, period, summary_markdown, top_priorities_json,
                    decisions_needed_json, agent_health_json, metrics_json,
                    brain_note_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    brief_id,
                    title,
                    period,
                    summary_markdown,
                    _dump(top_priorities, "[]"),
                    _dump(decisions_needed, "[]"),
                    _dump(agent_health, "[]"),
                    _dump(metrics, "{}"),
                    brain_note_path or "",
                    now,
                ),
            )
            self._conn.commit()
        created = self.get_brief(brief_id)
        if created is None:  # pragma: no cover
            raise RuntimeError("brief missing after insert")
        return created

    def get_brief(self, brief_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cos_briefs WHERE id = ?",
                (brief_id,),
            ).fetchone()
        return _brief_from_row(row) if row else None

    def list_briefs(self, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM cos_briefs
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [_brief_from_row(row) for row in rows]

    def latest_brief(self) -> dict[str, Any] | None:
        rows = self.list_briefs(limit=1)
        return rows[0] if rows else None

    def add_spend(self, *, model: str, cost_usd: float) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cos_spend (id, model, cost_usd, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (_new_id(), model, float(cost_usd), now),
            )
            self._conn.commit()

    def spend_since(self, since: float | None = None) -> float:
        start = start_of_utc_day() if since is None else since
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COALESCE(SUM(cost_usd), 0) AS total
                FROM cos_spend
                WHERE created_at >= ?
                """,
                (start,),
            ).fetchone()
        return float(row["total"]) if row else 0.0


def _config_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "codename": row["codename"] or CODENAME,
        "title": row["title"] or DEFAULT_TITLE,
        "model": row["model"] or DEFAULT_MODEL,
        "fallback_model": row["fallback_model"] or DEFAULT_FALLBACK,
        "system_prompt": row["system_prompt"] or "",
        "daily_budget_usd": float(row["daily_budget_usd"] or 0),
        "brief_focus": row["brief_focus"] or "",
        "updated_at": row["updated_at"],
    }


def _directive_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "directive": row["directive"] or "",
        "status": row["status"],
        "reasoning": row["reasoning"] or "",
        "plan": _load(row["plan_json"], []),
        "batch_ids": _load(row["batch_ids_json"], []),
        "estimated_cost_usd": float(row["estimated_cost_usd"] or 0),
        "actual_cost_usd": float(row["actual_cost_usd"] or 0),
        "executive_summary": row["executive_summary"] or "",
        "brain_note_path": row["brain_note_path"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
    }


def _brief_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"] or "",
        "period": row["period"],
        "summary_markdown": row["summary_markdown"] or "",
        "top_priorities": _load(row["top_priorities_json"], []),
        "decisions_needed": _load(row["decisions_needed_json"], []),
        "agent_health": _load(row["agent_health_json"], []),
        "metrics": _load(row["metrics_json"], {}),
        "brain_note_path": row["brain_note_path"] or "",
        "created_at": row["created_at"],
    }


def reset_cos_store() -> None:
    """Drop the cached connection so tests can point at a new home."""
    global _store
    with _lock:
        if _store is not None:
            _store.close()
        _store = None


def get_cos_store() -> CosStore:
    """Return the process-wide CoS store."""
    global _store
    path = get_config_dir() / "cos.db"
    with _lock:
        if _store is None or _store.path != path:
            if _store is not None:
                _store.close()
            _store = CosStore(path)
        return _store
