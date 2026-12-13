"""Master Chief of Staff orchestration above Argus.

Plans a directive against the live roster, prices it with Argus's batch
cost estimator, dispatches checklist batches, and writes executive briefs
into the Memory Brain. Gated agents stay in ``pending_approval``. When no
model key is configured, or the daily budget is already tight, planning
and briefs stay on the deterministic zero-cost path.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from openjarvis.core.types import Message, Role
from openjarvis.server.argus_runner import (
    ArgusRunner,
    _estimate_tokens,
    _provider_for,
    _scrub_secrets,
    estimate_cost,
    wait_for_batch,
)
from openjarvis.server.argus_store import (
    GATED_ACTUATOR_SLUGS,
    HIGH_STAKES_SLUGS,
    get_argus_store,
    start_of_utc_day,
)
from openjarvis.server.cos_store import CosStore, get_cos_store

logger = logging.getLogger(__name__)

CompleteFn = Callable[[str, list[Message], float], Awaitable[str]]

_ACTIVE_DIRECTIVES = {
    "planning",
    "awaiting_confirmation",
    "executing",
    "partial",
}
_GENERAL_CHECKLIST = (
    "The stated goal is still true",
    "Blockers are named with an owner",
    "The next action is concrete",
)
_INTENTS: tuple[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "seo",
        ("seo", "search", "organic"),
        ("seo", "search", "content", "growth"),
        (
            "Title and meta description are present and specific",
            "Primary heading matches the page topic",
            "Internal links and canonical URL are consistent",
        ),
    ),
    (
        "qa",
        ("qa", "quality", "regression", "broken"),
        ("qa", "quality", "test", "recon"),
        (
            "Primary user flow completes without an error",
            "Broken links and console errors are absent",
            "Mobile layout remains usable",
        ),
    ),
    (
        "compliance",
        ("compliance", "legal", "policy", "privacy", "disclosure"),
        ("compliance", "legal", "policy", "privacy", "warden"),
        (
            "Privacy notice is reachable",
            "Required disclosures are present",
            "Tracking consent is requested before non-essential cookies",
        ),
    ),
    (
        "security",
        ("security", "vulnerability", "sentinel"),
        ("security", "sentinel", "guardian", "warden", "threat"),
        (
            "Transport uses HTTPS",
            "Authentication and session boundaries are explicit",
            "Sensitive data is not exposed on public pages",
        ),
    ),
    (
        "analytics",
        ("analytics", "metrics", "telemetry"),
        ("analytics", "metric", "telemetry", "insight"),
        (
            "Analytics tag loads on the primary pages",
            "Key conversion events are named",
            "Spend and traffic totals reconcile",
        ),
    ),
    (
        "build",
        ("deploy", "build", "ship", "release", "dispatch", "forge"),
        ("forge", "build", "deploy", "dispatch", "release"),
        (
            "The change matches the requested scope",
            "Rollback steps are named",
            "A person still has to approve the release",
        ),
    ),
)


def model_is_configured(model: str) -> bool:
    """True when the process has a key for this model's cloud provider."""
    from openjarvis.server.cloud_router import _load_keys, get_provider

    keys = _load_keys()
    provider = get_provider(model or "")
    if provider == "anthropic":
        return bool(keys.get("ANTHROPIC_API_KEY"))
    if provider == "openai":
        return bool(keys.get("OPENAI_API_KEY"))
    if provider == "google":
        return bool(keys.get("GEMINI_API_KEY") or keys.get("GOOGLE_API_KEY"))
    if provider in {"openrouter", "minimax", "atlascloud"}:
        name = {
            "openrouter": "OPENROUTER_API_KEY",
            "minimax": "MINIMAX_API_KEY",
            "atlascloud": "ATLASCLOUD_API_KEY",
        }[provider]
        return bool(keys.get(name))
    return False


async def complete_cos_model(
    model: str,
    messages: list[Message],
    timeout: float,
) -> str:
    """One CoS completion through the shared cloud router."""
    from openjarvis.server.argus_runner import complete_model

    return await complete_model(model, messages, timeout)


