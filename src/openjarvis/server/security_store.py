"""SQLite ledger for spend, revocable sessions, and auth lockouts.

One database keeps the controls that must survive a process restart:
the daily budget, hashed browser sessions, and failed-login counters.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from openjarvis.core.paths import get_config_dir

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None
_conn_path: Path | None = None

_DEFAULT_INPUT_PER_MILLION = 3.0
_DEFAULT_OUTPUT_PER_MILLION = 15.0


class BudgetCapExceeded(Exception):
    """A chat request would pass the persisted daily cap or token limit."""

    def __init__(self, detail: str, status_code: int = 402) -> None:
        super().__init__(detail)
        self.status_code = status_code


def security_db_path() -> Path:
    """Path of the hardening database. Tests override it with an env var."""
    override = os.environ.get("OPENJARVIS_SECURITY_DB", "").strip()
    if override:
        return Path(override)
    return get_config_dir() / "security.db"


def max_daily_budget_usd() -> float:
    """Hard ceiling. API callers cannot raise a daily cap above this."""
    raw = os.environ.get("OPENJARVIS_MAX_DAILY_BUDGET_USD", "50.0").strip()
    try:
        value = float(raw)
    except ValueError:
        return 50.0
    if value < 0:
        return 50.0
    return value


def exceeds_daily_ceiling(amount: float) -> bool:
    return float(amount) > max_daily_budget_usd() + 1e-9


def close_security_store() -> None:
    """Drop the cached connection so the next call reopens the file."""
    global _conn, _conn_path
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn = None
        _conn_path = None


def _connect() -> sqlite3.Connection:
    global _conn, _conn_path
    path = security_db_path()
    if _conn is not None and _conn_path == path:
        return _conn
    if _conn is not None:
        _conn.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    _init(conn)
    _conn = conn
    _conn_path = path
    return conn


def _init(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS budget_limits (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            daily_cap_usd REAL NOT NULL,
            max_tokens_per_day INTEGER,
            max_requests_per_hour INTEGER,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS spend_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            day TEXT NOT NULL,
            source TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            prompt_tokens INTEGER NOT NULL,
            completion_tokens INTEGER NOT NULL,
            cost_usd REAL NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_spend_day
            ON spend_ledger(day, created_at);
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            revoked_at REAL
        );
        CREATE TABLE IF NOT EXISTS auth_failures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_key TEXT NOT NULL,
            attempted_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_auth_failures_key
            ON auth_failures(client_key, attempted_at);
        """
    )
    conn.commit()


def _utc_day(moment: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(moment))


def _ensure_limits(conn: sqlite3.Connection, now: float) -> None:
    row = conn.execute("SELECT id FROM budget_limits WHERE id = 1").fetchone()
    if row is not None:
        return
    conn.execute(
        """
        INSERT INTO budget_limits (
            id, daily_cap_usd, max_tokens_per_day, max_requests_per_hour, updated_at
        ) VALUES (1, ?, NULL, NULL, ?)
        """,
        (max_daily_budget_usd(), now),
    )


def get_budget_state(now: float | None = None) -> dict[str, Any]:
    """Limits plus today's spend. The advertised cap never exceeds the ceiling."""
    moment = time.time() if now is None else now
    day = _utc_day(moment)
    hour_start = moment - 3600.0
    with _lock:
        conn = _connect()
        _ensure_limits(conn, moment)
        limits = conn.execute("SELECT * FROM budget_limits WHERE id = 1").fetchone()
        spend = conn.execute(
            """
            SELECT
                COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens,
                COALESCE(SUM(cost_usd), 0) AS cost,
                COALESCE(SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END), 0)
                    AS requests_hour
            FROM spend_ledger
            WHERE day = ?
            """,
            (hour_start, day),
        ).fetchone()
        conn.commit()
    stored_cap = float(limits["daily_cap_usd"])
    ceiling = max_daily_budget_usd()
    return {
        "limits": {
            "daily_cap_usd": min(stored_cap, ceiling),
            "max_tokens_per_day": limits["max_tokens_per_day"],
            "max_requests_per_hour": limits["max_requests_per_hour"],
        },
        "usage": {
            "tokens_today": int(spend["tokens"] or 0),
            "requests_this_hour": int(spend["requests_hour"] or 0),
            "spend_today_usd": float(spend["cost"] or 0.0),
        },
    }


