"""SQLite store for Stenno meeting intelligence.

The database lives at ``$OPENJARVIS_HOME/stenno.db`` and uses WAL, matching
the Argus and thread stores. On the hosted droplet that home is
``/mnt/openjarvis``, so processed meetings land in the Memory Brain at
``/mnt/openjarvis/brain/meetings/``. Nothing in this module writes company
names, personal mail, credentials, or real meeting notes into the repo.
Optional Supabase sync reads ``STENNO_SUPABASE_URL`` and
``STENNO_SUPABASE_SERVICE_KEY`` only at runtime.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

MEETING_STATUSES = ("upcoming", "live", "completed")
MEETING_SOURCES = ("native", "ics", "supabase_sync")
ACTION_STATUSES = ("open", "done", "dismissed")
ACTION_PRIORITIES = ("P0", "P1", "P2")
_PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2}
_STATUS_ORDER = {"open": 0, "done": 1, "dismissed": 2}

_store_lock = threading.Lock()
_store: StennoStore | None = None
_store_home: Path | None = None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_id() -> str:
    return uuid.uuid4().hex


def _first_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _load_json(value: Any, fallback: Any) -> Any:
    if value is None or value == "":
        return fallback
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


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


def _as_int(value: Any, default: int) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clean_status(value: Any, *, allowed: tuple[str, ...], default: str) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text not in allowed:
        raise ValueError(f"unsupported status: {value}")
    return text


def _clean_priority(value: Any, default: str = "P2") -> str:
    text = str(value or "").strip().upper()
    if not text:
        return default
    if text not in ACTION_PRIORITIES:
        raise ValueError("priority must be P0, P1, or P2")
    return text


def _clean_source(value: Any, default: str = "native") -> str:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text not in MEETING_SOURCES:
        raise ValueError("unsupported meeting source")
    return text


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_timestamp(value: Any) -> str | None:
    """Accept an ISO date or datetime and store it unchanged."""
    text = _optional_text(value)
    if text is None:
        return None
    probe = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        datetime.fromisoformat(probe)
    except ValueError as exc:
        raise ValueError("invalid timestamp") from exc
    return text


def _people(value: Any) -> list[str]:
    """Normalize attendee values to display names.

    Email addresses are kept when a caller typed one, because this database
    is local runtime state. Dict rows prefer a name field so a sync payload
    does not have to copy a mailbox into the attendee list.
    """
    if value is None:
        return []
    items: list[Any]
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            parsed = _load_json(stripped, None)
            if isinstance(parsed, list):
                items = parsed
            else:
                items = [part.strip() for part in stripped.split(",")]
        else:
            items = [part.strip() for part in stripped.split(",")]
    elif isinstance(value, list):
        items = value
    else:
        return []
    names: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            name = _first_text(
                item.get("name"),
                item.get("full_name"),
                item.get("display_name"),
            )
        else:
            name = str(item).strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(name[:200])
    return names


def _string_items(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            parsed = _load_json(stripped, None)
            if isinstance(parsed, list):
                return _string_items(parsed)
        return [stripped[:500]]
    if isinstance(value, list):
        items: list[str] = []
        for item in value:
            text = str(item).strip()
            if text:
                items.append(text[:500])
        return items
    return []


def apply_vocabulary(text: str, entries: list[dict[str, Any]]) -> str:
    """Replace personal vocabulary terms, longest match first.

    Matching is case-insensitive and does not fire inside a longer word, so
    a term like ``OKR`` does not rewrite ``OKRs``.
    """
    ordered = sorted(
        entries,
        key=lambda item: len(str(item.get("term") or "")),
        reverse=True,
    )
    updated = text
    for entry in ordered:
        term = str(entry.get("term") or "").strip()
        replacement = str(entry.get("replacement") or "")
        if not term:
            continue
        pattern = re.compile(
            rf"(?<!\w){re.escape(term)}(?!\w)",
            re.IGNORECASE,
        )
        updated = pattern.sub(lambda _match, repl=replacement: repl, updated)
    return updated


def _unescape_ics(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _unfold_ics(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for line in normalized.split("\n"):
        if lines and (line.startswith(" ") or line.startswith("\t")):
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def _ics_property(line: str) -> tuple[str, dict[str, str], str]:
    if ":" not in line:
        return "", {}, ""
    left, value = line.split(":", 1)
    parts = left.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            key, raw = part.split("=", 1)
            params[key.strip().upper()] = raw.strip().strip('"')
        elif part.strip():
            params[part.strip().upper()] = ""
    return name, params, _unescape_ics(value).strip()


def _parse_ics_time(value: str) -> str | None:
    raw = value.strip()
    if not raw:
        return None
    zulu = raw.endswith("Z")
    core = raw[:-1] if zulu else raw
    if "T" in core:
        day, clock = core.split("T", 1)
        clock = re.sub(r"[^0-9]", "", clock)[:6]
        if len(day) != 8 or not day.isdigit() or len(clock) < 4:
            return None
        hour, minute = clock[0:2], clock[2:4]
        second = clock[4:6] if len(clock) >= 6 else "00"
        suffix = "Z" if zulu else ""
        return f"{day[0:4]}-{day[4:6]}-{day[6:8]}T{hour}:{minute}:{second}{suffix}"
    if len(core) == 8 and core.isdigit():
        return f"{core[0:4]}-{core[4:6]}-{core[6:8]}"
    return None


def _ics_moment(value: str | None) -> datetime | None:
    if not value:
        return None
    probe = value[:-1] + "+00:00" if value.endswith("Z") else value
    if "T" not in probe:
        probe = probe + "T00:00:00+00:00"
    elif probe[-6] not in "+-" and not probe.endswith("Z"):
        probe = probe + "+00:00"
    try:
        parsed = datetime.fromisoformat(probe)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _event_status(start: str | None, end: str | None, now: datetime) -> str:
    start_at = _ics_moment(start)
    end_at = _ics_moment(end)
    if end_at is not None and end_at <= now:
        return "completed"
    if start_at is not None and start_at <= now and (end_at is None or end_at > now):
        return "live"
    return "upcoming"


def parse_ics_events(text: str, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Parse VEVENT blocks from an iCalendar document.

    Cancelled events are skipped. A missing UID becomes a stable hash of the
    summary and start so importing the same file twice does not duplicate it.
    """
    if "BEGIN:VCALENDAR" not in text.upper() and "BEGIN:VEVENT" not in text.upper():
        raise ValueError("text is not an iCalendar document")
    moment = now or datetime.now(timezone.utc)
    events: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in _unfold_ics(text):
        name, params, value = _ics_property(line)
        if name == "BEGIN" and value.upper() == "VEVENT":
            current = {
                "uid": "",
                "summary": "",
                "start": None,
                "end": None,
                "status": "",
                "attendees": [],
            }
            continue
        if current is None:
            continue
        if name == "END" and value.upper() == "VEVENT":
            built = _event_record(current, moment)
            if built is not None:
                events.append(built)
            current = None
            continue
        if name == "UID":
            current["uid"] = value[:200]
        elif name == "SUMMARY":
            current["summary"] = value[:300]
        elif name == "DTSTART":
            current["start"] = _parse_ics_time(value)
        elif name == "DTEND":
            current["end"] = _parse_ics_time(value)
        elif name == "STATUS":
            current["status"] = value.upper()
        elif name == "ATTENDEE":
            display = params.get("CN", "").strip()
            if display:
                current["attendees"].append(display[:200])
    return events