class CosOrchestrator:
    """Plans, dispatches, and synthesizes work for the Argus roster."""

    def __init__(
        self,
        store: CosStore | None = None,
        argus: Any | None = None,
        runner: ArgusRunner | None = None,
        complete: CompleteFn | None = None,
    ) -> None:
        self.store = store if store is not None else get_cos_store()
        self.argus = argus if argus is not None else get_argus_store()
        self.runner = runner if runner is not None else ArgusRunner(self.argus)
        self._complete = complete

    def summary(self) -> dict[str, Any]:
        config = self.store.get_config()
        decisions = self.get_decisions()
        directives = self.store.list_directives(limit=100)
        active = sum(1 for item in directives if item["status"] in _ACTIVE_DIRECTIVES)
        return {
            "codename": config["codename"],
            "title": config["title"],
            "model": config["model"],
            "fallback_model": config["fallback_model"],
            "status": "ready",
            "daily_budget_usd": config["daily_budget_usd"],
            "today_spend_usd": self.store.spend_since(start_of_utc_day()),
            "brief_focus": config["brief_focus"],
            "active_directives": active,
            "latest_brief": self.store.latest_brief(),
            "pending_decisions": decisions["count"],
            "argus": self.argus.summary(),
            "roster": self._roster(),
        }

    def get_config(self) -> dict[str, Any]:
        return self.store.get_config()

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        return self.store.update_config(updates)

    def get_decisions(self) -> dict[str, Any]:
        """Approvals, unconfirmed directives, P0 findings, and budget stops."""
        items: list[dict[str, Any]] = []
        for task in self.argus.list_tasks(status="pending_approval", limit=100):
            agent = self.argus.get_agent(task["agent_id"]) or {}
            slug = str(agent.get("slug") or "agent")
            items.append(
                {
                    "kind": "approval",
                    "task_id": task["id"],
                    "agent_id": task["agent_id"],
                    "agent_codename": slug.upper(),
                    "agent_name": agent.get("name") or slug,
                    "project_id": task.get("project_id"),
                    "requires_approval": True,
                    "title": f"{slug.upper()} is waiting for approval",
                    "detail": "Gated Argus task. Master CoS will not approve it.",
                }
            )
        waiting = self.store.list_directives(
            status="awaiting_confirmation",
            limit=50,
        )
        for directive in waiting:
            items.append(
                {
                    "kind": "directive",
                    "directive_id": directive["id"],
                    "title": _clip(directive["directive"], 180),
                    "status": directive["status"],
                    "estimated_cost_usd": directive["estimated_cost_usd"],
                    "detail": "Delegation plan is waiting for the operator.",
                }
            )
        for finding in self.argus.list_findings(
            status="open",
            priority="P0",
            limit=50,
        ):
            items.append(
                {
                    "kind": "finding",
                    "finding_id": finding["id"],
                    "priority": "P0",
                    "title": finding["title"],
                    "detail": finding.get("summary") or "",
                    "project_id": finding.get("project_id"),
                    "agent_id": finding.get("agent_id"),
                }
            )
        day = start_of_utc_day()
        settings = self.argus.settings_map()
        spent = self.argus.spend_since(day)
        cap = float(settings.get("global_daily_budget_usd") or 0)
        if cap >= 0 and spent >= cap:
            items.append(
                {
                    "kind": "budget",
                    "scope": "global",
                    "title": "Global daily budget reached",
                    "detail": f"${spent:.4f} of ${cap:.4f}",
                }
            )
        for agent in self.argus.list_agents():
            agent_cap = float(agent.get("max_daily_spend_usd") or 0)
            agent_spent = self.argus.spend_since(day, agent["id"])
            if agent_spent >= agent_cap:
                slug = str(agent.get("slug") or "agent")
                items.append(
                    {
                        "kind": "budget",
                        "scope": "agent",
                        "agent_id": agent["id"],
                        "agent_codename": slug.upper(),
                        "title": f"{slug.upper()} daily cap reached",
                        "detail": f"${agent_spent:.4f} of ${agent_cap:.4f}",
                    }
                )
        return {"decisions": items, "count": len(items)}

    async def generate_brief(self, *, period: str = "on_demand") -> dict[str, Any]:
        snapshot = self._portfolio_snapshot()
        summary = _deterministic_brief(snapshot, self.store.get_config())
        narrative = await self._llm_text(
            "Write a short executive paragraph for this portfolio snapshot. "
            "Use only these facts. Do not invent organizations or people.\n\n" + summary
        )
        if narrative:
            body = _scrub_secrets(narrative.strip()) + "\n\n" + summary
            source = "model"
        else:
            body = "Structured locally with no model spend.\n\n" + summary
            source = "deterministic"
        priorities = snapshot["top_priorities"]
        decisions = self.get_decisions()["decisions"]
        title = f"Executive brief {datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
        saved_body = f"# {title}\n\n{body}\n"
        slug = f"cos/brief-{uuid.uuid4().hex}"
        path = self._write_brain(
            slug=slug,
            title=title,
            body=saved_body,
            tags=["cos", "brief", period],
        )
        brief = self.store.add_brief(
            title=title,
            period=period
            if period in {"daily", "on_demand", "mission"}
            else "on_demand",
            summary_markdown=saved_body,
            top_priorities=priorities,
            decisions_needed=decisions,
            agent_health=snapshot["agent_health"],
            metrics={**snapshot["metrics"], "source": source},
            brain_note_path=path,
        )
        return brief

    async def plan_directive(
        self,
        directive: str,
        *,
        auto_execute: bool = False,
    ) -> dict[str, Any]:
        text = _scrub_secrets(directive.strip())
        if not text:
            raise ValueError("directive is required")
        if len(text) > 4000:
            raise ValueError("directive is too long")
        plan, reasoning = self._deterministic_plan(text)
        note = await self._llm_text(
            "Review this delegation plan. Reply with one short paragraph "
            "of reasoning. Do not add agents or projects that are not "
            "already in the plan.\n\n" + reasoning
        )
        if note:
            reasoning = (
                reasoning + "\n\nModel note:\n" + _scrub_secrets(_clip(note, 1500))
            )
        elif plan:
            reasoning += "\n\nStructured locally with no model spend."
        estimated = round(
            sum(float(step.get("estimated_cost_usd") or 0) for step in plan),
            6,
        )
        runnable = [step for step in plan if int(step.get("task_count") or 0) > 0]
        if not runnable:
            status = "failed"
        else:
            status = "awaiting_confirmation"
        record = self.store.create_directive(
            directive=text,
            status=status,
            reasoning=reasoning,
            plan=plan,
            estimated_cost_usd=estimated,
        )
        if auto_execute and status == "awaiting_confirmation":
            return await self.execute_directive(record["id"])
        return self.directive_view(record)

    async def execute_directive(self, directive_id: str) -> dict[str, Any]:
        current = self.store.get_directive(directive_id)
        if current is None:
            raise KeyError(directive_id)
        if current["status"] == "executing":
            return self.directive_view(current)
        if current["status"] in {"completed", "cancelled"}:
            raise ValueError("directive is already finished")
        if current["status"] != "awaiting_confirmation":
            raise ValueError("directive is not waiting for confirmation")
        claimed = self.store.claim_for_execution(directive_id)
        if claimed is None:
            latest = self.store.get_directive(directive_id)
            if latest is None:
                raise KeyError(directive_id)
            return self.directive_view(latest)
        batches: list[dict[str, Any]] = []
        plan: list[dict[str, Any]] = []
        try:
            for step in claimed["plan"]:
                if int(step.get("task_count") or 0) <= 0:
                    plan.append(step)
                    continue
                try:
                    batch = self._launch_step(step)
                except ValueError:
                    plan.append(step)
                    continue
                updated = dict(step)
                updated["batch_id"] = batch["id"]
                plan.append(updated)
                batches.append(batch)
        except Exception:
            self.store.update_directive(
                directive_id,
                status="partial" if batches else "failed",
                reasoning=claimed["reasoning"] + "\n\nDispatch stopped.",
                plan=plan,
                batch_ids=[batch["id"] for batch in batches],
            )
            raise
        progress = [self._render_batch(batch) for batch in batches]
        status = _status_after_dispatch(progress)
        notes = [claimed["reasoning"], "", "Dispatch"]
        for batch in progress:
            notes.append(
                f"- batch {batch['id']} {batch['status']}: "
                f"{batch['task_count']} tasks, "
                f"{batch['approval_gated_count']} approval-gated, "
                f"actual ${float(batch.get('actual_cost_usd') or 0):.4f}."
            )
        if any(batch["counts"].get("pending_approval") for batch in progress):
            notes.append(
                "Gated tasks are parked for a person. Master CoS did not approve them."
            )
        actual = round(
            sum(float(batch.get("actual_cost_usd") or 0) for batch in batches),
            6,
        )
        saved = self.store.update_directive(
            directive_id,
            status=status,
            reasoning="\n".join(notes),
            plan=plan,
            batch_ids=[batch["id"] for batch in batches],
            actual_cost_usd=actual,
        )
        return self.directive_view(saved)

    async def synthesize_directive(self, directive_id: str) -> dict[str, Any]:
        current = self.store.get_directive(directive_id)
        if current is None:
            raise KeyError(directive_id)
        if current["status"] == "cancelled":
            raise ValueError("directive is cancelled")
        view = self.directive_view(current)
        batches = view.get("batches") or []
        report = _executive_report(current, batches, self._findings_for(batches))
        narrative = await self._llm_text(
            "Write a short executive report paragraph from these notes. "
            "Do not invent organizations, people, or approvals.\n\n" + report
        )
        if narrative:
            body = _scrub_secrets(narrative.strip()) + "\n\n" + report
        else:
            body = "Structured locally with no model spend.\n\n" + report
        title = "Executive report"
        path = self._write_brain(
            slug=f"cos/directive-{current['id']}",
            title=title,
            body=f"# {title}\n\n{body}\n",
            tags=["cos", "directive", "report"],
        )
        status = _status_after_synthesis(batches)
        actual = round(
            sum(float(batch.get("actual_cost_usd") or 0) for batch in batches),
            6,
        )
        saved = self.store.update_directive(
            directive_id,
            status=status,
            executive_summary=body,
            brain_note_path=path,
            actual_cost_usd=actual,
            completed_at=time.time() if status in {"completed", "failed"} else None,
        )
        self.store.add_brief(
            title=title,
            period="mission",
            summary_markdown=body,
            top_priorities=_report_priorities(batches),
            decisions_needed=[
                item
                for item in self.get_decisions()["decisions"]
                if item.get("kind") in {"approval", "budget"}
            ],
            agent_health=self._roster(),
            metrics={"actual_cost_usd": actual, "directive_id": directive_id},
            brain_note_path=path,
        )
        return self.directive_view(saved)

    def cancel_directive(self, directive_id: str) -> dict[str, Any]:
        current = self.store.get_directive(directive_id)
        if current is None:
            raise KeyError(directive_id)
        if current["status"] in {"completed", "cancelled"}:
            raise ValueError("directive is already finished")
        for batch_id in current.get("batch_ids") or []:
            self._cancel_child_batch(str(batch_id))
        saved = self.store.update_directive(
            directive_id,
            status="cancelled",
            completed_at=time.time(),
        )
        return self.directive_view(saved)

    def directive_view(self, record: dict[str, Any]) -> dict[str, Any]:
        rendered: list[dict[str, Any]] = []
        for batch_id in record.get("batch_ids") or []:
            batch = self.argus.get_batch(str(batch_id))
            if batch is None:
                continue
            rendered.append(self._render_batch(batch))
        view = dict(record)
        view["batches"] = rendered
        return view

    def _launch_step(self, step: dict[str, Any]) -> dict[str, Any]:
        """Dispatch one plan step through Argus's batch runner."""
        scope = _scope_payload(
            str(step.get("scope_mode") or "assigned"),
            list(step.get("project_ids") or []),
            list(step.get("categories") or []),
            list(step.get("tags") or []),
        )
        labels = [str(item) for item in (step.get("checklist_override") or [])]
        custom = [
            {"label": label, "category": "directive"} for label in labels if label
        ]
        batch = self.runner.launch_batch(
            agent_ids=[str(step["agent_id"])],
            scope=scope,
            name=f"CoS {step.get('agent_codename') or 'agent'}",
            custom_checklist=custom or None,
            background=True,
        )
        wait_for_batch(str(batch["id"]), timeout=60)
        fresh = self.argus.get_batch(str(batch["id"]))
        return fresh if fresh is not None else batch

    def _cancel_child_batch(self, batch_id: str) -> None:
        try:
            self.runner.cancel_batch(batch_id)
        except (KeyError, ValueError):
            pass
        for task in self.argus.list_tasks(batch_id=batch_id, limit=500):
            if task["status"] not in {"queued", "running", "pending_approval"}:
                continue
            try:
                self.runner.cancel(task["id"])
            except (KeyError, ValueError):
                continue

    def _render_batch(self, batch: dict[str, Any]) -> dict[str, Any]:
        tasks = self.argus.list_tasks(batch_id=batch["id"], limit=500)
        items: list[dict[str, Any]] = []
        for task in tasks:
            items.append(
                {
                    "task_id": task["id"],
                    "project_id": task.get("project_id"),
                    "status": task["status"],
                    "requires_approval": bool(task.get("requires_approval")),
                    "checklist_results": self.argus.list_checklist_results(task["id"]),
                }
            )
        return _batch_progress(
            batch,
            items,
            self.argus.checklist_summary(batch["id"]),
        )

    def _active_batch_count(self, agent_id: str) -> int:
        count = 0
        for batch in self.argus.list_batches(limit=100):
            if agent_id not in (batch.get("agent_ids") or []):
                continue
            pending = int(batch.get("pending_approval_tasks") or 0)
            if batch.get("status") in {"queued", "running"} or pending:
                count += 1
        return count

    def list_directives(self, *, limit: int = 50) -> list[dict[str, Any]]:
        return [
            self.directive_view(item)
            for item in self.store.list_directives(limit=limit)
        ]

    def get_directive(self, directive_id: str) -> dict[str, Any]:
        record = self.store.get_directive(directive_id)
        if record is None:
            raise KeyError(directive_id)
        return self.directive_view(record)

    def _deterministic_plan(self, directive: str) -> tuple[list[dict[str, Any]], str]:
        agents = list(self.argus.list_agents())
        projects = [
            project
            for project in self.argus.list_projects()
            if project.get("is_active", True)
        ]
        assignments = list(self.argus.list_assignments())
        intents = _intents_for(directive)
        ranked = sorted(
            intents,
            key=lambda item: _best_score(agents, item[2], item[0] == "build"),
            reverse=True,
        )
        used: set[str] = set()
        steps: list[dict[str, Any]] = []
        lines = [
            "Thinking",
            f"- Directive: {_clip(directive, 240)}",
            "- Intents: " + (", ".join(item[0] for item in ranked) or "none"),
        ]
        for name, _cues, needles, checklist in ranked:
            allow_gated = name == "build"
            picked = _pick_agent(agents, needles, used, allow_gated=allow_gated)
            if picked is None:
                lines.append(f"- {name}: no enabled agent is available.")
                continue
            agent, score, fallback = picked
            used.add(agent["id"])
            scope_mode, project_ids, categories, tags = _resolve_scope(
                directive,
                projects,
                agent,
                assignments,
            )
            estimate = self.runner.estimate_batch(
                [agent["id"]],
                _scope_payload(scope_mode, project_ids, categories, tags),
            )
            if fallback or score <= 0:
                rationale = (
                    f"No specialist matched {name}. Delegated to "
                    f"{agent.get('name') or agent['slug']} ({agent['slug']}) "
                    "as an enabled agent."
                )
            else:
                rationale = (
                    f"Matched {name} to {agent.get('name') or agent['slug']} "
                    f"({agent['slug']}) from the live roster."
                )
            rationale += (
                f" Scope {scope_mode} covers {estimate['task_count']} projects, "
                f"{estimate['approval_gated_count']} approval-gated, "
                f"estimated ${estimate['estimated_cost_usd']:.4f}."
            )
            if agent.get("requires_approval"):
                rationale += " This agent stays parked for a person."
            step = {
                "step_index": len(steps),
                "agent_id": agent["id"],
                "agent_codename": str(agent.get("slug") or "agent").upper(),
                "scope_mode": scope_mode,
                "project_ids": project_ids,
                "categories": categories,
                "tags": tags,
                "checklist_override": list(checklist),
                "rationale": rationale,
                "estimated_cost_usd": estimate["estimated_cost_usd"],
                "task_count": estimate["task_count"],
                "approval_gated_count": estimate["approval_gated_count"],
            }
            steps.append(step)
            lines.append(
                f"- Step {step['step_index'] + 1} {step['agent_codename']}: {rationale}"
            )
        total = sum(float(step["estimated_cost_usd"]) for step in steps)
        gated = sum(int(step["approval_gated_count"]) for step in steps)
        tasks = sum(int(step["task_count"]) for step in steps)
        lines.append(
            f"- Total before dispatch: {tasks} tasks, {gated} approval-gated, "
            f"${total:.4f}. Gated steps are not auto-approved."
        )
        return steps, "\n".join(lines)

    def _roster(self) -> list[dict[str, Any]]:
        counts = self._open_finding_counts()
        roster: list[dict[str, Any]] = []
        for agent in self.argus.list_agents():
            bucket = counts.get(agent["id"], {"P0": 0, "P1": 0, "P2": 0})
            slug = str(agent.get("slug") or "agent")
            roster.append(
                {
                    "id": agent["id"],
                    "codename": slug.upper(),
                    "name": agent.get("name") or slug,
                    "role": agent.get("role") or "",
                    "tier": _tier(agent),
                    "status": agent.get("status") or "idle",
                    "is_enabled": bool(agent.get("is_enabled", True)),
                    "requires_approval": bool(agent.get("requires_approval")),
                    "active_batches": self._active_batch_count(agent["id"]),
                    "open_p0": bucket["P0"],
                    "open_p1": bucket["P1"],
                    "open_p2": bucket["P2"],
                }
            )
        roster.sort(
            key=lambda item: (
                {"review": 0, "monitor": 1, "actuator": 2}[item["tier"]],
                item["codename"],
            )
        )
        return roster

    def _open_finding_counts(self) -> dict[str, dict[str, int]]:
        counts: dict[str, dict[str, int]] = {}
        for finding in self.argus.list_findings(status="open", limit=500):
            agent_id = str(finding.get("agent_id") or "")
            bucket = counts.setdefault(agent_id, {"P0": 0, "P1": 0, "P2": 0})
            priority = str(finding.get("priority") or "")
            if priority in bucket:
                bucket[priority] += 1
        return counts

    def _portfolio_snapshot(self) -> dict[str, Any]:
        argus_summary = self.argus.summary()
        findings = self.argus.list_findings(status="open", limit=200)
        projects = {item["id"]: item for item in self.argus.list_projects()}
        rank = {"P0": 0, "P1": 1, "P2": 2}
        ordered = sorted(
            findings,
            key=lambda item: (
                rank.get(str(item.get("priority")), 9),
                item.get("title") or "",
            ),
        )
        priorities = []
        for index, finding in enumerate(ordered[:8], start=1):
            project = projects.get(finding.get("project_id"))
            priorities.append(
                {
                    "rank": index,
                    "priority": finding.get("priority"),
                    "title": finding.get("title"),
                    "summary": finding.get("summary") or "",
                    "project_id": finding.get("project_id"),
                    "project_name": (project or {}).get("name") or "",
                    "agent_id": finding.get("agent_id"),
                }
            )
        by_category: dict[str, int] = {}
        for finding in findings:
            project = projects.get(finding.get("project_id"))
            category = str((project or {}).get("category") or "unspecified")
            by_category[category] = by_category.get(category, 0) + 1
        patterns = [
            {"category": category, "open_findings": count}
            for category, count in sorted(
                by_category.items(), key=lambda item: -item[1]
            )
        ]
        checklist = {"pass": 0, "warn": 0, "fail": 0, "pending": 0}
        for batch in self.argus.list_batches(limit=50):
            summary = self.argus.checklist_summary(batch["id"])
            for key in checklist:
                checklist[key] += int(summary.get(key) or 0)
        graded = checklist["pass"] + checklist["warn"] + checklist["fail"]
        open_findings = argus_summary.get("open_findings") or {}
        metrics = {
            "active_ventures": argus_summary.get("active_ventures") or 0,
            "open_p0": int(open_findings.get("P0") or 0),
            "open_p1": int(open_findings.get("P1") or 0),
            "open_p2": int(open_findings.get("P2") or 0),
            "checklist_pass": checklist["pass"],
            "checklist_warn": checklist["warn"],
            "checklist_fail": checklist["fail"],
            "checklist_pass_rate": (checklist["pass"] / graded) if graded else 0,
            "spend_usd": float(argus_summary.get("today_spend_usd") or 0),
            "budget_usd": float(argus_summary.get("global_daily_budget_usd") or 0),
            "cross_project_patterns": patterns,
            "memory_titles": self._memory_titles(),
        }
        return {
            "top_priorities": priorities,
            "agent_health": self._roster(),
            "metrics": metrics,
            "autonomy_enabled": bool(argus_summary.get("autonomy_enabled")),
        }

    def _memory_titles(self) -> list[str]:
        try:
            from openjarvis.server.brain_store import get_brain_store

            hits = get_brain_store().recall(
                query="priorities decisions findings",
                limit=4,
            )
        except Exception:
            logger.debug("CoS brain recall skipped", exc_info=True)
            return []
        titles: list[str] = []
        for hit in hits:
            title = str(hit.get("title") or "").strip()
            if title and title not in titles:
                titles.append(title)
        return titles[:4]

    def _findings_for(self, batches: list[dict[str, Any]]) -> list[dict[str, Any]]:
        task_ids = {
            item.get("task_id")
            for batch in batches
            for item in batch.get("items") or []
            if item.get("task_id")
        }
        if not task_ids:
            return []
        return [
            finding
            for finding in self.argus.list_findings(limit=300)
            if finding.get("task_id") in task_ids
        ]

    def _budget_allows(self) -> bool:
        config = self.store.get_config()
        day = start_of_utc_day()
        spent = self.store.spend_since(day)
        cap = float(config.get("daily_budget_usd") or 0)
        if spent >= cap or (cap - spent) < 0.01:
            return False
        settings = self.argus.settings_map()
        global_cap = float(settings.get("global_daily_budget_usd") or 0)
        global_spent = self.argus.spend_since(day)
        if global_spent >= global_cap or (global_cap - global_spent) < 0.01:
            return False
        return True

    async def _llm_text(self, user: str) -> str | None:
        if not self._budget_allows():
            return None
        config = self.store.get_config()
        models = [config["model"], config["fallback_model"]]
        if self._complete is None:
            models = [model for model in models if model and model_is_configured(model)]
        if not models:
            return None
        messages = [
            Message(role=Role.SYSTEM, content=config["system_prompt"] or ""),
            Message(role=Role.USER, content=user),
        ]
        for model in models:
            if not model:
                continue
            try:
                if self._complete is not None:
                    text = await self._complete(model, messages, 60)
                else:
                    text = await complete_cos_model(model, messages, 60)
            except Exception:
                logger.info("CoS model %s failed", model, exc_info=True)
                continue
            self._record_llm_spend(model, messages, text)
            return text
        return None

    def _record_llm_spend(
        self,
        model: str,
        messages: list[Message],
        text: str,
    ) -> None:
        prompt = "\n".join(message.content or "" for message in messages)
        input_tokens = _estimate_tokens(prompt)
        output_tokens = _estimate_tokens(text or "")
        cost = estimate_cost(model, _provider_for(model), input_tokens, output_tokens)
        self.store.add_spend(model=model, cost_usd=cost)
        self.argus.add_spend(
            agent_id="MASTER_COS",
            task_id=None,
            model=model,
            provider=_provider_for(model),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
        )

    def _write_brain(
        self,
        *,
        slug: str,
        title: str,
        body: str,
        tags: list[str],
    ) -> str:
        from openjarvis.server.brain_store import get_brain_store

        brain = get_brain_store()
        try:
            existing = brain.get_note(slug)
            if existing is None:
                brain.create_note(
                    title=title,
                    body=body,
                    type="note",
                    folder="cos",
                    tags=tags,
                    source="manual",
                    slug=slug,
                )
            else:
                brain.update_note(
                    slug,
                    {"title": title, "body": body, "tags": tags},
                )
        except Exception:
            logger.debug("CoS brain write skipped", exc_info=True)
            return ""
        return str(brain.vault.joinpath(*slug.split("/")).with_suffix(".md"))


