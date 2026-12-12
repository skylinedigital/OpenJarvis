"""Read-only graph of the Central Brain, Argus agents, and ventures.

The payload is a render model. It copies live counts and public labels only.
System prompts, task prompts, and note bodies stay in their stores.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

_RECENT_SECONDS = 6 * 60 * 60
_MAX_PROJECT_EDGES = 64
_MAX_PROJECT_DEGREE = 4
_BROAD_TAG_COUNT = 8
_GENERIC_TAGS = frozenset({"argus", "venture", "agent", "note"})
_DATABASES = (
    ("brain-sqlite", "SQLite Brain DB", "notes"),
    ("fts5-index", "FTS5 Index", "rows"),
    ("argus-store", "Argus Store", "tasks"),
    ("vault-markdown", "Vault Sync", "files"),
)
_STATUS_ENERGY = {
    "running": 1.0,
    "pending_approval": 0.78,
    "recent": 0.58,
    "idle": 0.3,
}
_TASK_FEED = {
    "running": ("task_running", "is running"),
    "pending_approval": ("pending_approval", "is waiting for approval"),
    "completed": ("task_completed", "completed a run"),
    "failed": ("task_failed", "failed a run"),
    "cancelled": ("task_cancelled", "cancelled a run"),
    "queued": ("task_queued", "queued a run"),
}


def build_topology(
    argus: Any,
    brain: Any | None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Aggregate Argus and the Brain vault into one graph payload."""
    clock = datetime.now(timezone.utc).timestamp() if now is None else float(now)
    summary = argus.summary(clock)
    counts = argus.count_rows()
    agents = list(argus.list_agents())
    projects = list(argus.list_projects())
    assignments = [
        item for item in argus.list_assignments() if item.get("is_active", True)
    ]
    tasks = _collect_tasks(argus)
    graph, health, settings = _brain_view(brain)
    note_of = _project_notes(projects, graph)
    agent_nodes = _agent_nodes(agents, assignments, tasks, clock)
    project_nodes = _project_nodes(projects, assignments, tasks, note_of, clock)
    edges = _edges(agent_nodes, project_nodes, assignments, tasks, note_of, graph)
    feed = _activity(agent_nodes, project_nodes, tasks, health.get("recent") or [])
    stats = graph.get("stats") or {}
    recall_chat = bool(settings.get("auto_recall_chat"))
    recall_argus = bool(settings.get("auto_recall_argus"))
    return {
        "core": {
            "id": "central-brain",
            "note_count": int(stats.get("total_notes") or 0),
            "wikilink_count": int(stats.get("total_links") or 0),
            "tag_count": int(stats.get("total_tags") or 0),
            "active_recall": recall_chat or recall_argus,
            "autonomy_enabled": bool(summary.get("autonomy_enabled")),
            "today_spend_usd": round(float(summary.get("today_spend_usd") or 0), 6),
            "budget_usd": round(float(summary.get("global_daily_budget_usd") or 0), 6),
        },
        "databases": _databases(health, counts, brain is not None),
        "agents": agent_nodes,
        "projects": project_nodes,
        "edges": edges,
        "activity_feed": feed[:10],
    }


