"""Obsidian-compatible markdown vault with a SQLite FTS5 recall index.

Notes live as ``.md`` files under ``$OPENJARVIS_HOME/brain/``. The index at
``$OPENJARVIS_HOME/brain.db`` is derived data: startup re-reads the vault,
and every create, update, and delete refreshes the affected rows. Nothing
in this module writes company data into the repository.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

NOTE_TYPES = (
    "note",
    "venture",
    "agent",
    "decision",
    "person",
    "memory",
    "finding",
)
NOTE_SOURCES = ("manual", "chat", "argus", "import")
DEFAULT_SETTINGS = {
    "auto_recall_chat": True,
    "auto_recall_argus": True,
    "auto_store_argus": True,
}
_TYPE_FOLDER = {
    "note": "notes",
    "venture": "ventures",
    "agent": "agents",
    "decision": "decisions",
    "person": "people",
    "memory": "notes",
    "finding": "argus",
}
_FRONTMATTER_KEYS = (
    "id",
    "slug",
    "title",
    "type",
    "folder",
    "tags",
    "aliases",
    "source",
    "pinned",
    "created_at",
    "updated_at",
)
_MANAGED_START = "<!-- argus:start -->"
_MANAGED_END = "<!-- argus:end -->"
_WIKILINK_RE = re.compile(r"\[\[([^\[\]|#]+?)(?:#[^\[\]|]*)?(?:\|([^\[\]]+))?\]\]")
_TAG_RE = re.compile(r"(?:^|(?<=\s))#([A-Za-z][A-Za-z0-9_-]*)")
_SLUG_UNSAFE = re.compile(r"[\x00-\x1f\\:*?\"<>|]")
_FTS_TOKEN_RE = re.compile(r"[\w]{2,}", re.UNICODE)

_lock_guard = threading.Lock()
_brain: BrainStore | None = None
_brain_home: Path | None = None


class BrainPathError(ValueError):
    """Raised when a slug would escape the vault."""


class BrainStore:
    """Markdown vault plus the FTS5 index used for recall and the graph."""

    def __init__(self, home: Path | None = None) -> None:
        self.home = Path(home) if home is not None else get_config_dir()
        self.home.mkdir(parents=True, exist_ok=True)
        self.vault = self.home / "brain"
        self.vault.mkdir(parents=True, exist_ok=True)
        self.db_path = self.home / "brain.db"
        self.settings_path = self.home / "brain_settings.json"
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()
        self._seed_if_empty()
        self.reindex()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Schema and startup
    # ------------------------------------------------------------------

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS brain_notes (
                id TEXT PRIMARY KEY,
                slug TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                type TEXT NOT NULL,
                folder TEXT NOT NULL,
                tags TEXT NOT NULL,
                aliases TEXT NOT NULL,
                source TEXT NOT NULL,
                pinned INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                body TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS brain_links (
                source_slug TEXT NOT NULL,
                target_slug TEXT NOT NULL,
                link_text TEXT NOT NULL,
                context_snippet TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_brain_links_source
                ON brain_links(source_slug);
            CREATE INDEX IF NOT EXISTS idx_brain_links_target
                ON brain_links(target_slug);
            CREATE TABLE IF NOT EXISTS brain_tags (
                slug TEXT NOT NULL,
                tag TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_brain_tags_tag
                ON brain_tags(tag);
            CREATE INDEX IF NOT EXISTS idx_brain_tags_slug
                ON brain_tags(slug);
            """
        )
        existing = self._conn.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'brain_notes_fts'
            """
        ).fetchone()
        if existing is None:
            tokenize = "porter unicode61"
            try:
                self._conn.execute(
                    f"""
                    CREATE VIRTUAL TABLE brain_notes_fts USING fts5(
                        title, body, tags, aliases, slug UNINDEXED,
                        tokenize='{tokenize}'
                    )
                    """
                )
            except sqlite3.OperationalError:
                self._conn.execute(
                    """
                    CREATE VIRTUAL TABLE brain_notes_fts USING fts5(
                        title, body, tags, aliases, slug UNINDEXED,
                        tokenize='unicode61'
                    )
                    """
                )
        self._conn.commit()

    def _seed_if_empty(self) -> None:
        """Import ``brain_seed.json`` only when the vault has no notes."""
        if any(self.vault.rglob("*.md")):
            return
        seed_path = self.home / "brain_seed.json"
        if not seed_path.is_file():
            return
        try:
            payload = json.loads(seed_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Brain seed file could not be read: %s", exc)
            return
        notes = payload.get("notes") if isinstance(payload, dict) else payload
        if not isinstance(notes, list):
            return
        for spec in notes:
            if isinstance(spec, dict):
                self._write_imported(spec)

    def reindex(self) -> int:
        """Rebuild the index from every markdown file inside the vault."""
        records: list[dict[str, Any]] = []
        for slug, path in self._iter_note_files():
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            meta, body = split_frontmatter(text)
            records.append(self._record_from_file(slug, path, meta, body))
        with self._lock:
            self._conn.execute("DELETE FROM brain_notes")
            self._conn.execute("DELETE FROM brain_tags")
            self._conn.execute("DELETE FROM brain_links")
            self._conn.execute("DELETE FROM brain_notes_fts")
            for record in records:
                self._insert_record_locked(record)
            self._rebuild_links_locked()
            self._conn.commit()
        return len(records)

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    def get_settings(self) -> dict[str, bool]:
        settings = dict(DEFAULT_SETTINGS)
        if not self.settings_path.is_file():
            return settings
        try:
            raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return settings
        if isinstance(raw, dict):
            for key in DEFAULT_SETTINGS:
                if key in raw:
                    settings[key] = bool(raw[key])
        return settings

    def update_settings(self, patch: dict[str, Any]) -> dict[str, bool]:
        settings = self.get_settings()
        for key in DEFAULT_SETTINGS:
            if key in patch:
                settings[key] = bool(patch[key])
        self.settings_path.write_text(
            json.dumps(settings, indent=2) + "\n",
            encoding="utf-8",
        )
        return settings

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def create_note(
        self,
        *,
        title: str,
        body: str = "",
        type: str = "note",
        folder: str | None = None,
        tags: list[str] | None = None,
        aliases: list[str] | None = None,
        source: str = "manual",
        pinned: bool = False,
        slug: str | None = None,
        note_id: str | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        clean_type = _clean_type(type)
        clean_source = _clean_source(source)
        folder_name = _clean_folder(folder or _TYPE_FOLDER[clean_type])
        chosen = _validate_slug(slug or f"{folder_name}/{_slugify(title) or 'note'}")
        if "/" in chosen:
            folder_name = chosen.rsplit("/", 1)[0]
        path = self._note_path(chosen)
        if path.exists():
            raise FileExistsError(chosen)
        now = _now()
        record = _normalize_record(
            {
                "id": note_id or uuid.uuid4().hex,
                "slug": chosen,
                "title": title.strip() or "Untitled",
                "type": clean_type,
                "folder": folder_name,
                "tags": _string_list(tags),
                "aliases": _string_list(aliases),
                "source": clean_source,
                "pinned": bool(pinned),
                "created_at": created_at or now,
                "updated_at": now,
                "body": body or "",
            }
        )
        self._write_record(path, record)
        self._upsert_index(record)
        stored = self.get_note(chosen)
        if stored is None:  # pragma: no cover
            raise RuntimeError("note missing after create")
        return stored

    def update_note(self, slug: str, updates: dict[str, Any]) -> dict[str, Any]:
        current = self.get_note(slug)
        if current is None:
            raise FileNotFoundError(slug)
        merged = dict(current)
        if "title" in updates and updates["title"] is not None:
            merged["title"] = str(updates["title"]).strip() or current["title"]
        if "body" in updates and updates["body"] is not None:
            merged["body"] = str(updates["body"])
        if "content" in updates and updates["content"] is not None:
            merged["body"] = str(updates["content"])
        if "type" in updates and updates["type"] is not None:
            merged["type"] = _clean_type(str(updates["type"]))
        if "tags" in updates and updates["tags"] is not None:
            merged["tags"] = _string_list(updates["tags"])
        if "aliases" in updates and updates["aliases"] is not None:
            merged["aliases"] = _string_list(updates["aliases"])
        if "source" in updates and updates["source"] is not None:
            merged["source"] = _clean_source(str(updates["source"]))
        if "pinned" in updates and updates["pinned"] is not None:
            merged["pinned"] = bool(updates["pinned"])
        new_folder = merged["folder"]
        if "folder" in updates and updates["folder"] is not None:
            new_folder = _clean_folder(str(updates["folder"]))
        leaf = merged["slug"].rsplit("/", 1)[-1]
        new_slug = merged["slug"]
        if new_folder != merged["folder"]:
            new_slug = _validate_slug(f"{new_folder}/{leaf}")
        if "slug" in updates and updates["slug"]:
            new_slug = _validate_slug(str(updates["slug"]))
            new_folder = new_slug.rsplit("/", 1)[0] if "/" in new_slug else new_folder
        merged["folder"] = new_folder
        merged["slug"] = new_slug
        merged["updated_at"] = _now()
        record = _normalize_record(merged)
        new_path = self._note_path(new_slug)
        old_path = self._note_path(current["slug"])
        if new_slug != current["slug"] and new_path.exists():
            raise FileExistsError(new_slug)
        self._write_record(new_path, record)
        if new_slug != current["slug"] and old_path != new_path and old_path.exists():
            old_path.unlink()
        if new_slug != current["slug"]:
            self._delete_index(current["slug"])
        self._upsert_index(record)
        stored = self.get_note(new_slug)
        if stored is None:  # pragma: no cover
            raise RuntimeError("note missing after update")
        return stored

    def delete_note(self, slug: str) -> None:
        current = self.get_note(slug)
        if current is None:
            raise FileNotFoundError(slug)
        path = self._note_path(current["slug"])
        if path.is_symlink():
            raise BrainPathError("refusing to delete a symlink")
        if path.exists():
            path.unlink()
        self._delete_index(current["slug"])
        with self._lock:
            self._rebuild_links_locked()
            self._conn.commit()

    def get_note(self, slug: str) -> dict[str, Any] | None:
        safe = _validate_slug(slug)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM brain_notes WHERE slug = ?",
                (safe,),
            ).fetchone()
        return _note_from_row(row) if row else None

    def get_note_detail(self, slug: str) -> dict[str, Any]:
        note = self.get_note(slug)
        if note is None:
            raise FileNotFoundError(slug)
        backlinks = self._links_touching(note["slug"], incoming=True)
        outlinks = self._links_touching(note["slug"], incoming=False)
        related_query = f"{note['title']} {note['body'][:400]}"
        related = [
            hit
            for hit in self.recall(
                related_query,
                limit=5,
                include_neighbors=False,
            )
            if hit["slug"] != note["slug"] and not hit.get("neighbor")
        ][:5]
        return {
            "note": {**note, "content": render_markdown(note)},
            "backlinks": backlinks,
            "outlinks": outlinks,
            "related": related,
        }

    def list_notes(
        self,
        *,
        query: str = "",
        folder: str = "",
        tag: str = "",
        type: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        if query.strip():
            hits = self.recall(
                query,
                limit=limit,
                types=[type] if type else None,
                include_neighbors=False,
            )
            notes = []
            for hit in hits:
                note = self.get_note(hit["slug"])
                if note is None:
                    continue
                if folder and note["folder"] != folder:
                    continue
                if tag and tag not in note["tags"]:
                    continue
                notes.append({**note, "snippet": hit["snippet"], "score": hit["score"]})
            return notes
        clauses = ["1 = 1"]
        params: list[Any] = []
        if folder:
            clauses.append("n.folder = ?")
            params.append(folder)
        if type:
            clauses.append("n.type = ?")
            params.append(_clean_type(type))
        join = ""
        if tag:
            join = "JOIN brain_tags t ON t.slug = n.slug"
            clauses.append("t.tag = ?")
            params.append(tag.lstrip("#").strip().lower())
        sql = f"""
            SELECT n.* FROM brain_notes n
            {join}
            WHERE {" AND ".join(clauses)}
            ORDER BY n.pinned DESC, n.updated_at DESC
            LIMIT ?
        """
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [_note_from_row(row) for row in rows]

    def count_notes(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM brain_notes").fetchone()
        return int(row["n"]) if row else 0

    def storage_health(self) -> dict[str, Any]:
        """Row counts for SQLite notes, the FTS5 index, and vault files."""
        fts_rows = 0
        fts_ok = False
        with self._lock:
            note_rows = int(
                self._conn.execute("SELECT COUNT(*) AS n FROM brain_notes").fetchone()[
                    "n"
                ]
            )
            recent = [
                {
                    "slug": str(row["slug"]),
                    "title": str(row["title"]),
                    "updated_at": str(row["updated_at"]),
                }
                for row in self._conn.execute(
                    """
                    SELECT slug, title, updated_at FROM brain_notes
                    ORDER BY updated_at DESC LIMIT 8
                    """
                )
            ]
            try:
                fts_rows = int(
                    self._conn.execute(
                        "SELECT COUNT(*) AS n FROM brain_notes_fts"
                    ).fetchone()["n"]
                )
                fts_ok = True
            except sqlite3.Error:
                fts_ok = False
        vault_files = len(self._iter_note_files())
        return {
            "note_rows": note_rows,
            "fts_rows": fts_rows,
            "vault_files": vault_files,
            "fts_healthy": fts_ok and fts_rows == note_rows,
            "vault_healthy": vault_files == note_rows,
            "recent": recent,
        }

    # ------------------------------------------------------------------
    # Recall and graph
    # ------------------------------------------------------------------

    def recall(
        self,
        query: str,
        limit: int = 8,
        types: list[str] | None = None,
        include_neighbors: bool = True,
    ) -> list[dict[str, Any]]:
        """BM25 search with pinned and recency weight, plus one-hop links.

        ``limit`` bounds the primary hits. Linked neighbors are appended so
        a venture is recalled with the decisions, agents, and findings that
        point at it.
        """
        limit = max(1, min(int(limit), 50))
        allowed = {_clean_type(item) for item in types} if types else None
        ranked = self._ranked_hits(query, pool=max(limit * 6, 48))
        primary: list[dict[str, Any]] = []
        for hit in ranked:
            if allowed is not None and hit["type"] not in allowed:
                continue
            hit["neighbor"] = False
            hit["via"] = None
            primary.append(hit)
            if len(primary) >= limit:
                break
        if not include_neighbors:
            return primary
        seen = {hit["slug"] for hit in primary}
        neighbors: list[dict[str, Any]] = []
        for hit in primary:
            for slug in self._neighbor_slugs(hit["slug"]):
                if slug in seen:
                    continue
                note = self.get_note(slug)
                if note is None:
                    continue
                seen.add(slug)
                neighbors.append(
                    {
                        **_summary(note),
                        "snippet": _snippet(note["body"], query),
                        "score": hit["score"] * 0.35,
                        "neighbor": True,
                        "via": hit["slug"],
                    }
                )
                if len(neighbors) >= 24:
                    break
            if len(neighbors) >= 24:
                break
        return primary + neighbors

    def get_graph(self) -> dict[str, Any]:
        """Nodes, wikilink edges, shared-tag edges, and vault stats."""
        with self._lock:
            notes = [
                _note_from_row(row)
                for row in self._conn.execute("SELECT * FROM brain_notes").fetchall()
            ]
            link_rows = self._conn.execute("SELECT * FROM brain_links").fetchall()
            tag_rows = self._conn.execute("SELECT slug, tag FROM brain_tags").fetchall()
        by_slug = {note["slug"]: note for note in notes}
        degree: dict[str, int] = {note["slug"]: 0 for note in notes}
        edges: list[dict[str, str]] = []
        seen_links: set[tuple[str, str]] = set()
        for row in link_rows:
            source = row["source_slug"]
            target = row["target_slug"]
            if source not in by_slug:
                continue
            degree[source] = degree.get(source, 0) + 1
            if target in by_slug and (source, target) not in seen_links:
                seen_links.add((source, target))
                degree[target] = degree.get(target, 0) + 1
                edges.append({"source": source, "target": target, "kind": "wikilink"})
        tags_of: dict[str, list[str]] = {}
        for row in tag_rows:
            tags_of.setdefault(row["tag"], []).append(row["slug"])
        seen_tags: set[tuple[str, str, str]] = set()
        for tag, slugs in tags_of.items():
            unique = [slug for slug in dict.fromkeys(slugs) if slug in by_slug]
            if len(unique) < 2 or len(unique) > 16:
                continue
            for index, left in enumerate(unique):
                for right in unique[index + 1 :]:
                    key = (left, right, tag)
                    if key in seen_tags:
                        continue
                    seen_tags.add(key)
                    edges.append(
                        {"source": left, "target": right, "kind": "shared_tag"}
                    )
        nodes = [
            {
                "slug": note["slug"],
                "title": note["title"],
                "type": note["type"],
                "folder": note["folder"],
                "tags": note["tags"],
                "link_count": degree.get(note["slug"], 0),
                "pinned": note["pinned"],
            }
            for note in notes
        ]
        linked = {slug for slug, count in degree.items() if count}
        distinct_tags = {row["tag"] for row in tag_rows}
        return {
            "nodes": nodes,
            "edges": edges,
            "stats": {
                "total_notes": len(notes),
                "total_links": len(seen_links),
                "total_tags": len(distinct_tags),
                "orphan_count": len(notes) - len(linked),
            },
        }

    def summary(self) -> dict[str, Any]:
        graph = self.get_graph()
        with self._lock:
            tag_rows = self._conn.execute(
                """
                SELECT tag, COUNT(*) AS n FROM brain_tags
                GROUP BY tag ORDER BY n DESC, tag ASC LIMIT 12
                """
            ).fetchall()
            recent_rows = self._conn.execute(
                """
                SELECT * FROM brain_notes
                ORDER BY updated_at DESC LIMIT 8
                """
            ).fetchall()
        return {
            "counts": graph["stats"],
            "top_tags": [
                {"tag": row["tag"], "count": int(row["n"])} for row in tag_rows
            ],
            "recent": [_note_from_row(row) for row in recent_rows],
            "settings": self.get_settings(),
        }

    # ------------------------------------------------------------------
    # Remember, import, Argus sync
    # ------------------------------------------------------------------

    def remember(
        self,
        *,
        content: str,
        title: str | None = None,
        type: str | None = None,
        tags: list[str] | None = None,
        folder: str | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:
        """Save a memory and wrap matching note titles in wikilinks."""
        clean = content.strip()
        if not clean:
            raise ValueError("content is required")
        note_type = _clean_type(type or "memory")
        note_title = (title or _title_from_body(clean)).strip() or "Memory"
        linked = self.autolink(clean, skip_titles={note_title})
        return self.create_note(
            title=note_title,
            body=linked,
            type=note_type,
            folder=folder,
            tags=tags,
            source=source or "manual",
        )

    def autolink(self, content: str, *, skip_titles: set[str] | None = None) -> str:
        """Wrap existing note titles in ``[[Title]]`` without touching links."""
        skip = {item.casefold() for item in (skip_titles or set())}
        titles: list[str] = []
        with self._lock:
            rows = self._conn.execute(
                "SELECT title, aliases FROM brain_notes"
            ).fetchall()
        for row in rows:
            title = row["title"]
            if title and title.casefold() not in skip and len(title.strip()) >= 3:
                titles.append(title)
            for alias in _loads(row["aliases"], []):
                if (
                    isinstance(alias, str)
                    and alias.casefold() not in skip
                    and len(alias.strip()) >= 3
                ):
                    titles.append(alias)
        if not titles:
            return content
        masked, tokens = _mask_protected(content)
        titles.sort(key=len, reverse=True)
        occupied: list[tuple[int, int]] = []
        chosen: list[tuple[int, int, str]] = []
        for label in titles:
            pattern = re.compile(
                rf"(?<![\w]){re.escape(label)}(?![\w])",
                re.IGNORECASE,
            )
            for match in pattern.finditer(masked):
                span = (match.start(), match.end())
                if any(span[0] < end and span[1] > start for start, end in occupied):
                    continue
                occupied.append(span)
                chosen.append((span[0], span[1], label))
        for start, end, label in sorted(chosen, key=lambda item: item[0], reverse=True):
            masked = masked[:start] + f"[[{label}]]" + masked[end:]
        return _unmask(masked, tokens)

    def import_notes(self, notes: list[dict[str, Any]]) -> dict[str, int]:
        """Upsert a batch of notes. A second import of the same slug is a no-op."""
        created = updated = skipped = 0
        for spec in notes:
            if not isinstance(spec, dict):
                continue
            outcome = self._import_one(spec)
            if outcome == "created":
                created += 1
            elif outcome == "updated":
                updated += 1
            else:
                skipped += 1
        return {"created": created, "updated": updated, "skipped": skipped}

    def sync_argus(self, argus_store: Any) -> dict[str, int]:
        """Upsert venture and agent notes from Argus without clobbering edits.

        Argus stores ventures as projects. Assignments become wikilinks in
        both directions. Text outside the managed markers is left alone.
        """
        agents = list(argus_store.list_agents())
        ventures = list(argus_store.list_projects())
        assignments = [
            item
            for item in argus_store.list_assignments()
            if item.get("is_active", True)
        ]
        agents_for: dict[str, list[str]] = {}
        ventures_for: dict[str, list[str]] = {}
        for item in assignments:
            project_id = str(item.get("project_id") or "")
            agent_id = str(item.get("agent_id") or "")
            agent_name = str(item.get("agent_name") or "")
            project_name = str(item.get("project_name") or "")
            if project_id and agent_name:
                agents_for.setdefault(project_id, []).append(agent_name)
            if agent_id and project_name:
                ventures_for.setdefault(agent_id, []).append(project_name)
        created = updated = unchanged = 0
        for venture in ventures:
            name = str(venture.get("name") or "Venture")
            links = _wikilink_list(agents_for.get(str(venture.get("id")), []))
            description = str(venture.get("description") or "").strip()
            managed = "\n".join(
                part
                for part in (
                    description,
                    f"Assigned agents: {links}"
                    if links
                    else "Assigned agents: none yet.",
                )
                if part
            )
            outcome = self._upsert_managed(
                slug=f"ventures/{_safe_leaf(str(venture.get('slug') or name))}",
                title=name,
                note_type="venture",
                folder="ventures",
                tags=["argus", "venture", *_string_list(venture.get("tags"))],
                managed=managed,
            )
            created, updated, unchanged = _tally(outcome, created, updated, unchanged)
        for agent in agents:
            name = str(agent.get("name") or "Agent")
            links = _wikilink_list(ventures_for.get(str(agent.get("id")), []))
            role = str(agent.get("role") or "").strip()
            managed = "\n".join(
                part
                for part in (
                    role,
                    f"Assigned ventures: {links}"
                    if links
                    else "Assigned ventures: none yet.",
                )
                if part
            )
            outcome = self._upsert_managed(
                slug=f"agents/{_safe_leaf(str(agent.get('slug') or name))}",
                title=name,
                note_type="agent",
                folder="agents",
                tags=["argus", "agent"],
                managed=managed,
            )
            created, updated, unchanged = _tally(outcome, created, updated, unchanged)
        return {
            "agents": len(agents),
            "ventures": len(ventures),
            "created": created,
            "updated": updated,
            "unchanged": unchanged,
        }

    def record_argus_memory(
        self,
        *,
        project_name: str,
        agent_name: str,
        prompt: str,
        output: str,
        findings: list[dict[str, Any]] | None = None,
        task_id: str = "",
    ) -> dict[str, Any]:
        """Append one interlinked Argus run under ``argus/``."""
        findings = findings or []
        leaf = _safe_leaf(project_name or "journal")
        slug = f"argus/{leaf}"
        notable = [
            item
            for item in findings
            if str(item.get("priority") or "").upper() in {"P0", "P1"}
        ]
        stamp = _now()
        finding_lines = []
        for item in notable or findings:
            priority = str(item.get("priority") or "P2").upper()
            title = str(item.get("title") or "Finding").strip()
            summary = str(item.get("summary") or "").strip()
            finding_lines.append(f"- **{priority}** {title} — {summary}".rstrip(" —"))
        section = "\n".join(
            [
                f"### {stamp} — {agent_name or 'Argus'}",
                "",
                f"Prompt: {_clip(prompt, 400)}",
                "",
                f"Outcome: {_clip(output, 600)}",
                "",
                f"[[{project_name}]] · [[{agent_name}]]"
                if project_name and agent_name
                else "",
                "",
                *finding_lines,
            ]
        ).strip()
        marker = task_id or uuid.uuid4().hex
        block = f"<!-- argus-run:{marker} -->\n{section}\n<!-- /argus-run:{marker} -->"
        existing = self.get_note(slug)
        if existing is None:
            body = f"# {project_name or 'Argus'} memory\n\n{block}\n"
            return self.create_note(
                title=f"{project_name or 'Argus'} memory",
                body=body,
                type="finding" if notable else "memory",
                folder="argus",
                tags=["argus", "memory"],
                source="argus",
                slug=slug,
            )
        body = _replace_marked_section(
            existing["body"],
            f"<!-- argus-run:{marker} -->",
            f"<!-- /argus-run:{marker} -->",
            block,
        )
        return self.update_note(
            slug,
            {
                "body": body,
                "type": "finding" if notable else existing["type"],
                "source": "argus",
            },
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _ranked_hits(self, query: str, *, pool: int) -> list[dict[str, Any]]:
        match = _fts_query(query)
        rows: list[sqlite3.Row]
        with self._lock:
            if match is None:
                rows = self._conn.execute(
                    """
                    SELECT *, 0.0 AS bm FROM brain_notes
                    ORDER BY pinned DESC, updated_at DESC
                    LIMIT ?
                    """,
                    (pool,),
                ).fetchall()
                scored = []
                for row in rows:
                    note = _note_from_row(row)
                    score = (1.4 if note["pinned"] else 1.0) + _recency_bonus(
                        note["updated_at"]
                    )
                    scored.append(_hit(note, query, score))
                scored.sort(key=lambda item: item["score"], reverse=True)
                return scored
            try:
                rows = self._conn.execute(
                    """
                    SELECT n.*, bm25(brain_notes_fts) AS bm
                    FROM brain_notes_fts
                    JOIN brain_notes n ON n.slug = brain_notes_fts.slug
                    WHERE brain_notes_fts MATCH ?
                    LIMIT ?
                    """,
                    (match, pool),
                ).fetchall()
            except sqlite3.OperationalError:
                logger.debug("Brain FTS query failed", exc_info=True)
                return []
        scored = []
        for row in rows:
            note = _note_from_row(row)
            relevance = max(0.0, -float(row["bm"]))
            if note["pinned"]:
                relevance = relevance * 1.35 + 0.05
            relevance += _recency_bonus(note["updated_at"])
            scored.append(_hit(note, query, relevance))
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored

    def _neighbor_slugs(self, slug: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT target_slug AS slug FROM brain_links WHERE source_slug = ?
                UNION
                SELECT source_slug AS slug FROM brain_links WHERE target_slug = ?
                """,
                (slug, slug),
            ).fetchall()
        return [row["slug"] for row in rows if row["slug"] and row["slug"] != slug]

    def _links_touching(self, slug: str, *, incoming: bool) -> list[dict[str, Any]]:
        if incoming:
            sql = "SELECT * FROM brain_links WHERE target_slug = ?"
        else:
            sql = "SELECT * FROM brain_links WHERE source_slug = ?"
        with self._lock:
            rows = self._conn.execute(sql, (slug,)).fetchall()
        results = []
        for row in rows:
            other = row["source_slug"] if incoming else row["target_slug"]
            note = self.get_note(other)
            results.append(
                {
                    "slug": other,
                    "title": note["title"] if note else other,
                    "link_text": row["link_text"],
                    "context_snippet": row["context_snippet"],
                    "resolved": note is not None,
                }
            )
        return results

    def _upsert_managed(
        self,
        *,
        slug: str,
        title: str,
        note_type: str,
        folder: str,
        tags: list[str],
        managed: str,
    ) -> str:
        slug = _validate_slug(slug)
        existing = self.get_note(slug)
        block = f"{_MANAGED_START}\n{managed.strip()}\n{_MANAGED_END}"
        if existing is None:
            body = f"# {title}\n\n{block}\n\n## Notes\n"
            self.create_note(
                title=title,
                body=body,
                type=note_type,
                folder=folder,
                tags=tags,
                source="argus",
                slug=slug,
            )
            return "created"
        body = _replace_marked_section(
            existing["body"],
            _MANAGED_START,
            _MANAGED_END,
            block,
        )
        same = (
            body.strip() == existing["body"].strip()
            and existing["title"] == title
            and existing["type"] == note_type
        )
        if same:
            return "unchanged"
        self.update_note(
            slug,
            {
                "title": title,
                "body": body,
                "type": note_type,
                "folder": folder,
                "tags": sorted(set([*existing["tags"], *tags])),
                "source": "argus",
            },
        )
        return "updated"

    def _import_one(self, spec: dict[str, Any]) -> str:
        title = str(spec.get("title") or "Untitled")
        body = str(
            spec.get("body")
            if spec.get("body") is not None
            else spec.get("content") or ""
        )
        note_type = str(spec.get("type") or "note")
        folder = spec.get("folder")
        slug = spec.get("slug")
        if not slug:
            folder_name = _clean_folder(
                str(folder or _TYPE_FOLDER[_clean_type(note_type)])
            )
            slug = f"{folder_name}/{_slugify(title) or 'note'}"
        slug = _validate_slug(str(slug))
        existing = self.get_note(slug)
        tags = _string_list(spec.get("tags"))
        aliases = _string_list(spec.get("aliases"))
        if existing is not None:
            same = (
                existing["body"].strip() == body.strip()
                and existing["title"] == title.strip()
                and existing["tags"] == tags
                and existing["type"] == _clean_type(note_type)
            )
            if same:
                return "skipped"
            self.update_note(
                slug,
                {
                    "title": title,
                    "body": body,
                    "type": note_type,
                    "tags": tags,
                    "aliases": aliases,
                    "source": spec.get("source") or "import",
                    "pinned": spec.get("pinned", existing["pinned"]),
                },
            )
            return "updated"
        self.create_note(
            title=title,
            body=body,
            type=note_type,
            folder=str(folder) if folder else None,
            tags=tags,
            aliases=aliases,
            source=str(spec.get("source") or "import"),
            pinned=bool(spec.get("pinned") or False),
            slug=slug,
            note_id=str(spec["id"]) if spec.get("id") else None,
        )
        return "created"

    def _write_imported(self, spec: dict[str, Any]) -> None:
        """Write a seed note without indexing. ``reindex`` follows."""
        try:
            title = str(spec.get("title") or "Untitled")
            note_type = _clean_type(str(spec.get("type") or "note"))
            folder = _clean_folder(str(spec.get("folder") or _TYPE_FOLDER[note_type]))
            slug = _validate_slug(
                str(spec.get("slug") or f"{folder}/{_slugify(title) or 'note'}")
            )
            body = str(
                spec.get("body")
                if spec.get("body") is not None
                else spec.get("content") or ""
            )
            now = _now()
            record = _normalize_record(
                {
                    "id": str(spec.get("id") or uuid.uuid4().hex),
                    "slug": slug,
                    "title": title,
                    "type": note_type,
                    "folder": folder,
                    "tags": _string_list(spec.get("tags")),
                    "aliases": _string_list(spec.get("aliases")),
                    "source": _clean_source(str(spec.get("source") or "import")),
                    "pinned": bool(spec.get("pinned") or False),
                    "created_at": str(spec.get("created_at") or now),
                    "updated_at": str(spec.get("updated_at") or now),
                    "body": body,
                }
            )
            self._write_record(self._note_path(slug), record)
        except (BrainPathError, ValueError):
            logger.debug("Skipping invalid brain seed note", exc_info=True)

    def _iter_note_files(self) -> list[tuple[str, Path]]:
        vault = self.vault.resolve()
        found: list[tuple[str, Path]] = []
        if not vault.is_dir():
            return found
        for path in vault.rglob("*.md"):
            if not path.is_file() or path.is_symlink():
                continue
            resolved = path.resolve()
            if not resolved.is_relative_to(vault):
                continue
            relative = resolved.relative_to(vault).as_posix()
            if not relative.endswith(".md"):
                continue
            slug = relative[: -len(".md")]
            try:
                _validate_slug(slug)
            except BrainPathError:
                continue
            found.append((slug, resolved))
        return found

    def _note_path(self, slug: str) -> Path:
        safe = _validate_slug(slug)
        vault = self.vault.resolve()
        current = vault
        parts = safe.split("/")
        for part in parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise BrainPathError("path escapes the vault")
            if current.exists():
                if not current.is_dir():
                    raise BrainPathError("path escapes the vault")
                if not current.resolve().is_relative_to(vault):
                    raise BrainPathError("path escapes the vault")
        leaf = current / f"{parts[-1]}.md"
        if leaf.is_symlink():
            raise BrainPathError("path escapes the vault")
        parent = leaf.parent
        if parent.exists():
            parent_resolved = parent.resolve()
            if not parent_resolved.is_relative_to(vault):
                raise BrainPathError("path escapes the vault")
            resolved = parent_resolved / leaf.name
        else:
            resolved = leaf
        if not resolved.is_relative_to(vault):
            raise BrainPathError("path escapes the vault")
        if resolved.suffix.lower() != ".md":
            raise BrainPathError("path escapes the vault")
        return resolved

    def _write_record(self, path: Path, record: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Re-check after creating folders so a raced symlink cannot escape.
        self._note_path(record["slug"])
        payload = render_markdown(record)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(payload, encoding="utf-8")
        os.replace(temporary, path)

    def _record_from_file(
        self,
        slug: str,
        path: Path,
        meta: dict[str, Any],
        body: str,
    ) -> dict[str, Any]:
        stat = path.stat()
        fallback = datetime.fromtimestamp(stat.st_mtime, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        folder = slug.rsplit("/", 1)[0] if "/" in slug else "notes"
        title = str(meta.get("title") or _title_from_body(body) or path.stem)
        return _normalize_record(
            {
                "id": str(meta.get("id") or uuid.uuid5(uuid.NAMESPACE_URL, slug).hex),
                "slug": slug,
                "title": title,
                "type": str(meta.get("type") or "note"),
                "folder": str(meta.get("folder") or folder),
                "tags": meta.get("tags") or [],
                "aliases": meta.get("aliases") or [],
                "source": str(meta.get("source") or "import"),
                "pinned": meta.get("pinned", False),
                "created_at": str(meta.get("created_at") or fallback),
                "updated_at": str(meta.get("updated_at") or fallback),
                "body": body,
            }
        )

    def _insert_record_locked(self, record: dict[str, Any]) -> None:
        tags = record["tags"]
        aliases = record["aliases"]
        self._conn.execute(
            """
            INSERT INTO brain_notes (
                id, slug, title, type, folder, tags, aliases, source,
                pinned, created_at, updated_at, body
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["id"],
                record["slug"],
                record["title"],
                record["type"],
                record["folder"],
                json.dumps(tags),
                json.dumps(aliases),
                record["source"],
                int(record["pinned"]),
                record["created_at"],
                record["updated_at"],
                record["body"],
            ),
        )
        self._conn.execute(
            """
            INSERT INTO brain_notes_fts (title, body, tags, aliases, slug)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                record["title"],
                record["body"],
                " ".join(tags),
                " ".join(aliases),
                record["slug"],
            ),
        )
        for tag in _collect_tags(tags, record["body"]):
            self._conn.execute(
                "INSERT INTO brain_tags (slug, tag) VALUES (?, ?)",
                (record["slug"], tag),
            )

    def _upsert_index(self, record: dict[str, Any]) -> None:
        with self._lock:
            self._delete_index_locked(record["slug"])
            self._insert_record_locked(record)
            self._rebuild_links_locked()
            self._conn.commit()

    def _delete_index(self, slug: str) -> None:
        with self._lock:
            self._delete_index_locked(slug)
            self._conn.commit()

    def _delete_index_locked(self, slug: str) -> None:
        self._conn.execute("DELETE FROM brain_notes WHERE slug = ?", (slug,))
        self._conn.execute("DELETE FROM brain_tags WHERE slug = ?", (slug,))
        self._conn.execute(
            "DELETE FROM brain_links WHERE source_slug = ? OR target_slug = ?",
            (slug, slug),
        )
        self._conn.execute("DELETE FROM brain_notes_fts WHERE slug = ?", (slug,))

    def _rebuild_links_locked(self) -> None:
        rows = self._conn.execute(
            "SELECT slug, title, aliases, body FROM brain_notes"
        ).fetchall()
        lookup: dict[str, str] = {}
        for row in rows:
            lookup[row["slug"].casefold()] = row["slug"]
            lookup[row["title"].casefold()] = row["slug"]
            lookup[_slugify(row["title"])] = row["slug"]
            for alias in _loads(row["aliases"], []):
                if isinstance(alias, str) and alias.strip():
                    lookup[alias.casefold()] = row["slug"]
        self._conn.execute("DELETE FROM brain_links")
        for row in rows:
            for link in extract_wikilinks(row["body"]):
                raw = link["target"].strip()
                target = lookup.get(raw.casefold()) or lookup.get(_slugify(raw)) or raw
                self._conn.execute(
                    """
                    INSERT INTO brain_links (
                        source_slug, target_slug, link_text, context_snippet
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        row["slug"],
                        target,
                        link["link_text"],
                        link["context_snippet"],
                    ),
                )


def get_brain_store() -> BrainStore:
    """Return the vault for the current ``OPENJARVIS_HOME``."""
    global _brain, _brain_home
    home = get_config_dir()
    with _lock_guard:
        if _brain is None or _brain_home != home:
            if _brain is not None:
                _brain.close()
            _brain = BrainStore(home)
            _brain_home = home
        return _brain


def reset_brain_store() -> None:
    """Drop the cached vault. Tests use this between temp homes."""
    global _brain, _brain_home
    with _lock_guard:
        if _brain is not None:
            _brain.close()
        _brain = None
        _brain_home = None


def format_brain_memory(hits: list[dict[str, Any]]) -> str:
    """A short ``<brain_memory>`` block for a model prompt."""
    if not hits:
        return ""
    lines = ["<brain_memory>"]
    for hit in hits[:8]:
        prefix = "linked " if hit.get("neighbor") else ""
        snippet = (hit.get("snippet") or "").strip()
        lines.append(
            f"- {prefix}[[{hit['title']}]] ({hit.get('type') or 'note'}): {snippet}"
        )
    lines.append("</brain_memory>")
    return "\n".join(lines)


def is_brain_memory_only(content: str) -> bool:
    """True when a system message is only the injected brain block."""
    text = (content or "").strip()
    if not text.startswith("<brain_memory>") or "</brain_memory>" not in text:
        return False
    return text.split("</brain_memory>", 1)[1].strip() == ""


def apply_chat_recall(messages: list[Any], query: str, brain: BrainStore) -> list[Any]:
    """Prepend vault notes when chat recall is on and the vault is non-empty."""
    if not query or not brain.get_settings().get("auto_recall_chat", True):
        return messages
    if brain.count_notes() == 0:
        return messages
    block = format_brain_memory(brain.recall(query, limit=5, include_neighbors=True))
    if not block:
        return messages
    from openjarvis.server.models import ChatMessage

    updated: list[Any] = []
    inserted = False
    for message in messages:
        role = getattr(message, "role", "")
        if role == "system" and not inserted:
            content = f"{getattr(message, 'content', '') or ''}\n\n{block}".strip()
            if hasattr(message, "model_copy"):
                updated.append(message.model_copy(update={"content": content}))
            else:
                updated.append(ChatMessage(role="system", content=content))
            inserted = True
            continue
        updated.append(message)
    if not inserted:
        updated.insert(0, ChatMessage(role="system", content=block))
    return updated


def render_markdown(record: dict[str, Any]) -> str:
    """Serialize a note to YAML frontmatter plus markdown body."""
    lines = ["---"]
    for key in _FRONTMATTER_KEYS:
        lines.append(f"{key}: {_yaml_value(record[key])}")
    lines.append("---")
    body = record.get("body") or ""
    if body and not body.startswith("\n"):
        return "\n".join(lines) + "\n" + body.rstrip() + "\n"
    return "\n".join(lines) + "\n" + body


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse a leading YAML block. Unknown documents stay body-only."""
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        return {}, text
    meta = _parse_yaml_block("\n".join(lines[1:end]))
    body = "\n".join(lines[end + 1 :])
    if body.startswith("\n"):
        body = body[1:]
    return meta, body


def extract_wikilinks(body: str) -> list[dict[str, str]]:
    """Pull Obsidian ``[[Target]]`` and ``[[Target|Alias]]`` links from prose."""
    visible = _blank_code(body)
    links = []
    for match in _WIKILINK_RE.finditer(visible):
        target = match.group(1).strip()
        alias = (match.group(2) or "").strip()
        if not target:
            continue
        start = max(0, match.start() - 60)
        end = min(len(body), match.end() + 60)
        snippet = " ".join(body[start:end].split())
        links.append(
            {
                "target": target,
                "link_text": alias or target,
                "context_snippet": snippet[:180],
            }
        )
    return links


def _blank_code(text: str) -> str:
    def replacer(match: re.Match[str]) -> str:
        return " " * len(match.group(0))

    blanked = re.sub(r"```.*?```", replacer, text, flags=re.DOTALL)
    return re.sub(r"`[^`\n]*`", replacer, blanked)


def _parse_yaml_block(block: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    lines = block.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip() or line.strip().startswith("#"):
            index += 1
            continue
        if ":" not in line:
            index += 1
            continue
        key, raw = line.split(":", 1)
        key = key.strip()
        raw = raw.strip()
        if raw in {"", "|", ">"}:
            items: list[Any] = []
            index += 1
            while index < len(lines) and lines[index].startswith(("  - ", "- ")):
                item = lines[index].strip()[2:].strip()
                items.append(_parse_scalar(item))
                index += 1
            data[key] = items
            continue
        if raw.startswith("[") and raw.endswith("]"):
            data[key] = _parse_flow_list(raw)
        else:
            data[key] = _parse_scalar(raw)
        index += 1
    return data


def _parse_flow_list(raw: str) -> list[Any]:
    inner = raw[1:-1].strip()
    if not inner:
        return []
    values: list[Any] = []
    current: list[str] = []
    quote: str | None = None
    for char in inner:
        if quote:
            current.append(char)
            if char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
            current.append(char)
            continue
        if char == ",":
            values.append(_parse_scalar("".join(current).strip()))
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        values.append(_parse_scalar(tail))
    return values


def _parse_scalar(raw: str) -> Any:
    if raw in {"true", "True", "TRUE"}:
        return True
    if raw in {"false", "False", "FALSE"}:
        return False
    if raw in {"null", "Null", "~", ""}:
        return ""
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {'"', "'"}:
        if raw[0] == '"':
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return raw[1:-1]
        return raw[1:-1].replace("''", "'")
    return raw


def _yaml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return (
            "["
            + ", ".join(json.dumps(str(item), ensure_ascii=False) for item in value)
            + "]"
        )
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return json.dumps("" if value is None else str(value), ensure_ascii=False)


def _validate_slug(slug: str) -> str:
    if not isinstance(slug, str) or not slug or slug != slug.strip():
        raise BrainPathError("unsafe note path")
    if slug.startswith(("/", "\\")) or "\\" in slug or "\x00" in slug:
        raise BrainPathError("unsafe note path")
    if len(slug) > 240:
        raise BrainPathError("unsafe note path")
    parts = slug.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise BrainPathError("unsafe note path")
    for part in parts:
        if part.startswith(".") or ".." in part or _SLUG_UNSAFE.search(part):
            raise BrainPathError("unsafe note path")
        if part.endswith(" ") or part.endswith("."):
            raise BrainPathError("unsafe note path")
    return slug


def _clean_folder(folder: str) -> str:
    cleaned = folder.strip().strip("/")
    if not cleaned:
        raise ValueError("folder is required")
    return _validate_slug(cleaned)


def _safe_leaf(value: str) -> str:
    leaf = _slugify(value) or "note"
    return _validate_slug(leaf)


def _slugify(value: str) -> str:
    lowered = value.strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    return slug[:80]


def _clean_type(value: str) -> str:
    cleaned = value.strip().lower()
    if cleaned not in NOTE_TYPES:
        raise ValueError(f"unsupported note type: {value}")
    return cleaned


def _clean_source(value: str) -> str:
    cleaned = value.strip().lower()
    if cleaned not in NOTE_SOURCES:
        raise ValueError(f"unsupported note source: {value}")
    return cleaned


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = (
            re.split(r"[,#]", value)
            if "," in value or value.startswith("#")
            else [value]
        )
        return _dedupe(parts)
    if isinstance(value, list):
        return _dedupe(str(item) for item in value)
    return []


def _dedupe(items: Any) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        cleaned = str(item).strip().lstrip("#")
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def _collect_tags(frontmatter_tags: list[str], body: str) -> list[str]:
    tags = [tag.lower() for tag in frontmatter_tags]
    visible = _blank_code(body)
    for match in _TAG_RE.finditer(visible):
        tags.append(match.group(1).lower())
    return _dedupe(tags)


def _normalize_record(raw: dict[str, Any]) -> dict[str, Any]:
    raw_type = str(raw.get("type") or "note").strip().lower()
    note_type = raw_type if raw_type in NOTE_TYPES else "note"
    folder = _clean_folder(str(raw.get("folder") or _TYPE_FOLDER[note_type]))
    slug = _validate_slug(str(raw["slug"]))
    raw_source = str(raw.get("source") or "manual").strip().lower()
    source = raw_source if raw_source in NOTE_SOURCES else "import"
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex),
        "slug": slug,
        "title": str(raw.get("title") or "Untitled").strip() or "Untitled",
        "type": note_type,
        "folder": folder,
        "tags": _string_list(raw.get("tags")),
        "aliases": _string_list(raw.get("aliases")),
        "source": source,
        "pinned": bool(raw.get("pinned")),
        "created_at": str(raw.get("created_at") or _now()),
        "updated_at": str(raw.get("updated_at") or _now()),
        "body": str(raw.get("body") or ""),
    }


def _note_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "slug": row["slug"],
        "title": row["title"],
        "type": row["type"],
        "folder": row["folder"],
        "tags": _loads(row["tags"], []),
        "aliases": _loads(row["aliases"], []),
        "source": row["source"],
        "pinned": bool(row["pinned"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "body": row["body"],
    }


def _summary(note: dict[str, Any]) -> dict[str, Any]:
    return {
        "slug": note["slug"],
        "title": note["title"],
        "type": note["type"],
        "folder": note["folder"],
        "tags": note["tags"],
        "pinned": note["pinned"],
    }


def _hit(note: dict[str, Any], query: str, score: float) -> dict[str, Any]:
    return {
        **_summary(note),
        "snippet": _snippet(note["body"], query),
        "score": score,
        "neighbor": False,
        "via": None,
    }


def _snippet(body: str, query: str) -> str:
    compact = " ".join((body or "").split())
    if not compact:
        return ""
    tokens = _FTS_TOKEN_RE.findall(query or "")
    lowered = compact.casefold()
    index = -1
    for token in tokens:
        index = lowered.find(token.casefold())
        if index >= 0:
            break
    if index < 0:
        return compact[:180]
    start = max(0, index - 40)
    return compact[start : start + 180]


def _fts_query(query: str) -> str | None:
    tokens = []
    seen: set[str] = set()
    for token in _FTS_TOKEN_RE.findall(query or ""):
        cleaned = token.replace('"', "").casefold()
        if len(cleaned) < 2 or cleaned in seen:
            continue
        seen.add(cleaned)
        tokens.append(f'"{cleaned}"')
        if len(tokens) >= 24:
            break
    if not tokens:
        return None
    return " OR ".join(tokens)


def _recency_bonus(updated_at: str) -> float:
    try:
        stamp = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    age_days = max(
        0.0,
        (datetime.now(timezone.utc) - stamp).total_seconds() / 86400,
    )
    return 0.25 / (1.0 + age_days)


def _title_from_body(body: str) -> str:
    for line in body.splitlines():
        cleaned = line.strip().lstrip("#").strip()
        if cleaned:
            return cleaned[:80]
    return "Memory"


def _clip(text: str, limit: int) -> str:
    compact = " ".join((text or "").split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _now() -> str:
    return (
        datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def _loads(raw: str, fallback: Any) -> Any:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def _wikilink_list(names: list[str]) -> str:
    seen: set[str] = set()
    links: list[str] = []
    for name in names:
        cleaned = name.strip()
        if not cleaned or cleaned.casefold() in seen:
            continue
        seen.add(cleaned.casefold())
        links.append(f"[[{cleaned}]]")
    return ", ".join(links)


def _replace_marked_section(body: str, start: str, end: str, block: str) -> str:
    if start in body and end in body:
        prefix, rest = body.split(start, 1)
        _, suffix = rest.split(end, 1)
        return f"{prefix}{block}{suffix}"
    stripped = body.rstrip()
    if not stripped:
        return block + "\n"
    return stripped + "\n\n" + block + "\n"


def _mask_protected(text: str) -> tuple[str, list[str]]:
    tokens: list[str] = []

    def replacer(match: re.Match[str]) -> str:
        tokens.append(match.group(0))
        return f"\ue000{len(tokens) - 1}\ue001"

    pattern = re.compile(r"```.*?```|`[^`\n]*`|\[\[[^\[\]]+\]\]", re.DOTALL)
    return pattern.sub(replacer, text), tokens


def _unmask(text: str, tokens: list[str]) -> str:
    def replacer(match: re.Match[str]) -> str:
        return tokens[int(match.group(1))]

    return re.sub(r"\ue000(\d+)\ue001", replacer, text)


def _tally(
    outcome: str,
    created: int,
    updated: int,
    unchanged: int,
) -> tuple[int, int, int]:
    if outcome == "created":
        return created + 1, updated, unchanged
    if outcome == "updated":
        return created, updated + 1, unchanged
    return created, updated, unchanged + 1