def _deterministic_brief(snapshot: dict[str, Any], config: dict[str, Any]) -> str:
    metrics = snapshot["metrics"]
    lines = [
        f"Focus: {config.get('brief_focus') or 'Portfolio health.'}",
        "",
        "## Top priorities",
    ]
    priorities = snapshot["top_priorities"]
    if priorities:
        for item in priorities:
            project = item.get("project_name") or "portfolio"
            lines.append(
                f"- {item['rank']}. [{item['priority']}] {item['title']} ({project})"
            )
    else:
        lines.append("- No open findings.")
    lines.extend(["", "## Cross-project patterns"])
    patterns = metrics.get("cross_project_patterns") or []
    if patterns:
        for pattern in patterns:
            lines.append(
                f"- {pattern['category']}: {pattern['open_findings']} open findings"
            )
    else:
        lines.append("- No open findings to group.")
    lines.extend(
        [
            "",
            "## Checklist health",
            (
                f"- pass {metrics['checklist_pass']}, "
                f"warn {metrics['checklist_warn']}, "
                f"fail {metrics['checklist_fail']}"
            ),
            "",
            "## Spend vs budget",
            f"- ${metrics['spend_usd']:.2f} of ${metrics['budget_usd']:.2f} today",
            "",
            "## Agent health",
        ]
    )
    for agent in snapshot["agent_health"]:
        lines.append(
            f"- {agent['codename']} ({agent['tier']}) {agent['status']}: "
            f"P0 {agent['open_p0']}, P1 {agent['open_p1']}, "
            f"active batches {agent['active_batches']}"
        )
    titles = metrics.get("memory_titles") or []
    if titles:
        lines.extend(["", "## Memory Brain"])
        for title in titles:
            lines.append(f"- {title}")
    if not snapshot.get("autonomy_enabled"):
        lines.extend(["", "Scheduled Argus ticks stay idle until autonomy is on."])
    return "\n".join(lines)