def build_project_edges(
    projects: list[dict[str, Any]],
    *,
    wikilinks: list[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Wikilinks first, then tag and category paths, under a degree cap."""
    by_id = {str(item["id"]): item for item in projects}
    candidates: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    def offer(left: str, right: str, energy: float, reason: str) -> None:
        if left not in by_id or right not in by_id or left == right:
            return
        pair = tuple(sorted((left, right)))
        if pair in seen_pairs:
            return
        seen_pairs.add(pair)
        boosted = _boost(by_id[left], by_id[right], energy)
        candidates.append(
            {
                "source": pair[0],
                "target": pair[1],
                "energy": boosted,
                "reason": reason,
            }
        )

    for left, right in wikilinks:
        offer(str(left), str(right), 0.92, "wikilink")
    for tag, members in _grouped(projects, _project_tags).items():
        if tag in _GENERIC_TAGS or _tag_is_broad(len(members), len(projects)):
            continue
        ordered = sorted(members)
        for index in range(len(ordered) - 1):
            offer(ordered[index], ordered[index + 1], 0.62, "tag")
    categories = _grouped(projects, lambda item: [item.get("category")])
    for _category, members in categories.items():
        ordered = sorted(members)
        if len(ordered) < 2:
            continue
        for index in range(len(ordered) - 1):
            offer(ordered[index], ordered[index + 1], 0.42, "category")
        if 2 < len(ordered) <= 6:
            offer(ordered[-1], ordered[0], 0.42, "category")
    candidates.sort(
        key=lambda item: (
            -float(item["energy"]),
            item["source"],
            item["target"],
        )
    )
    degree: Counter[str] = Counter()
    chosen: list[dict[str, Any]] = []
    for item in candidates:
        left = str(item["source"])
        right = str(item["target"])
        if degree[left] >= _MAX_PROJECT_DEGREE or degree[right] >= _MAX_PROJECT_DEGREE:
            continue
        if len(chosen) >= _MAX_PROJECT_EDGES:
            break
        degree[left] += 1
        degree[right] += 1
        chosen.append(
            _edge(
                "project_project",
                left,
                right,
                float(item["energy"]),
            )
        )
    return chosen


def _brain_view(
    brain: Any | None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    empty_graph = {
        "nodes": [],
        "edges": [],
        "stats": {"total_notes": 0, "total_links": 0, "total_tags": 0},
    }
    empty_health = {
        "note_rows": 0,
        "fts_rows": 0,
        "vault_files": 0,
        "fts_healthy": False,
        "vault_healthy": False,
        "recent": [],
    }
    if brain is None:
        return empty_graph, empty_health, {}
    try:
        graph = brain.get_graph()
        health = brain.storage_health()
        settings = brain.get_settings()
    except Exception:
        logger.warning("Brain topology snapshot failed", exc_info=True)
        return empty_graph, empty_health, {}
    if not isinstance(graph, dict):
        graph = empty_graph
    if not isinstance(health, dict):
        health = empty_health
    if not isinstance(settings, dict):
        settings = {}
    return graph, health, settings


def _collect_tasks(store: Any) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    batches = (
        store.list_tasks(limit=200),
        store.list_tasks(status="running", limit=100),
        store.list_tasks(status="pending_approval", limit=100),
    )
    for batch in batches:
        for task in batch:
            merged[str(task["id"])] = task
    return list(merged.values())


def _project_notes(
    projects: list[dict[str, Any]],
    graph: dict[str, Any],
) -> dict[str, str]:
    nodes = graph.get("nodes") or []
    by_slug = {str(node.get("slug") or ""): node for node in nodes}
    by_title = {
        str(node.get("title") or "").casefold(): str(node.get("slug") or "")
        for node in nodes
        if node.get("title")
    }
    found: dict[str, str] = {}
    for project in projects:
        project_id = str(project["id"])
        slug = str(project.get("slug") or "")
        for candidate in (f"ventures/{slug}", slug):
            if candidate and candidate in by_slug:
                found[project_id] = candidate
                break
        else:
            titled = by_title.get(str(project.get("name") or "").casefold())
            if titled:
                found[project_id] = titled
                continue
            leaf = f"/{slug}" if slug else ""
            for note_slug in by_slug:
                if leaf and note_slug.endswith(leaf):
                    found[project_id] = note_slug
                    break
    return found


def _agent_nodes(
    agents: list[dict[str, Any]],
    assignments: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    now: float,
) -> list[dict[str, Any]]:
    assigned = Counter(
        str(item.get("agent_id") or "") for item in assignments if item.get("agent_id")
    )
    nodes = []
    for agent in agents:
        agent_id = str(agent["id"])
        own = [task for task in tasks if str(task.get("agent_id") or "") == agent_id]
        newest = _newest(own)
        nodes.append(
            {
                "id": agent_id,
                "codename": str(agent.get("slug") or agent.get("name") or agent_id),
                "name": str(agent.get("name") or agent.get("slug") or "Agent"),
                "role": str(agent.get("role") or ""),
                "model": str(agent.get("primary_model") or ""),
                "is_enabled": bool(agent.get("is_enabled")),
                "requires_approval": bool(agent.get("requires_approval")),
                "status": _agent_status(agent, own, now),
                "assigned_count": int(assigned.get(agent_id, 0)),
                "last_run_at": agent.get("last_run_at"),
                "recent_task_status": newest.get("status") if newest else None,
            }
        )
    return nodes


def _project_nodes(
    projects: list[dict[str, Any]],
    assignments: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    note_of: dict[str, str],
    now: float,
) -> list[dict[str, Any]]:
    assigned = Counter(
        str(item.get("project_id") or "")
        for item in assignments
        if item.get("project_id")
    )
    nodes = []
    for project in projects:
        project_id = str(project["id"])
        own = [
            task for task in tasks if str(task.get("project_id") or "") == project_id
        ]
        score = _activity_score(own, now)
        nodes.append(
            {
                "id": project_id,
                "name": str(project.get("name") or project.get("slug") or "Project"),
                "slug": str(project.get("slug") or ""),
                "category": str(project.get("category") or ""),
                "tags": _string_list(project.get("tags")),
                "is_active": bool(project.get("is_active")),
                "url": str(project.get("url") or ""),
                "health_score": project.get("health_score"),
                "assigned_agent_count": int(assigned.get(project_id, 0)),
                "brain_note_path": note_of.get(project_id),
                "recent_activity_score": score,
                "description": _clip(project.get("description") or ""),
            }
        )
    return nodes


def _edges(
    agents: list[dict[str, Any]],
    projects: list[dict[str, Any]],
    assignments: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    note_of: dict[str, str],
    graph: dict[str, Any],
) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    for db_id, _label, _unit in _DATABASES:
        edges.append(_edge("brain_db", "central-brain", db_id, 1.0))
    by_agent = {agent["id"]: agent for agent in agents}
    for agent in agents:
        energy = _STATUS_ENERGY.get(str(agent["status"]), 0.3)
        edges.append(_edge("agent_brain", agent["id"], "central-brain", energy))
        if agent["status"] != "idle":
            edges.append(_edge("agent_brain", agent["id"], "argus-store", energy))
    pair_status: dict[tuple[str, str], str] = {}
    for task in sorted(tasks, key=lambda item: _epoch(item.get("created_at"))):
        agent_id = str(task.get("agent_id") or "")
        project_id = str(task.get("project_id") or "")
        if agent_id and project_id:
            pair_status[(agent_id, project_id)] = str(task.get("status") or "")
    seen_assign: set[tuple[str, str]] = set()
    for item in assignments:
        agent_id = str(item.get("agent_id") or "")
        project_id = str(item.get("project_id") or "")
        if not agent_id or not project_id or (agent_id, project_id) in seen_assign:
            continue
        if agent_id not in by_agent:
            continue
        seen_assign.add((agent_id, project_id))
        edges.append(
            _edge(
                "agent_project",
                agent_id,
                project_id,
                _pair_energy(
                    str(by_agent[agent_id]["status"]),
                    pair_status.get((agent_id, project_id), ""),
                ),
            )
        )
    project_ids = {project["id"] for project in projects}
    for project in projects:
        if project.get("brain_note_path"):
            hot = float(project.get("recent_activity_score") or 0)
            edges.append(
                _edge(
                    "project_brain",
                    project["id"],
                    "central-brain",
                    min(1.0, 0.7 + hot * 0.3),
                )
            )
    slug_to_project = {path: project_id for project_id, path in note_of.items()}
    wikilinks: list[tuple[str, str]] = []
    for link in graph.get("edges") or []:
        if link.get("kind") != "wikilink":
            continue
        left = slug_to_project.get(str(link.get("source") or ""))
        right = slug_to_project.get(str(link.get("target") or ""))
        if left and right and left in project_ids and right in project_ids:
            wikilinks.append((left, right))
    tag_projects = []
    for project in projects:
        tags = set(_string_list(project.get("tags")))
        slug = note_of.get(project["id"])
        if slug:
            for node in graph.get("nodes") or []:
                if str(node.get("slug") or "") == slug:
                    tags.update(_string_list(node.get("tags")))
        tag_projects.append({**project, "tags": sorted(tags)})
    edges.extend(build_project_edges(tag_projects, wikilinks=wikilinks))
    return edges


def _databases(
    health: dict[str, Any],
    counts: dict[str, int],
    brain_up: bool,
) -> list[dict[str, Any]]:
    if health.get("fts_healthy"):
        fts_health = "ok"
    else:
        fts_health = "degraded" if brain_up else "offline"
    vault_health = (
        "ok" if health.get("vault_healthy") else ("degraded" if brain_up else "offline")
    )
    sqlite_health = "ok" if brain_up else "offline"
    specs = {
        "brain-sqlite": (
            int(health.get("note_rows") or 0),
            sqlite_health,
            "Canonical note rows for recall and the graph.",
        ),
        "fts5-index": (
            int(health.get("fts_rows") or 0),
            fts_health,
            "Full-text index used by active recall.",
        ),
        "argus-store": (
            int(counts.get("tasks") or 0),
            "ok",
            (
                f"{int(counts.get('agents') or 0)} agents · "
                f"{int(counts.get('assignments') or 0)} assignments"
            ),
        ),
        "vault-markdown": (
            int(health.get("vault_files") or 0),
            vault_health,
            "Markdown notes on disk. The index is derived.",
        ),
    }
    nodes = []
    for db_id, label, unit in _DATABASES:
        count, status, detail = specs[db_id]
        nodes.append(
            {
                "id": db_id,
                "label": label,
                "kind": "database",
                "count": count,
                "unit": unit,
                "health": status,
                "detail": detail,
            }
        )
    return nodes


def _activity(
    agents: list[dict[str, Any]],
    projects: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    recent_notes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    names = {agent["id"]: agent["name"] for agent in agents}
    ventures = {project["id"]: project["name"] for project in projects}
    events: list[dict[str, Any]] = []
    for task in tasks:
        status = str(task.get("status") or "")
        kind, verb = _TASK_FEED.get(status, ("task_update", status or "updated"))
        agent_id = str(task.get("agent_id") or "")
        project_id = str(task.get("project_id") or "")
        when = _epoch(
            task.get("completed_at") or task.get("started_at") or task.get("created_at")
        )
        who = names.get(agent_id) or "Agent"
        events.append(
            {
                "id": f"task:{task.get('id')}",
                "kind": kind,
                "title": f"{who} {verb}",
                "detail": ventures.get(project_id, ""),
                "at": when,
                "node_id": agent_id or project_id or "central-brain",
            }
        )
    for note in recent_notes:
        title = str(note.get("title") or "Note")
        events.append(
            {
                "id": f"brain:{note.get('slug')}",
                "kind": "brain_update",
                "title": f"Brain updated {title}",
                "detail": str(note.get("slug") or ""),
                "at": _epoch(note.get("updated_at")),
                "node_id": "central-brain",
            }
        )
    events.sort(key=lambda item: float(item.get("at") or 0), reverse=True)
    return events


def _agent_status(
    agent: dict[str, Any],
    tasks: list[dict[str, Any]],
    now: float,
) -> str:
    statuses = {str(task.get("status") or "") for task in tasks}
    if "running" in statuses or agent.get("status") == "running":
        return "running"
    if "pending_approval" in statuses:
        return "pending_approval"
    last = _epoch(agent.get("last_run_at"))
    if last and now - last <= _RECENT_SECONDS:
        return "recent"
    for task in tasks:
        if str(task.get("status") or "") not in {"completed", "failed", "cancelled"}:
            continue
        when = _epoch(task.get("completed_at") or task.get("created_at"))
        if when and now - when <= _RECENT_SECONDS:
            return "recent"
    return "idle"


def _activity_score(tasks: list[dict[str, Any]], now: float) -> float:
    score = 0.0
    for task in tasks:
        status = str(task.get("status") or "")
        when = _epoch(
            task.get("completed_at") or task.get("started_at") or task.get("created_at")
        )
        age = now - when if when else 1e9
        if status == "running":
            score += 1.0
        elif status == "pending_approval":
            score += 0.7
        elif status in {"completed", "failed"} and age <= _RECENT_SECONDS:
            score += 0.45
        elif status == "queued" and age <= _RECENT_SECONDS:
            score += 0.2
    return round(min(1.0, score), 3)


def _pair_energy(agent_status: str, task_status: str) -> float:
    if task_status == "running":
        return 1.0
    if task_status == "pending_approval":
        return 0.82
    if agent_status in {"running", "recent"}:
        return 0.6
    return 0.36


def _edge(kind: str, source: str, target: str, energy: float) -> dict[str, Any]:
    return {
        "id": f"{kind}:{source}:{target}",
        "source": source,
        "target": target,
        "kind": kind,
        "energy": round(energy, 3),
        "active": True,
    }


def _grouped(
    projects: list[dict[str, Any]],
    keys_of,
) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for project in projects:
        for key in keys_of(project):
            text = str(key or "").strip()
            if not text:
                continue
            groups.setdefault(text.casefold(), []).append(str(project["id"]))
    return {
        key: list(dict.fromkeys(members))
        for key, members in groups.items()
        if len(members) >= 2
    }


def _project_tags(project: dict[str, Any]) -> list[str]:
    return [tag.casefold() for tag in _string_list(project.get("tags"))]


def _tag_is_broad(count: int, total: int) -> bool:
    if count > _BROAD_TAG_COUNT:
        return True
    return total >= 6 and count / max(total, 1) > 0.6


def _boost(left: dict[str, Any], right: dict[str, Any], base: float) -> float:
    extra = 0.0
    if float(left.get("recent_activity_score") or 0) >= 0.4:
        extra += 0.08
    if float(right.get("recent_activity_score") or 0) >= 0.4:
        extra += 0.08
    return round(min(1.0, base + extra), 3)


def _newest(tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not tasks:
        return None
    return max(tasks, key=lambda item: _epoch(item.get("created_at")))


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _clip(value: Any, limit: int = 240) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _epoch(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return 0.0
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return 0.0