def update_budget_limits(
    *,
    daily_cap_usd: float | None = None,
    max_tokens_per_day: int | None = None,
    max_requests_per_hour: int | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Persist limit changes. ``daily_cap_usd`` above the ceiling is rejected."""
    if daily_cap_usd is not None and exceeds_daily_ceiling(daily_cap_usd):
        ceiling = max_daily_budget_usd()
        raise ValueError(f"daily_cap_usd cannot exceed the server ceiling ({ceiling})")
    moment = time.time() if now is None else now
    with _lock:
        conn = _connect()
        _ensure_limits(conn, moment)
        current = conn.execute("SELECT * FROM budget_limits WHERE id = 1").fetchone()
        cap = (
            float(current["daily_cap_usd"])
            if daily_cap_usd is None
            else float(daily_cap_usd)
        )
        tokens = (
            current["max_tokens_per_day"]
            if max_tokens_per_day is None
            else max_tokens_per_day
        )
        requests = (
            current["max_requests_per_hour"]
            if max_requests_per_hour is None
            else max_requests_per_hour
        )
        conn.execute(
            """
            UPDATE budget_limits
            SET daily_cap_usd = ?, max_tokens_per_day = ?,
                max_requests_per_hour = ?, updated_at = ?
            WHERE id = 1
            """,
            (cap, tokens, requests, moment),
        )
        conn.commit()
    return get_budget_state(moment)


def estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def estimate_chat_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    """Conservative USD estimate used when a provider price is unknown."""
    return (
        prompt_tokens * _DEFAULT_INPUT_PER_MILLION
        + completion_tokens * _DEFAULT_OUTPUT_PER_MILLION
    ) / 1_000_000


def account_chat_usage(
    *,
    model: str,
    messages: list[Any],
    max_tokens: int,
    now: float | None = None,
) -> dict[str, Any]:
    """Reserve estimated chat spend against the persisted daily cap.

    The reservation is written before the model call so a restart cannot
    drop the charge, and so concurrent requests share one counter.
    """
    prompt_tokens = 0
    for message in messages:
        content = getattr(message, "content", "") or ""
        prompt_tokens += estimate_text_tokens(str(content))
    completion_tokens = max(0, int(max_tokens))
    cost = estimate_chat_cost_usd(prompt_tokens, completion_tokens)
    moment = time.time() if now is None else now
    day = _utc_day(moment)
    with _lock:
        conn = _connect()
        _ensure_limits(conn, moment)
        limits = conn.execute("SELECT * FROM budget_limits WHERE id = 1").fetchone()
        hour_start = moment - 3600.0
        usage = conn.execute(
            """
            SELECT
                COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens,
                COALESCE(SUM(cost_usd), 0) AS cost,
                COALESCE(SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END), 0)
                    AS requests_hour
            FROM spend_ledger
            WHERE day = ?
            """,
            (hour_start, day),
        ).fetchone()
        spent = float(usage["cost"] or 0.0)
        tokens_today = int(usage["tokens"] or 0)
        requests_hour = int(usage["requests_hour"] or 0)
        cap = min(float(limits["daily_cap_usd"]), max_daily_budget_usd())
        if spent + cost > cap + 1e-12:
            raise BudgetCapExceeded("Daily budget cap exceeded")
        token_cap = limits["max_tokens_per_day"]
        projected_tokens = tokens_today + prompt_tokens + completion_tokens
        if token_cap is not None and projected_tokens > int(token_cap):
            raise BudgetCapExceeded("Daily token cap exceeded")
        request_cap = limits["max_requests_per_hour"]
        if request_cap is not None and requests_hour >= int(request_cap):
            raise BudgetCapExceeded("Hourly request cap exceeded", status_code=429)
        conn.execute(
            """
            INSERT INTO spend_ledger (
                day, source, model, prompt_tokens, completion_tokens,
                cost_usd, created_at
            ) VALUES (?, 'chat.completions', ?, ?, ?, ?, ?)
            """,
            (day, model or "", prompt_tokens, completion_tokens, cost, moment),
        )
        conn.commit()
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cost_usd": cost,
    }


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def record_session(token: str, *, created_at: float, expires_at: float) -> None:
    digest = token_hash(token)
    with _lock:
        conn = _connect()
        conn.execute(
            """
            INSERT INTO sessions (token_hash, created_at, expires_at, revoked_at)
            VALUES (?, ?, ?, NULL)
            ON CONFLICT(token_hash) DO UPDATE SET
                created_at = excluded.created_at,
                expires_at = excluded.expires_at,
                revoked_at = NULL
            """,
            (digest, created_at, expires_at),
        )
        conn.commit()


def session_is_active(token: str, *, now: float | None = None) -> bool:
    if not token:
        return False
    moment = time.time() if now is None else now
    with _lock:
        conn = _connect()
        row = conn.execute(
            "SELECT expires_at, revoked_at FROM sessions WHERE token_hash = ?",
            (token_hash(token),),
        ).fetchone()
    if row is None:
        return False
    if row["revoked_at"] is not None:
        return False
    return float(row["expires_at"]) >= moment


def revoke_session(token: str, *, now: float | None = None) -> None:
    if not token:
        return
    moment = time.time() if now is None else now
    with _lock:
        conn = _connect()
        conn.execute(
            """
            UPDATE sessions
            SET revoked_at = ?
            WHERE token_hash = ? AND revoked_at IS NULL
            """,
            (moment, token_hash(token)),
        )
        conn.commit()


def login_attempt_limited(
    key: str,
    *,
    now: float | None = None,
    limit: int = 8,
    window: float = 300.0,
) -> bool:
    """Record one login attempt. True when the key is already over the window."""
    moment = time.time() if now is None else now
    cutoff = moment - window
    with _lock:
        conn = _connect()
        conn.execute("DELETE FROM auth_failures WHERE attempted_at < ?", (cutoff,))
        count = conn.execute(
            """
            SELECT COUNT(*) AS n FROM auth_failures
            WHERE client_key = ? AND attempted_at >= ?
            """,
            (key, cutoff),
        ).fetchone()["n"]
        if int(count) >= limit:
            conn.commit()
            return True
        conn.execute(
            "INSERT INTO auth_failures (client_key, attempted_at) VALUES (?, ?)",
            (key, moment),
        )
        conn.commit()
        return False


def clear_auth_failures() -> None:
    with _lock:
        conn = _connect()
        conn.execute("DELETE FROM auth_failures")
        conn.commit()