def _executive_report(
    directive: dict[str, Any],
    batches: list[dict[str, Any]],
    findings: list[dict[str, Any]],
) -> str:
    lines = [
        f"Directive: {directive.get('directive') or ''}",
        "",
        "## Batches",
    ]
    passes = warns = fails = 0
    for batch in batches:
        summary = batch.get("checklist_summary") or {}
        passes += int(summary.get("pass") or 0)
        warns += int(summary.get("warn") or 0)
        fails += int(summary.get("fail") or 0)
        lines.append(
            f"- {batch.get('id')} {batch.get('status')}: "
            f"{batch.get('task_count')} tasks, "
            f"{batch.get('approval_gated_count')} approval-gated"
        )
        for item in batch.get("items") or []:
            if (
                item.get("requires_approval")
                and item.get("status") == "pending_approval"
            ):
                lines.append(
                    f"  - {item.get('task_id')} parked for approval "
                    "(Master CoS did not approve it)."
                )
            for result in item.get("checklist_results") or []:
                label = result.get("label") or result.get("item")
                state = result.get("status") or result.get("result")
                lines.append(f"  - {state}: {label}")
    lines.extend(
        [
            "",
            f"Checklist totals: pass {passes}, warn {warns}, fail {fails}.",
            "",
            "## Findings",
        ]
    )
    if findings:
        for finding in findings:
            lines.append(
                f"- [{finding.get('priority')}] {finding.get('title')}: "
                f"{finding.get('summary') or ''}"
            )
    else:
        lines.append("- No findings were recorded for these batches.")
    lines.extend(["", "## Thinking", directive.get("reasoning") or ""])
    return _scrub_secrets("\n".join(lines))