def _event_record(raw: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    if str(raw.get("status") or "").upper() == "CANCELLED":
        return None
    title = str(raw.get("summary") or "").strip() or "Untitled meeting"
    start = raw.get("start")
    end = raw.get("end")
    status = _event_status(
        start if isinstance(start, str) else None,
        end if isinstance(end, str) else None,
        now,
    )
    uid = str(raw.get("uid") or "").strip()
    if not uid:
        digest = hashlib.sha256(f"{title}|{start or ''}".encode("utf-8")).hexdigest()
        uid = f"ics:{digest[:24]}"
    record: dict[str, Any] = {
        "title": title,
        "scheduled_at": start,
        "status": status,
        "attendees": _people(raw.get("attendees")),
        "source": "ics",
        "external_id": uid,
    }
    if status == "completed" and isinstance(end, str):
        record["ended_at"] = end
    elif status == "live" and isinstance(start, str):
        record["started_at"] = start
    return record


class StennoStore:
    """Meetings, ranked actions, vocabulary, and calendar feeds."""

    def __init__(self, home: Path | None = None) -> None:
        self.home = Path(home) if home is not None else get_config_dir()
        self.home.mkdir(parents=True, exist_ok=True)
        self.db_path = self.home / "stenno.db"
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0]).lower() if row else ""

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS stenno_meetings (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                project_id TEXT,
                scheduled_at TEXT,
                started_at TEXT,
                ended_at TEXT,
                status TEXT NOT NULL,
                attendees_json TEXT NOT NULL,
                prep_brief TEXT NOT NULL,
                transcript TEXT NOT NULL,
                summary TEXT NOT NULL,
                decisions_json TEXT NOT NULL,
                followup_subject TEXT NOT NULL,
                followup_body TEXT NOT NULL,
                brain_note_path TEXT NOT NULL,
                source TEXT NOT NULL,
                external_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_stenno_meetings_external
                ON stenno_meetings(external_id)
                WHERE external_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_stenno_meetings_status
                ON stenno_meetings(status, scheduled_at);
            CREATE TABLE IF NOT EXISTS stenno_action_items (
                id TEXT PRIMARY KEY,
                meeting_id TEXT,
                project_id TEXT,
                title TEXT NOT NULL,
                owner TEXT NOT NULL,
                priority TEXT NOT NULL,
                rank INTEGER NOT NULL,
                due_date TEXT,
                status TEXT NOT NULL,
                source_quote TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_stenno_actions_meeting
                ON stenno_action_items(meeting_id);
            CREATE INDEX IF NOT EXISTS idx_stenno_actions_rank
                ON stenno_action_items(priority, rank);
            CREATE TABLE IF NOT EXISTS stenno_vocabulary (
                id TEXT PRIMARY KEY,
                term TEXT NOT NULL,
                replacement TEXT NOT NULL,
                category TEXT NOT NULL,
                notes TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_stenno_vocabulary_term
                ON stenno_vocabulary(term COLLATE NOCASE);
            CREATE TABLE IF NOT EXISTS stenno_calendar_feeds (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                ics_url TEXT NOT NULL,
                last_synced_at TEXT,
                enabled INTEGER NOT NULL
            );
            """
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Meetings
    # ------------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        """Counts for the Meetings workspace."""
        with self._lock:
            totals = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total_meetings,
                    SUM(CASE WHEN status = 'upcoming' THEN 1 ELSE 0 END) AS upcoming,
                    SUM(CASE WHEN status = 'live' THEN 1 ELSE 0 END) AS live,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                    SUM(
                        CASE WHEN brain_note_path != '' THEN 1 ELSE 0 END
                    ) AS synced_brain_notes
                FROM stenno_meetings
                """
            ).fetchone()
            priorities = self._conn.execute(
                """
                SELECT priority, COUNT(*) AS n
                FROM stenno_action_items
                WHERE status = 'open'
                GROUP BY priority
                """
            ).fetchall()
            vocab = self._conn.execute(
                "SELECT COUNT(*) AS n FROM stenno_vocabulary"
            ).fetchone()
        open_actions = {"P0": 0, "P1": 0, "P2": 0}
        for row in priorities:
            if row["priority"] in open_actions:
                open_actions[row["priority"]] = int(row["n"])
        return {
            "total_meetings": int(totals["total_meetings"] or 0),
            "upcoming": int(totals["upcoming"] or 0),
            "live": int(totals["live"] or 0),
            "completed": int(totals["completed"] or 0),
            "open_action_items": open_actions,
            "vocabulary_terms": int(vocab["n"] if vocab else 0),
            "synced_brain_notes": int(totals["synced_brain_notes"] or 0),
        }

    def list_meetings(
        self,
        *,
        status: str | None = None,
        project_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = ["1 = 1"]
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(_clean_status(status, allowed=MEETING_STATUSES, default=""))
        if project_id:
            clauses.append("project_id = ?")
            params.append(project_id)
        params.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM stenno_meetings
                WHERE {" AND ".join(clauses)}
                ORDER BY
                    CASE status
                        WHEN 'live' THEN 0
                        WHEN 'upcoming' THEN 1
                        ELSE 2
                    END,
                    COALESCE(scheduled_at, created_at) DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_meeting_from_row(row) for row in rows]

    def get_meeting(self, meeting_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM stenno_meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
        return _meeting_from_row(row) if row else None

    def get_meeting_by_external(self, external_id: str) -> dict[str, Any] | None:
        if not external_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM stenno_meetings WHERE external_id = ?",
                (external_id,),
            ).fetchone()
        return _meeting_from_row(row) if row else None

    def create_meeting(self, data: dict[str, Any]) -> dict[str, Any]:
        title = _first_text(data.get("title"))
        if not title:
            raise ValueError("title is required")
        now = _now()
        meeting_id = _first_text(data.get("id")) or _new_id()
        external_id = _optional_text(data.get("external_id"))
        if external_id and self.get_meeting_by_external(external_id):
            raise ValueError("external_id already exists")
        status = _clean_status(
            data.get("status"),
            allowed=MEETING_STATUSES,
            default="upcoming",
        )
        record = (
            meeting_id,
            title[:300],
            _optional_text(data.get("project_id")),
            _clean_timestamp(data.get("scheduled_at")),
            _clean_timestamp(data.get("started_at")),
            _clean_timestamp(data.get("ended_at")),
            status,
            json.dumps(_people(data.get("attendees"))),
            str(data.get("prep_brief") or ""),
            str(data.get("transcript") or ""),
            str(data.get("summary") or ""),
            json.dumps(_string_items(data.get("decisions"))),
            str(data.get("followup_subject") or "")[:300],
            str(data.get("followup_body") or ""),
            str(data.get("brain_note_path") or ""),
            _clean_source(data.get("source")),
            external_id,
            now,
            now,
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO stenno_meetings (
                    id, title, project_id, scheduled_at, started_at, ended_at,
                    status, attendees_json, prep_brief, transcript, summary,
                    decisions_json, followup_subject, followup_body,
                    brain_note_path, source, external_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                record,
            )
            self._conn.commit()
        created = self.get_meeting(meeting_id)
        if created is None:  # pragma: no cover
            raise RuntimeError("meeting missing after insert")
        return created

    def update_meeting(
        self, meeting_id: str, updates: dict[str, Any]
    ) -> dict[str, Any]:
        current = self.get_meeting(meeting_id)
        if current is None:
            raise KeyError(meeting_id)
        merged = dict(current)
        if "title" in updates:
            title = _first_text(updates.get("title"))
            if not title:
                raise ValueError("title is required")
            merged["title"] = title[:300]
        if "project_id" in updates:
            merged["project_id"] = _optional_text(updates.get("project_id"))
        for key in ("scheduled_at", "started_at", "ended_at"):
            if key in updates:
                merged[key] = _clean_timestamp(updates.get(key))
        if "status" in updates and updates.get("status") is not None:
            merged["status"] = _clean_status(
                updates.get("status"),
                allowed=MEETING_STATUSES,
                default=current["status"],
            )
        if "attendees" in updates:
            merged["attendees"] = _people(updates.get("attendees"))
        for key in (
            "prep_brief",
            "transcript",
            "summary",
            "followup_subject",
            "followup_body",
            "brain_note_path",
        ):
            if key in updates and updates.get(key) is not None:
                merged[key] = str(updates.get(key) or "")
        if "decisions" in updates:
            merged["decisions"] = _string_items(updates.get("decisions"))
        if "source" in updates and updates.get("source") is not None:
            merged["source"] = _clean_source(updates.get("source"), current["source"])
        if "external_id" in updates:
            external_id = _optional_text(updates.get("external_id"))
            other = self.get_meeting_by_external(external_id or "")
            if other and other["id"] != meeting_id:
                raise ValueError("external_id already exists")
            merged["external_id"] = external_id
        if merged["status"] == "live" and not merged.get("started_at"):
            merged["started_at"] = _now()
        if merged["status"] == "completed" and not merged.get("ended_at"):
            merged["ended_at"] = _now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE stenno_meetings SET
                    title = ?, project_id = ?, scheduled_at = ?, started_at = ?,
                    ended_at = ?, status = ?, attendees_json = ?, prep_brief = ?,
                    transcript = ?, summary = ?, decisions_json = ?,
                    followup_subject = ?, followup_body = ?, brain_note_path = ?,
                    source = ?, external_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    merged["title"],
                    merged.get("project_id"),
                    merged.get("scheduled_at"),
                    merged.get("started_at"),
                    merged.get("ended_at"),
                    merged["status"],
                    json.dumps(merged.get("attendees") or []),
                    merged.get("prep_brief") or "",
                    merged.get("transcript") or "",
                    merged.get("summary") or "",
                    json.dumps(merged.get("decisions") or []),
                    merged.get("followup_subject") or "",
                    merged.get("followup_body") or "",
                    merged.get("brain_note_path") or "",
                    merged.get("source") or "native",
                    merged.get("external_id"),
                    _now(),
                    meeting_id,
                ),
            )
            self._conn.commit()
        updated = self.get_meeting(meeting_id)
        if updated is None:  # pragma: no cover
            raise KeyError(meeting_id)
        return updated

    def delete_meeting(self, meeting_id: str) -> bool:
        with self._lock:
            self._conn.execute(
                "DELETE FROM stenno_action_items WHERE meeting_id = ?",
                (meeting_id,),
            )
            cursor = self._conn.execute(
                "DELETE FROM stenno_meetings WHERE id = ?",
                (meeting_id,),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    def append_transcript(self, meeting_id: str, chunk: str) -> dict[str, Any]:
        """Append one capture chunk after vocabulary replacement."""
        text = chunk.strip()
        if not text:
            raise ValueError("transcript chunk is required")
        current = self.get_meeting(meeting_id)
        if current is None:
            raise KeyError(meeting_id)
        cleaned = apply_vocabulary(text, self.list_vocabulary())
        existing = current.get("transcript") or ""
        joiner = ""
        if existing and not existing.endswith("\n"):
            joiner = "\n"
        updates: dict[str, Any] = {"transcript": existing + joiner + cleaned}
        if current["status"] == "upcoming":
            updates["status"] = "live"
        return self.update_meeting(meeting_id, updates)

    def import_ics_document(self, text: str) -> dict[str, int]:
        """Idempotently upsert VEVENT rows. Existing notes are left intact."""
        events = parse_ics_events(text)
        created = 0
        updated = 0
        for event in events:
            external_id = str(event.get("external_id") or "")
            existing = self.get_meeting_by_external(external_id)
            if existing is None:
                self.create_meeting(event)
                created += 1
                continue
            patch: dict[str, Any] = {
                "title": event["title"],
                "scheduled_at": event.get("scheduled_at"),
                "attendees": event.get("attendees") or existing["attendees"],
            }
            if existing["status"] != "completed":
                patch["status"] = event["status"]
                if event.get("started_at"):
                    patch["started_at"] = event["started_at"]
                if event.get("ended_at"):
                    patch["ended_at"] = event["ended_at"]
            self.update_meeting(existing["id"], patch)
            updated += 1
        return {"created": created, "updated": updated, "events": created + updated}

    def search_meetings(self, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
        """Rank meetings by how often the question's words appear."""
        tokens = re.findall(r"[A-Za-z0-9]{3,}", query.lower())
        scored: list[tuple[int, dict[str, Any]]] = []
        for meeting in self.list_meetings(limit=300):
            haystack = " ".join(
                [
                    meeting["title"],
                    " ".join(meeting["attendees"]),
                    meeting.get("summary") or "",
                    (meeting.get("transcript") or "")[:4000],
                    " ".join(meeting.get("decisions") or []),
                    meeting.get("prep_brief") or "",
                ]
            ).lower()
            score = sum(haystack.count(token) for token in tokens) if tokens else 0
            if score:
                scored.append((score, meeting))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [meeting for _score, meeting in scored[: max(1, min(limit, 20))]]

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def list_actions(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        project_id: str | None = None,
        meeting_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = ["1 = 1"]
        params: list[Any] = []
        if status:
            clauses.append("a.status = ?")
            params.append(_clean_status(status, allowed=ACTION_STATUSES, default=""))
        if priority:
            clauses.append("a.priority = ?")
            params.append(_clean_priority(priority))
        if project_id:
            clauses.append("a.project_id = ?")
            params.append(project_id)
        if meeting_id:
            clauses.append("a.meeting_id = ?")
            params.append(meeting_id)
        params.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT a.*, m.title AS meeting_title
                FROM stenno_action_items a
                LEFT JOIN stenno_meetings m ON m.id = a.meeting_id
                WHERE {" AND ".join(clauses)}
                ORDER BY
                    CASE a.status
                        WHEN 'open' THEN 0
                        WHEN 'done' THEN 1
                        ELSE 2
                    END,
                    CASE a.priority
                        WHEN 'P0' THEN 0
                        WHEN 'P1' THEN 1
                        ELSE 2
                    END,
                    a.rank ASC,
                    a.created_at ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_action_from_row(row) for row in rows]

    def get_action(self, action_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT a.*, m.title AS meeting_title
                FROM stenno_action_items a
                LEFT JOIN stenno_meetings m ON m.id = a.meeting_id
                WHERE a.id = ?
                """,
                (action_id,),
            ).fetchone()
        return _action_from_row(row) if row else None

    def create_action(self, data: dict[str, Any]) -> dict[str, Any]:
        title = _first_text(data.get("title"))
        if not title:
            raise ValueError("title is required")
        meeting_id = _optional_text(data.get("meeting_id"))
        if meeting_id and self.get_meeting(meeting_id) is None:
            raise KeyError(meeting_id)
        action_id = _first_text(data.get("id")) or _new_id()
        now = _now()
        rank = _as_int(data.get("rank"), self._next_rank())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO stenno_action_items (
                    id, meeting_id, project_id, title, owner, priority, rank,
                    due_date, status, source_quote, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    meeting_id,
                    _optional_text(data.get("project_id")),
                    title[:300],
                    _first_text(data.get("owner"))[:120],
                    _clean_priority(data.get("priority")),
                    rank,
                    _clean_timestamp(data.get("due_date"))
                    if data.get("due_date")
                    else None,
                    _clean_status(
                        data.get("status"),
                        allowed=ACTION_STATUSES,
                        default="open",
                    ),
                    str(data.get("source_quote") or "")[:1000],
                    now,
                    now,
                ),
            )
            self._conn.commit()
        created = self.get_action(action_id)
        if created is None:  # pragma: no cover
            raise RuntimeError("action missing after insert")
        return created

    def update_action(self, action_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        current = self.get_action(action_id)
        if current is None:
            raise KeyError(action_id)
        merged = dict(current)
        if "title" in updates:
            title = _first_text(updates.get("title"))
            if not title:
                raise ValueError("title is required")
            merged["title"] = title[:300]
        if "meeting_id" in updates:
            meeting_id = _optional_text(updates.get("meeting_id"))
            if meeting_id and self.get_meeting(meeting_id) is None:
                raise KeyError(meeting_id)
            merged["meeting_id"] = meeting_id
        if "project_id" in updates:
            merged["project_id"] = _optional_text(updates.get("project_id"))
        if "owner" in updates:
            merged["owner"] = _first_text(updates.get("owner"))[:120]
        if "priority" in updates and updates.get("priority") is not None:
            merged["priority"] = _clean_priority(updates.get("priority"))
        if "rank" in updates and updates.get("rank") is not None:
            merged["rank"] = _as_int(updates.get("rank"), current["rank"])
        if "due_date" in updates:
            merged["due_date"] = (
                _clean_timestamp(updates.get("due_date"))
                if updates.get("due_date")
                else None
            )
        if "status" in updates and updates.get("status") is not None:
            merged["status"] = _clean_status(
                updates.get("status"),
                allowed=ACTION_STATUSES,
                default=current["status"],
            )
        if "source_quote" in updates and updates.get("source_quote") is not None:
            merged["source_quote"] = str(updates.get("source_quote") or "")[:1000]
        with self._lock:
            self._conn.execute(
                """
                UPDATE stenno_action_items SET
                    meeting_id = ?, project_id = ?, title = ?, owner = ?,
                    priority = ?, rank = ?, due_date = ?, status = ?,
                    source_quote = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    merged.get("meeting_id"),
                    merged.get("project_id"),
                    merged["title"],
                    merged.get("owner") or "",
                    merged["priority"],
                    int(merged["rank"]),
                    merged.get("due_date"),
                    merged["status"],
                    merged.get("source_quote") or "",
                    _now(),
                    action_id,
                ),
            )
            self._conn.commit()
        updated = self.get_action(action_id)
        if updated is None:  # pragma: no cover
            raise KeyError(action_id)
        return updated

    def delete_action(self, action_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM stenno_action_items WHERE id = ?",
                (action_id,),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    def replace_meeting_actions(
        self,
        meeting_id: str,
        actions: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Replace a meeting's actions with one priority-ordered ranking."""
        if self.get_meeting(meeting_id) is None:
            raise KeyError(meeting_id)
        ordered = sorted(
            actions,
            key=lambda item: (
                _PRIORITY_ORDER.get(str(item.get("priority") or "P2").upper(), 2),
                str(item.get("title") or ""),
            ),
        )
        next_rank = self._next_rank()
        with self._lock:
            self._conn.execute(
                "DELETE FROM stenno_action_items WHERE meeting_id = ?",
                (meeting_id,),
            )
            self._conn.commit()
        created: list[dict[str, Any]] = []
        for offset, item in enumerate(ordered):
            payload = dict(item)
            payload["meeting_id"] = meeting_id
            payload["rank"] = next_rank + offset
            payload.pop("id", None)
            created.append(self.create_action(payload))
        return self.list_actions(meeting_id=meeting_id)

    def _next_rank(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(rank), 0) AS n FROM stenno_action_items"
            ).fetchone()
        return int(row["n"] if row else 0) + 1

    # ------------------------------------------------------------------
    # Vocabulary
    # ------------------------------------------------------------------

    def list_vocabulary(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM stenno_vocabulary ORDER BY term COLLATE NOCASE"
            ).fetchall()
        return [_vocab_from_row(row) for row in rows]

    def add_vocabulary(self, data: dict[str, Any]) -> dict[str, Any]:
        term = _first_text(data.get("term"))
        if not term:
            raise ValueError("term is required")
        replacement = str(data.get("replacement") or "")
        now = _now()
        with self._lock:
            existing = self._conn.execute(
                """
                SELECT * FROM stenno_vocabulary
                WHERE term = ? COLLATE NOCASE
                """,
                (term,),
            ).fetchone()
            if existing is not None:
                self._conn.execute(
                    """
                    UPDATE stenno_vocabulary
                    SET replacement = ?, category = ?, notes = ?
                    WHERE id = ?
                    """,
                    (
                        replacement[:300],
                        _first_text(data.get("category"))[:80],
                        str(data.get("notes") or "")[:500],
                        existing["id"],
                    ),
                )
                self._conn.commit()
                vocab_id = existing["id"]
            else:
                vocab_id = _new_id()
                self._conn.execute(
                    """
                    INSERT INTO stenno_vocabulary (
                        id, term, replacement, category, notes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        vocab_id,
                        term[:120],
                        replacement[:300],
                        _first_text(data.get("category"))[:80],
                        str(data.get("notes") or "")[:500],
                        now,
                    ),
                )
                self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM stenno_vocabulary WHERE id = ?",
                (vocab_id,),
            ).fetchone()
        if row is None:  # pragma: no cover
            raise RuntimeError("vocabulary missing after write")
        return _vocab_from_row(row)

    def delete_vocabulary(self, vocab_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM stenno_vocabulary WHERE id = ?",
                (vocab_id,),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Calendars
    # ------------------------------------------------------------------

    def list_calendars(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM stenno_calendar_feeds ORDER BY name COLLATE NOCASE"
            ).fetchall()
        return [_calendar_from_row(row) for row in rows]

    def get_calendar(self, calendar_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM stenno_calendar_feeds WHERE id = ?",
                (calendar_id,),
            ).fetchone()
        return _calendar_from_row(row) if row else None

    def create_calendar(self, data: dict[str, Any]) -> dict[str, Any]:
        name = _first_text(data.get("name"))
        url = _first_text(data.get("ics_url"))
        if not name:
            raise ValueError("name is required")
        if not url:
            raise ValueError("ics_url is required")
        calendar_id = _new_id()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO stenno_calendar_feeds (
                    id, name, ics_url, last_synced_at, enabled
                ) VALUES (?, ?, ?, NULL, ?)
                """,
                (
                    calendar_id,
                    name[:120],
                    url[:2000],
                    int(_as_bool(data.get("enabled"), True)),
                ),
            )
            self._conn.commit()
        created = self.get_calendar(calendar_id)
        if created is None:  # pragma: no cover
            raise RuntimeError("calendar missing after insert")
        return created

    def delete_calendar(self, calendar_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM stenno_calendar_feeds WHERE id = ?",
                (calendar_id,),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    def mark_calendar_synced(self, calendar_id: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE stenno_calendar_feeds
                SET last_synced_at = ?
                WHERE id = ?
                """,
                (_now(), calendar_id),
            )
            self._conn.commit()


def get_stenno_store() -> StennoStore:
    """Return the store for the current ``OPENJARVIS_HOME``."""
    global _store, _store_home
    home = get_config_dir()
    with _store_lock:
        if _store is None or _store_home != home:
            if _store is not None:
                _store.close()
            _store = StennoStore(home)
            _store_home = home
        return _store


def reset_stenno_store() -> None:
    """Drop the cached store. Tests call this between temporary homes."""
    global _store, _store_home
    with _store_lock:
        if _store is not None:
            _store.close()
        _store = None
        _store_home = None


def _meeting_from_row(row: sqlite3.Row) -> dict[str, Any]:
    path = row["brain_note_path"] or ""
    return {
        "id": row["id"],
        "title": row["title"],
        "project_id": row["project_id"],
        "scheduled_at": row["scheduled_at"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "status": row["status"],
        "attendees": _load_json(row["attendees_json"], []),
        "prep_brief": row["prep_brief"] or "",
        "transcript": row["transcript"] or "",
        "summary": row["summary"] or "",
        "decisions": _load_json(row["decisions_json"], []),
        "followup_subject": row["followup_subject"] or "",
        "followup_body": row["followup_body"] or "",
        "brain_note_path": path,
        "brain_note_slug": _slug_from_brain_path(path),
        "source": row["source"],
        "external_id": row["external_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _slug_from_brain_path(path: str) -> str:
    marker = "/brain/"
    if marker not in path or not path.endswith(".md"):
        return ""
    return path.split(marker, 1)[1][: -len(".md")]


def _action_from_row(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "meeting_id": row["meeting_id"],
        "meeting_title": row["meeting_title"] if "meeting_title" in keys else "",
        "project_id": row["project_id"],
        "title": row["title"],
        "owner": row["owner"] or "",
        "priority": row["priority"],
        "rank": int(row["rank"] or 0),
        "due_date": row["due_date"],
        "status": row["status"],
        "source_quote": row["source_quote"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _vocab_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "term": row["term"],
        "replacement": row["replacement"] or "",
        "category": row["category"] or "",
        "notes": row["notes"] or "",
        "created_at": row["created_at"],
    }


def _calendar_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "ics_url": row["ics_url"],
        "last_synced_at": row["last_synced_at"],
        "enabled": bool(row["enabled"]),
    }
