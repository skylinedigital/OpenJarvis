"""SQLite conversation store shared by desktop and mobile browsers.

The database lives under ``OPENJARVIS_HOME`` (the droplet volume mounted at
``/mnt/openjarvis``) and uses WAL so a reader does not block a writer.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from openjarvis.core.paths import get_config_dir

_store_lock = threading.Lock()
_store: ThreadStore | None = None


def _new_id() -> str:
    return uuid.uuid4().hex


class ThreadStore:
    """One WAL database of threads and their messages."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS threads (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                parent_id TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_thread
            ON messages(thread_id, created_at)
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0]) if row else ""

    def list_threads(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT t.id, t.title, t.model, t.parent_id, t.created_at,
                       t.updated_at, COUNT(m.id) AS message_count
                FROM threads t
                LEFT JOIN messages m ON m.thread_id = t.id
                GROUP BY t.id
                ORDER BY t.updated_at DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get_thread(self, thread_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
            if row is None:
                return None
            messages = self._conn.execute(
                """
                SELECT id, role, content, model, created_at
                FROM messages WHERE thread_id = ? ORDER BY created_at, rowid
                """,
                (thread_id,),
            ).fetchall()
        payload = dict(row)
        payload["messages"] = [dict(message) for message in messages]
        return payload

    def create_thread(
        self,
        *,
        thread_id: str | None = None,
        title: str = "",
        model: str = "",
        parent_id: str | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        chosen = thread_id or _new_id()
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM threads WHERE id = ?",
                (chosen,),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO threads
                        (id, title, model, parent_id, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (chosen, title, model, parent_id, now, now),
                )
                self._conn.commit()
        created = self.get_thread(chosen)
        if created is None:  # pragma: no cover - row was just inserted
            raise RuntimeError(f"thread {chosen} missing after insert")
        return created

    def append_message(
        self,
        thread_id: str,
        *,
        message_id: str | None = None,
        role: str,
        content: str,
        model: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        chosen = message_id or _new_id()
        with self._lock:
            parent = self._conn.execute(
                "SELECT id FROM threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
            if parent is None:
                raise KeyError(thread_id)
            existing = self._conn.execute(
                "SELECT id FROM messages WHERE id = ?",
                (chosen,),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO messages
                        (id, thread_id, role, content, model, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (chosen, thread_id, role, content, model, now),
                )
            if role == "user":
                thread = self._conn.execute(
                    "SELECT title FROM threads WHERE id = ?",
                    (thread_id,),
                ).fetchone()
                if thread is not None and not (thread["title"] or "").strip():
                    title = content.strip().replace("\n", " ")
                    if len(title) > 80:
                        title = title[:77] + "..."
                    self._conn.execute(
                        "UPDATE threads SET title = ? WHERE id = ?",
                        (title, thread_id),
                    )
            self._conn.execute(
                "UPDATE threads SET updated_at = ? WHERE id = ?",
                (now, thread_id),
            )
            self._conn.commit()
        thread = self.get_thread(thread_id)
        if thread is None:  # pragma: no cover
            raise RuntimeError(f"thread {thread_id} missing after append")
        return thread

    def branch_thread(
        self,
        thread_id: str,
        *,
        message_id: str | None,
        role: str,
        content: str,
        model: str = "",
    ) -> dict[str, Any]:
        """Copy the thread through *message_id* and append the chosen reply."""
        parent = self.get_thread(thread_id)
        if parent is None:
            raise KeyError(thread_id)
        source = list(parent["messages"])
        if message_id:
            index = next(
                (i for i, message in enumerate(source) if message["id"] == message_id),
                None,
            )
            if index is None:
                raise KeyError(message_id)
            source = source[: index + 1]
        title = parent.get("title") or "Chat"
        label = model or parent.get("model") or "answer"
        child = self.create_thread(
            title=f"{title} · {label}",
            model=model or parent.get("model") or "",
            parent_id=thread_id,
        )
        for message in source:
            self.append_message(
                child["id"],
                role=message["role"],
                content=message["content"],
                model=message.get("model") or "",
            )
        return self.append_message(
            child["id"],
            role=role,
            content=content,
            model=model,
        )

    def delete_thread(self, thread_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM threads WHERE id = ?",
                (thread_id,),
            )
            self._conn.commit()
            return cursor.rowcount > 0


def reset_thread_store() -> None:
    """Drop the cached connection so tests can point at a new home."""
    global _store
    with _store_lock:
        if _store is not None:
            _store.close()
        _store = None


def get_thread_store() -> ThreadStore:
    global _store
    path = get_config_dir() / "threads.db"
    with _store_lock:
        if _store is None or _store.path != path:
            if _store is not None:
                _store.close()
            _store = ThreadStore(path)
        return _store