def _report_priorities(batches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    priorities: list[dict[str, Any]] = []
    for batch in batches:
        for item in batch.get("items") or []:
            for result in item.get("checklist_results") or []:
                state = result.get("status") or result.get("result")
                if state != "fail":
                    continue
                priorities.append(
                    {
                        "priority": "P1",
                        "title": result.get("label")
                        or result.get("item")
                        or "Checklist failure",
                        "task_id": item.get("task_id"),
                    }
                )
    return priorities[:8]


def _batch_progress(
    batch: dict[str, Any],
    items: list[dict[str, Any]],
    checklist_summary: dict[str, int],
) -> dict[str, Any]:
    counts = {
        "completed": 0,
        "pending_approval": 0,
        "failed": 0,
        "running": 0,
        "cancelled": 0,
        "skipped": 0,
    }
    for item in items:
        status = str(item.get("status") or "queued")
        if status in {"queued", "running"}:
            counts["running"] += 1
        elif status in counts:
            counts[status] += 1
    total = int(batch.get("total_tasks") or 0) or len(items) or 1
    done = (
        counts["completed"] + counts["failed"] + counts["cancelled"] + counts["skipped"]
    )
    scope = batch.get("scope") or {}
    agent_ids = batch.get("agent_ids") or []
    gated = counts["pending_approval"]
    return {
        "id": batch.get("id"),
        "agent_id": agent_ids[0] if agent_ids else "",
        "status": batch.get("status"),
        "scope_mode": scope.get("mode") if isinstance(scope, dict) else "",
        "task_count": int(batch.get("total_tasks") or len(items)),
        "approval_gated_count": gated,
        "estimated_cost_usd": batch.get("estimated_cost_usd") or 0,
        "actual_cost_usd": batch.get("actual_cost_usd") or 0,
        "checklist_summary": checklist_summary,
        "thinking": batch.get("error") or "",
        "progress": done / total,
        "counts": counts,
        "items": items,
    }


def _status_after_dispatch(batches: list[dict[str, Any]]) -> str:
    if not batches:
        return "failed"
    statuses = [str(batch.get("status") or "") for batch in batches]
    completed = sum(
        int((batch.get("counts") or {}).get("completed") or 0) for batch in batches
    )
    if (
        all(status in {"stopped_budget", "failed"} for status in statuses)
        and completed == 0
    ):
        return "failed"
    if any(status in {"stopped_budget", "failed", "partial"} for status in statuses):
        return "partial"
    return "executing"


def _status_after_synthesis(batches: list[dict[str, Any]]) -> str:
    if not batches:
        return "failed"
    open_task = False
    any_success = False
    any_problem = False
    for batch in batches:
        status = str(batch.get("status") or "")
        if status in {"stopped_budget", "failed", "partial", "cancelled"}:
            any_problem = True
        if status == "completed":
            any_success = True
        for item in batch.get("items") or []:
            task_status = str(item.get("status") or "")
            if task_status in {"queued", "running", "pending_approval"}:
                open_task = True
            if task_status == "completed":
                any_success = True
            if task_status in {"failed", "cancelled", "skipped"}:
                any_problem = True
    if open_task or (any_problem and any_success):
        return "partial"
    if any_problem:
        return "failed"
    return "completed"


def _intents_for(
    directive: str,
) -> list[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]]]:
    found = [
        intent
        for intent in _INTENTS
        if any(_contains_term(directive, cue) for cue in intent[1])
    ]
    if found:
        return found
    return [("general", (), ("monitor", "recon", "review"), _GENERAL_CHECKLIST)]


def _agent_text(agent: dict[str, Any]) -> str:
    metadata = agent.get("metadata") or {}
    parts = [
        agent.get("slug"),
        agent.get("name"),
        agent.get("role"),
        agent.get("domain"),
        agent.get("notes"),
        metadata.get("tier") if isinstance(metadata, dict) else "",
        metadata.get("capabilities") if isinstance(metadata, dict) else "",
    ]
    return " ".join(str(part) for part in parts if part).lower()


def _score(agent: dict[str, Any], needles: tuple[str, ...]) -> int:
    text = _agent_text(agent)
    tokens = set(re.findall(r"[a-z0-9]+", text))
    score = 0
    for needle in needles:
        if needle in tokens or needle in text:
            score += 2
    return score


def _is_gated(agent: dict[str, Any]) -> bool:
    slug = str(agent.get("slug") or "").lower()
    return bool(agent.get("requires_approval")) or slug in GATED_ACTUATOR_SLUGS


def _best_score(
    agents: list[dict[str, Any]],
    needles: tuple[str, ...],
    allow_gated: bool,
) -> int:
    best = 0
    for agent in agents:
        if not agent.get("is_enabled", True):
            continue
        if _is_gated(agent) and not allow_gated:
            continue
        best = max(best, _score(agent, needles))
    return best


def _pick_agent(
    agents: list[dict[str, Any]],
    needles: tuple[str, ...],
    used: set[str],
    *,
    allow_gated: bool,
) -> tuple[dict[str, Any], int, bool] | None:
    ranked: list[tuple[int, dict[str, Any]]] = []
    for agent in agents:
        if not agent.get("is_enabled", True):
            continue
        if _is_gated(agent) and not allow_gated:
            continue
        ranked.append((_score(agent, needles), agent))
    ranked.sort(key=lambda item: (-item[0], str(item[1].get("slug") or "")))
    for score, agent in ranked:
        if agent["id"] not in used and score > 0:
            return agent, score, False
    for score, agent in ranked:
        if agent["id"] not in used:
            return agent, score, True
    if ranked:
        agent = ranked[0][1]
        return agent, ranked[0][0], True
    return None


def _resolve_scope(
    directive: str,
    projects: list[dict[str, Any]],
    agent: dict[str, Any],
    assignments: list[dict[str, Any]],
) -> tuple[str, list[str], list[str], list[str]]:
    selected: list[str] = []
    categories: list[str] = []
    tags: list[str] = []
    for project in projects:
        name = str(project.get("name") or "")
        if name and _contains_term(directive, name):
            selected.append(project["id"])
        category = str(project.get("category") or "")
        if (
            category
            and _contains_term(directive, category)
            and category not in categories
        ):
            categories.append(category)
        for tag in project.get("tags") or []:
            label = str(tag)
            if label and _contains_term(directive, label) and label not in tags:
                tags.append(label)
    if selected:
        return "selected", selected, [], []
    if categories or tags:
        ids = []
        for project in projects:
            category = str(project.get("category") or "")
            project_tags = [str(tag) for tag in (project.get("tags") or [])]
            if category in categories or any(tag in tags for tag in project_tags):
                ids.append(project["id"])
        return "filter", ids, categories, tags
    broad = bool(
        re.search(r"\b(all|every|portfolio|across)\b", directive.lower())
        or ("recently" in directive.lower() and "launched" in directive.lower())
    )
    if broad:
        return "all_active", [project["id"] for project in projects], [], []
    active = {project["id"] for project in projects}
    assigned = [
        item["project_id"]
        for item in assignments
        if item.get("agent_id") == agent["id"]
        and item.get("is_active", True)
        and item.get("project_id") in active
    ]
    return "assigned", assigned, [], []


def _scope_payload(
    mode: str,
    project_ids: list[str],
    categories: list[str],
    tags: list[str],
) -> dict[str, Any]:
    return {
        "mode": mode or "assigned",
        "project_ids": list(project_ids) if mode == "selected" else [],
        "categories": list(categories) if mode == "filter" else [],
        "tags": list(tags) if mode == "filter" else [],
    }


def _contains_term(text: str, term: str) -> bool:
    cleaned = " ".join(term.strip().lower().split())
    if len(cleaned) < 2:
        return False
    pattern = rf"(?<![a-z0-9]){re.escape(cleaned)}(?![a-z0-9])"
    return re.search(pattern, text.lower()) is not None


def _tier(agent: dict[str, Any]) -> str:
    slug = str(agent.get("slug") or "").lower()
    if _is_gated(agent):
        return "actuator"
    if slug in HIGH_STAKES_SLUGS:
        return "review"
    return "monitor"


def _clip(text: str, limit: int) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"
