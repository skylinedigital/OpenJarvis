"""Execute Argus tasks with provider fallback, spend caps, and a scheduler.

Scheduled ticks honor the ``autonomy_enabled`` kill switch. An operator
"Run now" still runs, or parks the task in ``pending_approval`` when the
agent is human-gated. A primary provider failure is retried once on the
agent's fallback model.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from openjarvis.core.types import Message, Role
from openjarvis.server.argus_store import (
    FALLBACK_MODEL,
    ArgusStore,
    get_argus_store,
    normalize_checklist,
    normalize_scope,
    start_of_utc_day,
)

logger = logging.getLogger(__name__)

CompleteFn = Callable[[str, list[Message], float], Awaitable[str]]

# USD per 1M tokens. These are routing estimates for the default models,
# not invoices. Unknown models fall back to a provider-level estimate.
_MODEL_PRICE_PER_1M: dict[str, tuple[float, float]] = {
    "claude-sonnet-4-6": (3.0, 15.0),
    "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.60),
    "gemini-3.1-flash-lite": (0.10, 0.40),
    "openrouter/auto": (0.50, 2.0),
}
_PROVIDER_PRICE_PER_1M: dict[str, tuple[float, float]] = {
    "anthropic": (3.0, 15.0),
    "openai": (2.5, 10.0),
    "google": (0.15, 0.60),
    "openrouter": (0.50, 2.0),
}

_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_MARKDOWN_FINDING = re.compile(
    r"(?im)^[ \t]*(?:[-*][ \t]*)?(?:#{1,6}[ \t]*)?"
    r"(?:"
    r"\[(?P<p1>P[012])\]"
    r"|\((?P<p2>P[012])\)"
    r"|\*\*(?P<p3>P[012])\*\*:?"
    r"|\*\*(?P<p4>P[012]):\*\*"
    r"|(?P<p5>P[012])[ \t]*[:\-—]"
    r")"
    r"[ \t]*[:\-—]?[ \t]*"
    r"(?P<title>.+?)"
    r"[ \t]*$"
)
_DEFAULT_MAX_TASKS = 50
_MAX_TASKS_CAP = 200
_DEFAULT_CONCURRENCY = 2
_MAX_CONCURRENCY = 4
_ESTIMATE_INPUT_TOKENS = 900
_ESTIMATE_OUTPUT_TOKENS = 700
_PROTOCOL_INSTRUCTIONS = (
    "Work through four phases in order: plan, checklist, verify, then synthesize. "
    "Return one JSON object with these keys and no surrounding prose:\n"
    "thinking_steps: array of {phase, title, reasoning, status}. "
    "phase is plan, checklist, verify, or synthesize. "
    "status is completed, warn, failed, or skipped.\n"
    "checklist_results: array of {item_id, label, status, evidence, recommendation} "
    "covering every checklist item. status is pass, warn, fail, or pending.\n"
    "summary: a short executive synthesis.\n"
    "findings: array of {priority, title, summary, recommendation}. "
    "priority is P0, P1, or P2.\n"
    "If you cannot return JSON, list each finding on its own line starting with "
    "[P0], (P0), **P0**, or P0:."
)
_SECRET_RE = re.compile(r"(?i)(key=|bearer\s+|api[_-]?key[=:]\s*)([^\s&\"']+)")


def _checklist(category: str, prefix: str, labels: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "id": f"{prefix}-{index + 1}",
            "label": label,
            "category": category,
            "required": True,
        }
        for index, label in enumerate(labels)
    ]


# Role defaults only. Real agent prompts and venture lists stay out of the repo.
CHECKLIST_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "security",
        "label": "Security / Compliance",
        "keywords": (
            "security",
            "compliance",
            "sentinel",
            "warden",
            "guardian",
            "red-team",
            "blue-team",
            "audit",
        ),
        "items": _checklist(
            "security",
            "sec",
            [
                "Access control matches the stated policy",
                "Secrets are not exposed in the review output",
                "Transport and authentication expectations were checked",
                "Data retention matches the stated policy",
                "An audit trail exists for the sensitive action",
            ],
        ),
    },
    {
        "id": "qa",
        "label": "QA / Performance",
        "keywords": ("qa", "quality", "performance", "latency", "regression"),
        "items": _checklist(
            "qa",
            "qa",
            [
                "Critical user paths respond",
                "Error states are handled",
                "Latency is within the stated budget",
                "Recent changes have no obvious regression",
            ],
        ),
    },
    {
        "id": "seo",
        "label": "SEO / Content",
        "keywords": ("seo", "content", "copy", "editorial"),
        "items": _checklist(
            "seo",
            "seo",
            [
                "Titles and descriptions are present",
                "Headings are structured",
                "Links in the review resolve",
                "Content matches the stated offer",
            ],
        ),
    },
    {
        "id": "analytics",
        "label": "Analytics",
        "keywords": ("analytics", "metric", "telemetry", "dashboard"),
        "items": _checklist(
            "analytics",
            "an",
            [
                "Key events are defined",
                "The conversion definition is consistent",
                "The dashboard matches the source of truth",
                "Anomalies versus the last period are explained",
            ],
        ),
    },
    {
        "id": "market",
        "label": "Market Intel",
        "keywords": ("market", "intel", "recon", "competitor", "research"),
        "items": _checklist(
            "market",
            "mkt",
            [
                "Material competitor changes are noted",
                "Positioning is still differentiated",
                "Pricing signals are current",
                "Audience assumptions still hold",
            ],
        ),
    },
    {
        "id": "finance",
        "label": "Finance",
        "keywords": ("finance", "billing", "revenue", "forecast"),
        "items": _checklist(
            "finance",
            "fin",
            [
                "Spend is within the plan",
                "Unit economics are stated",
                "Anomalies versus the last period are flagged",
                "Forecast assumptions are explicit",
            ],
        ),
    },
    {
        "id": "strategy",
        "label": "Strategy",
        "keywords": ("strategy", "roadmap", "planner"),
        "items": _checklist(
            "strategy",
            "str",
            [
                "The goal for the period is stated",
                "Current work maps to that goal",
                "Risks are named",
                "The next decision is explicit",
            ],
        ),
    },
    {
        "id": "ops",
        "label": "Ops",
        "keywords": ("ops", "operations", "reliability", "runbook", "infra"),
        "items": _checklist(
            "ops",
            "ops",
            [
                "Owners are named",
                "A runbook exists for the failure mode",
                "Dependencies are healthy",
                "Follow-ups have an owner",
            ],
        ),
    },
    {
        "id": "general",
        "label": "General monitor",
        "keywords": (),
        "items": _checklist(
            "general",
            "gen",
            [
                "The venture status is current",
                "Open findings were reviewed",
                "New risks are prioritized",
                "The recommended next step is concrete",
            ],
        ),
    },
]


class BudgetExceeded(RuntimeError):
    """Raised when an agent or the portfolio is already at its daily cap."""


class ArgusRunner:
    """Run one Argus task, or decide that it must wait for a person."""

    def __init__(
        self,
        store: ArgusStore | None = None,
        complete: CompleteFn | None = None,
    ) -> None:
        self._store = store
        self._complete = complete

    @property
    def store(self) -> ArgusStore:
        return self._store if self._store is not None else get_argus_store()

    async def manual_run(
        self,
        agent_id: str,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        """Operator-triggered run. Works while autonomy is off.

        Gated agents are parked in ``pending_approval`` instead of calling
        a model. Spend caps are checked before a task is created.
        """
        store = self.store
        agent = store.get_agent(agent_id)
        if agent is None:
            raise KeyError(agent_id)
        project = (
            store.get_project(project_id)
            if project_id
            else store.top_project_for_agent(agent["id"])
        )
        if project is None:
            raise ValueError("no venture is assigned to this agent")
        reason = self.budget_block_reason(agent)
        if reason:
            raise BudgetExceeded(reason)
        prompt = self.build_prompt(agent, project)
        status = "pending_approval" if agent["requires_approval"] else "queued"
        task = store.create_task(
            agent_id=agent["id"],
            project_id=project["id"],
            prompt=prompt,
            status=status,
            requires_approval=bool(agent["requires_approval"]),
        )
        if status == "pending_approval":
            return task
        return await self.execute_task(task["id"])

    async def approve(self, task_id: str) -> dict[str, Any]:
        """Execute a task that was waiting for a person."""
        store = self.store
        task = store.get_task(task_id)
        if task is None:
            raise KeyError(task_id)
        if task["status"] != "pending_approval":
            raise ValueError("task is not waiting for approval")
        agent = store.get_agent(task["agent_id"])
        if agent is None:
            raise KeyError(task["agent_id"])
        reason = self.budget_block_reason(agent)
        if reason:
            raise BudgetExceeded(reason)
        store.update_task(task_id, status="queued")
        return await self.execute_task(task_id)

    def cancel(self, task_id: str) -> dict[str, Any]:
        store = self.store
        task = store.get_task(task_id)
        if task is None:
            raise KeyError(task_id)
        if task["status"] in {"completed", "failed", "cancelled"}:
            raise ValueError("task is already finished")
        return store.update_task(
            task_id,
            status="cancelled",
            completed_at=time.time(),
        )

    async def execute_task(self, task_id: str) -> dict[str, Any]:
        """Run a queued task. Pending, cancelled, and finished tasks are kept."""
        store = self.store
        task = store.get_task(task_id)
        if task is None:
            raise KeyError(task_id)
        if task["status"] != "queued":
            return task
        agent = store.get_agent(task["agent_id"])
        if agent is None:
            raise KeyError(task["agent_id"])
        reason = self.budget_block_reason(agent)
        if reason:
            return store.update_task(
                task_id,
                status="failed",
                error_text=reason,
                completed_at=time.time(),
            )
        project = (
            store.get_project(task["project_id"]) if task.get("project_id") else None
        )
        settings = store.settings_map()
        timeout = max(1, int(settings.get("task_timeout_minutes") or 15)) * 60
        system = (
            agent["system_prompt"]
            or "You are an Argus portfolio operator. Report concrete findings."
        )
        messages = [
            Message(
                role=Role.SYSTEM,
                content=system.rstrip()
                + "\n\nReturn the JSON object requested in the user message.",
            ),
            Message(role=Role.USER, content=task["prompt"]),
        ]
        messages = self._with_brain_memory(messages, agent, project, task)
        started = time.time()
        store.update_task(task_id, status="running", started_at=started)
        primary = agent["primary_model"] or "gemini-3.1-flash-lite"
        fallback = agent["fallback_model"] or FALLBACK_MODEL
        try:
            result = await self.complete_with_fallback(
                primary,
                fallback,
                messages,
                timeout,
            )
        except Exception as exc:
            store.record_agent_run(agent["id"], success=False)
            current = store.get_task(task_id)
            if current and current["status"] == "cancelled":
                return current
            return store.update_task(
                task_id,
                status="failed",
                error_text=_safe_error(exc),
                completed_at=time.time(),
            )
        output = result["text"][:100_000]
        input_tokens = _estimate_tokens(_message_text(messages))
        output_tokens = _estimate_tokens(output)
        cost = estimate_cost(
            result["model"],
            result["provider"],
            input_tokens,
            output_tokens,
        )
        current = store.get_task(task_id)
        if current and current["status"] == "cancelled":
            return current
        finished = store.update_task(
            task_id,
            status="completed",
            model_used=result["model"],
            provider_used=result["provider"],
            fallback_used=result["fallback_used"],
            output_text=output,
            error_text="",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=cost,
            completed_at=time.time(),
        )
        store.add_spend(
            agent_id=agent["id"],
            task_id=task_id,
            model=result["model"],
            provider=result["provider"],
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
        )
        custom = _batch_checklist(store, task.get("batch_id"))
        checklist = resolve_checklist(agent, custom)
        protocol = parse_run_output(output, checklist)
        elapsed_ms = max(0, int((time.time() - started) * 1000))
        if protocol["thinking_steps"]:
            protocol["thinking_steps"][-1]["duration_ms"] = elapsed_ms
        project_id = project["id"] if project else task.get("project_id")
        findings = protocol["findings"]
        for finding in findings:
            store.add_finding(
                agent_id=agent["id"],
                project_id=project_id,
                task_id=task_id,
                priority=finding["priority"],
                title=finding["title"],
                summary=finding["summary"],
            )
        store.replace_task_trace(
            task_id,
            batch_id=task.get("batch_id"),
            steps=protocol["thinking_steps"],
            checklist=protocol["checklist_results"],
            thinking_summary=protocol["summary"],
        )
        if task.get("batch_id"):
            try:
                store.recount_batch(task["batch_id"])
            except KeyError:
                logger.debug("Argus batch %s disappeared", task.get("batch_id"))
        self._remember_in_brain(
            agent,
            project,
            finished,
            output,
            findings,
            summary=protocol["summary"],
            checklist=protocol["checklist_results"],
        )
        store.record_agent_run(agent["id"], success=True)
        finished["thinking_summary"] = protocol["summary"]
        return finished

    def _with_brain_memory(
        self,
        messages: list[Message],
        agent: dict[str, Any],
        project: dict[str, Any] | None,
        task: dict[str, Any],
    ) -> list[Message]:
        """Inject a short ``<brain_memory>`` block when the vault has a hit."""
        try:
            from openjarvis.server.brain_store import (
                format_brain_memory,
                get_brain_store,
            )

            brain = get_brain_store()
            if not brain.get_settings().get("auto_recall_argus", True):
                return messages
            project_name = str(project.get("name") or "") if project else ""
            agent_name = str(agent.get("name") or "")
            query = f"{project_name} {agent_name} {task.get('prompt') or ''}"
            hits = brain.recall(query=query, limit=5)
            block = format_brain_memory(hits)
            if not block:
                return messages
            system = messages[0]
            if system.role == Role.SYSTEM:
                updated = list(messages)
                updated[0] = Message(
                    role=Role.SYSTEM,
                    content=f"{system.text}\n\n{block}",
                    name=system.name,
                    tool_calls=system.tool_calls,
                    tool_call_id=system.tool_call_id,
                    metadata=dict(system.metadata),
                )
                return updated
            return [Message(role=Role.SYSTEM, content=block), *messages]
        except Exception:
            logger.debug("Argus brain recall skipped", exc_info=True)
            return messages

    def _remember_in_brain(
        self,
        agent: dict[str, Any],
        project: dict[str, Any] | None,
        task: dict[str, Any],
        output: str,
        findings: list[dict[str, Any]],
        *,
        summary: str = "",
        checklist: list[dict[str, Any]] | None = None,
    ) -> None:
        """Append one interlinked Brain note after a run, especially for P0/P1.

        The checklist counts and executive summary ride in that same note.
        A second vault file would duplicate the write.
        """
        try:
            from openjarvis.server.brain_store import get_brain_store

            brain = get_brain_store()
            notable = [
                item
                for item in findings
                if str(item.get("priority") or "").upper() in {"P0", "P1"}
            ]
            if not brain.get_settings().get("auto_store_argus", True) and not notable:
                return
            store_all = brain.get_settings().get("auto_store_argus", True)
            preface = []
            if summary.strip():
                preface.append(summary.strip())
            if checklist is not None:
                preface.append(_checklist_summary_line(checklist))
            remembered = "\n\n".join([*preface, output]) if preface else output
            brain.record_argus_memory(
                project_name=str(project.get("name") or "") if project else "",
                agent_name=str(agent.get("name") or ""),
                prompt=_scrub_secrets(str(task.get("prompt") or "")),
                output=_scrub_secrets(remembered),
                findings=findings if store_all else notable,
                task_id=str(task.get("id") or ""),
            )
        except Exception:
            logger.debug("Argus brain memory skipped", exc_info=True)

    async def complete_with_fallback(
        self,
        primary: str,
        fallback: str,
        messages: list[Message],
        timeout: float,
    ) -> dict[str, Any]:
        """Call *primary* once, then *fallback* once if the provider failed."""
        try:
            text = await self._call(primary, messages, timeout)
            return {
                "text": text,
                "model": primary,
                "provider": _provider_for(primary),
                "fallback_used": False,
            }
        except Exception as exc:
            if not _is_provider_failure(exc):
                raise
            alternate = fallback or FALLBACK_MODEL
            if not alternate or alternate == primary:
                raise
            logger.info(
                "Argus primary model %s failed (%s); retrying %s",
                primary,
                type(exc).__name__,
                alternate,
            )
            text = await self._call(alternate, messages, timeout)
            return {
                "text": text,
                "model": alternate,
                "provider": _provider_for(alternate),
                "fallback_used": True,
            }

    async def _call(
        self,
        model: str,
        messages: list[Message],
        timeout: float,
    ) -> str:
        fn = self._complete or complete_model
        return await fn(model, messages, timeout)

    def budget_block_reason(
        self,
        agent: dict[str, Any],
        now: float | None = None,
    ) -> str:
        """Return a human-readable cap reason, or an empty string when clear."""
        store = self.store
        day = start_of_utc_day(now)
        settings = store.settings_map()
        agent_cap = float(agent.get("max_daily_spend_usd") or 0)
        agent_spent = store.spend_since(day, agent["id"])
        if agent_spent >= agent_cap:
            return (
                f"agent daily spend cap reached "
                f"(${agent_spent:.4f} of ${agent_cap:.4f})"
            )
        global_cap = float(settings.get("global_daily_budget_usd") or 0)
        global_spent = store.spend_since(day)
        if global_spent >= global_cap:
            return (
                f"global daily budget reached "
                f"(${global_spent:.4f} of ${global_cap:.4f})"
            )
        return ""

    def build_prompt(
        self,
        agent: dict[str, Any],
        project: dict[str, Any],
        checklist: list[dict[str, Any]] | None = None,
    ) -> str:
        """Build the user prompt from the venture, checklist, and open findings."""
        items = checklist if checklist is not None else resolve_checklist(agent, None)
        findings = self.store.list_findings(
            project_id=project["id"],
            status="open",
            limit=20,
        )
        lines = [
            f"Venture: {project.get('name') or 'Untitled'}",
            f"Category: {project.get('category') or 'unspecified'}",
            f"Description: {project.get('description') or ''}".rstrip(),
        ]
        if project.get("notes"):
            lines.append(f"Notes: {project['notes']}")
        if project.get("url"):
            lines.append(f"URL: {project['url']}")
        if project.get("tags"):
            lines.append(f"Tags: {', '.join(str(tag) for tag in project['tags'])}")
        if findings:
            lines.append("Open findings:")
            for finding in findings:
                lines.append(
                    f"- [{finding['priority']}] {finding['title']}: "
                    f"{finding['summary']}"
                )
        else:
            lines.append("Open findings: none.")
        lines.append("Checklist:")
        if items:
            for item in items:
                requirement = "required" if item.get("required", True) else "optional"
                lines.append(
                    f"- [{item['id']}] ({item.get('category') or 'general'}, "
                    f"{requirement}) {item['label']}"
                )
        else:
            lines.append("- No checklist items were configured.")
        lines.append(f"Agent role: {agent.get('role') or agent.get('name') or ''}")
        lines.append(_PROTOCOL_INSTRUCTIONS)
        return "\n".join(lines)

    def next_scheduled_project(self, agent: dict[str, Any]) -> dict[str, Any] | None:
        """Pick the next venture in this agent's scope, round-robin."""
        projects = self._rotation_projects(agent)
        if not projects:
            return None
        cursor = str(agent.get("last_project_cursor") or "")
        ids = [project["id"] for project in projects]
        if cursor in ids:
            return projects[(ids.index(cursor) + 1) % len(ids)]
        return projects[0]

    def _rotation_projects(self, agent: dict[str, Any]) -> list[dict[str, Any]]:
        scope = agent.get("project_scope") or {"mode": "assigned"}
        mode = str(scope.get("mode") or "assigned")
        projects = self.store.resolve_scope(scope, agent_id=agent["id"])
        if projects or mode == "assigned":
            return projects
        return self.store.resolve_scope({"mode": "assigned"}, agent_id=agent["id"])

    def estimate_batch(
        self,
        agent_ids: list[str],
        scope: dict[str, Any] | None,
        *,
        max_tasks: int | None = None,
    ) -> dict[str, Any]:
        """Price a batch without creating tasks or calling a model."""
        plan = self.plan_work(agent_ids, scope, max_tasks=max_tasks)
        return _public_plan(plan)

    def launch_batch(
        self,
        *,
        agent_ids: list[str],
        scope: dict[str, Any] | None,
        name: str = "",
        custom_checklist: list[dict[str, Any]] | None = None,
        max_concurrency: int | None = None,
        max_tasks: int | None = None,
        background: bool = True,
    ) -> dict[str, Any]:
        """Create the batch tasks and run the ones that are not approval-gated."""
        plan = self.plan_work(agent_ids, scope, max_tasks=max_tasks)
        if plan["task_count"] == 0:
            raise ValueError("no projects match this scope")
        custom = (
            None if custom_checklist is None else normalize_checklist(custom_checklist)
        )
        concurrency = clamp_concurrency(max_concurrency)
        store = self.store
        batch = store.create_batch(
            name=name or "Argus batch",
            scope=plan["scope"],
            agent_ids=[agent["id"] for agent in plan["agents"]],
            custom_checklist=custom,
            total_tasks=plan["task_count"],
            estimated_cost_usd=plan["estimated_cost_usd"],
            max_concurrency=concurrency,
        )
        for agent, project in plan["pairs"]:
            checklist = resolve_checklist(agent, custom)
            status = "pending_approval" if agent["requires_approval"] else "queued"
            store.create_task(
                agent_id=agent["id"],
                project_id=project["id"],
                prompt=self.build_prompt(agent, project, checklist),
                status=status,
                requires_approval=bool(agent["requires_approval"]),
                batch_id=batch["id"],
            )
        store.recount_batch(batch["id"])
        if background:
            _start_batch_thread(self, batch["id"])
            current = store.get_batch(batch["id"])
            return current if current is not None else batch
        return self.run_batch(batch["id"])

    def cancel_batch(self, batch_id: str) -> dict[str, Any]:
        """Stop a batch and cancel tasks that have not started."""
        store = self.store
        batch = store.get_batch(batch_id)
        if batch is None:
            raise KeyError(batch_id)
        if batch["status"] not in {"queued", "running"}:
            raise ValueError("batch is already finished")
        now = time.time()
        store.update_batch(
            batch_id,
            status="cancelled",
            completed_at=now,
            error="",
        )
        self._sweep_unstarted(batch_id, "cancelled", "")
        return store.recount_batch(batch_id, status="cancelled", completed_at=now)

    def run_batch(self, batch_id: str) -> dict[str, Any]:
        """Execute queued tasks in a batch, stopping cleanly on budget or cancel."""
        store = self.store
        batch = store.get_batch(batch_id)
        if batch is None:
            raise KeyError(batch_id)
        if batch["status"] == "cancelled":
            self._sweep_unstarted(batch_id, "cancelled", "")
            return store.recount_batch(
                batch_id,
                status="cancelled",
                completed_at=batch.get("completed_at") or time.time(),
            )
        if batch["status"] not in {"queued", "running"}:
            return batch
        store.update_batch(batch_id, status="running", started_at=time.time())
        queued = [
            task
            for task in store.list_tasks(batch_id=batch_id, limit=500)
            if task["status"] == "queued"
        ]
        queued.sort(key=lambda task: (task["created_at"], task["id"]))
        workers = clamp_concurrency(batch.get("max_concurrency"))
        budget_reason = ""
        lock = threading.Lock()

        def run_one(task: dict[str, Any]) -> None:
            nonlocal budget_reason
            with lock:
                current = store.get_batch(batch_id)
                if current is None or current["status"] in {
                    "cancelled",
                    "stopped_budget",
                }:
                    return
                fresh = store.get_task(task["id"])
                if fresh is None or fresh["status"] != "queued":
                    return
                agent = store.get_agent(task["agent_id"])
                reason = (
                    self.budget_block_reason(agent)
                    if agent is not None
                    else "agent is missing"
                )
                if reason:
                    budget_reason = reason
                    store.update_batch(
                        batch_id,
                        status="stopped_budget",
                        error=reason,
                    )
                    return
            try:
                asyncio.run(self.execute_task(task["id"]))
            except Exception:
                logger.exception("Argus batch task %s failed", task["id"])
                latest = store.get_task(task["id"])
                if latest and latest["status"] in {"queued", "running"}:
                    store.update_task(
                        task["id"],
                        status="failed",
                        error_text="task failed",
                        completed_at=time.time(),
                    )

        if queued:
            with ThreadPoolExecutor(max_workers=min(workers, len(queued))) as pool:
                futures = [pool.submit(run_one, task) for task in queued]
                for future in futures:
                    future.result()
        return self._finish_batch(batch_id, budget_reason)

    def _finish_batch(self, batch_id: str, budget_reason: str) -> dict[str, Any]:
        store = self.store
        current = store.get_batch(batch_id)
        if current is None:
            raise KeyError(batch_id)
        now = time.time()
        if current["status"] == "cancelled":
            self._sweep_unstarted(batch_id, "cancelled", "")
            return store.recount_batch(
                batch_id,
                status="cancelled",
                completed_at=current.get("completed_at") or now,
            )
        if current["status"] == "stopped_budget" or budget_reason:
            reason = budget_reason or current.get("error") or "daily budget reached"
            self._sweep_unstarted(batch_id, "stopped_budget", reason)
            return store.recount_batch(
                batch_id,
                status="stopped_budget",
                error=reason,
                completed_at=now,
            )
        tasks = store.list_tasks(batch_id=batch_id, limit=500)
        completed = sum(1 for task in tasks if task["status"] == "completed")
        failed = sum(1 for task in tasks if task["status"] == "failed")
        pending = sum(1 for task in tasks if task["status"] == "pending_approval")
        skipped = sum(1 for task in tasks if task["status"] == "skipped")
        if failed and completed:
            status = "partial"
        elif failed and not completed:
            status = "partial" if pending or skipped else "failed"
        else:
            status = "completed"
        return store.recount_batch(batch_id, status=status, completed_at=now)

    def _sweep_unstarted(self, batch_id: str, kind: str, error: str) -> None:
        status = "skipped" if kind == "stopped_budget" else "cancelled"
        for task in self.store.list_tasks(batch_id=batch_id, limit=500):
            if task["status"] != "queued":
                continue
            self.store.update_task(
                task["id"],
                status=status,
                error_text=error,
                completed_at=time.time(),
            )

    def plan_work(
        self,
        agent_ids: list[str],
        scope: dict[str, Any] | None,
        *,
        max_tasks: int | None = None,
    ) -> dict[str, Any]:
        """Resolve agents and ventures into the task pairs a batch would run."""
        store = self.store
        parsed = normalize_scope(scope or {"mode": "assigned"})
        if not agent_ids:
            raise ValueError("at least one agent is required")
        agents: list[dict[str, Any]] = []
        missing: list[str] = []
        seen_raw: set[str] = set()
        seen_resolved: set[str] = set()
        for raw_id in agent_ids:
            agent_id = str(raw_id).strip()
            if not agent_id or agent_id in seen_raw:
                continue
            seen_raw.add(agent_id)
            agent = store.get_agent(agent_id)
            if agent is None:
                missing.append(agent_id)
                continue
            if agent["id"] in seen_resolved:
                continue
            seen_resolved.add(agent["id"])
            agents.append(agent)
        if missing:
            raise KeyError(", ".join(missing))
        if not agents:
            raise ValueError("at least one agent is required")
        cap = clamp_max_tasks(max_tasks)
        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for agent in agents:
            for project in store.resolve_scope(parsed, agent_id=agent["id"]):
                pairs.append((agent, project))
        matched = len(pairs)
        capped = pairs[:cap]
        gated = sum(1 for agent, _project in capped if agent["requires_approval"])
        estimated = sum(estimate_agent_task_cost(agent) for agent, _project in capped)
        capped_projects: list[dict[str, Any]] = []
        seen_projects: set[str] = set()
        for _agent, project in capped:
            if project["id"] in seen_projects:
                continue
            seen_projects.add(project["id"])
            capped_projects.append(project)
        day = start_of_utc_day()
        settings = store.settings_map()
        budget = float(settings.get("global_daily_budget_usd") or 0)
        spent = store.spend_since(day)
        return {
            "agents": agents,
            "projects": capped_projects,
            "pairs": capped,
            "agent_count": len(agents),
            "project_count": len(capped_projects),
            "matched_task_count": matched,
            "task_count": len(capped),
            "approval_gated_count": gated,
            "estimated_cost_usd": estimated,
            "today_spend_usd": spent,
            "global_daily_budget_usd": budget,
            "remaining_daily_budget_usd": max(0.0, budget - spent),
            "truncated": matched > len(capped),
            "max_tasks": cap,
            "scope": parsed,
        }


def parse_findings(text: str) -> list[dict[str, str]]:
    """Extract P0/P1/P2 findings from a JSON block or markdown headings."""
    structured = _findings_from_json(text)
    if structured:
        return structured
    found: list[dict[str, str]] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = _MARKDOWN_FINDING.match(line.strip())
        if not match:
            continue
        priority = next(
            (
                match.group(name)
                for name in ("p1", "p2", "p3", "p4", "p5")
                if match.group(name)
            ),
            "P2",
        ).upper()
        title = re.sub(r"^[\s:*\-—]+", "", match.group("title").strip().strip("*"))
        title = title.strip()
        if not title:
            continue
        summary_lines: list[str] = []
        for follower in lines[index + 1 :]:
            if _MARKDOWN_FINDING.match(follower.strip()):
                break
            if follower.strip():
                summary_lines.append(follower.strip())
            elif summary_lines:
                break
        found.append(
            {
                "priority": priority,
                "title": title[:200],
                "summary": " ".join(summary_lines)[:2000],
            }
        )
    return found


def checklist_template_catalog() -> list[dict[str, Any]]:
    """Role checklist presets safe to ship in a public repository."""
    return [
        {
            "id": template["id"],
            "label": template["label"],
            "items": [dict(item) for item in template["items"]],
        }
        for template in CHECKLIST_TEMPLATES
    ]


def default_checklist_for_agent(agent: dict[str, Any]) -> list[dict[str, Any]]:
    """Pick a role checklist from the agent's role, domain, slug, and name."""
    blob = " ".join(
        str(agent.get(key) or "") for key in ("role", "domain", "slug", "name")
    ).lower()
    for template in CHECKLIST_TEMPLATES:
        keywords = template["keywords"]
        if keywords and any(word in blob for word in keywords):
            return [dict(item) for item in template["items"]]
    return [dict(item) for item in CHECKLIST_TEMPLATES[-1]["items"]]


def resolve_checklist(
    agent: dict[str, Any],
    override: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Batch override, then the agent checklist, then the role default."""
    if override is not None:
        return normalize_checklist(override)
    saved = agent.get("checklist")
    if isinstance(saved, list) and saved:
        try:
            return normalize_checklist(saved)
        except ValueError:
            logger.debug("Ignoring an unreadable agent checklist")
    return default_checklist_for_agent(agent)


def clamp_concurrency(value: Any) -> int:
    """Keep batch workers between 1 and 4. The default is 2."""
    try:
        number = _DEFAULT_CONCURRENCY if value is None else int(value)
    except (TypeError, ValueError):
        number = _DEFAULT_CONCURRENCY
    return max(1, min(_MAX_CONCURRENCY, number))


def clamp_max_tasks(value: Any) -> int:
    """Cap a batch at 200 tasks. Omitting the value uses 50."""
    if value is None:
        return _DEFAULT_MAX_TASKS
    try:
        number = int(value)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_TASKS
    return max(1, min(_MAX_TASKS_CAP, number))


def estimate_agent_task_cost(agent: dict[str, Any]) -> float:
    """Rough USD cost of one task on the agent's primary model."""
    from openjarvis.server.cloud_router import get_provider

    model = str(agent.get("primary_model") or "gemini-3.1-flash-lite")
    provider = get_provider(model) or "unknown"
    return estimate_cost(
        model,
        provider,
        _ESTIMATE_INPUT_TOKENS,
        _ESTIMATE_OUTPUT_TOKENS,
    )


def parse_run_output(
    text: str,
    checklist: list[dict[str, Any]],
) -> dict[str, Any]:
    """Parse the checklist protocol, falling back when the model drifts."""
    payload = _protocol_payload(text)
    steps: list[dict[str, Any]] = []
    reported: list[dict[str, Any]] = []
    summary = ""
    if isinstance(payload, dict):
        steps = _normalize_steps(payload.get("thinking_steps"))
        reported = _normalize_results(payload.get("checklist_results"))
        summary = str(payload.get("summary") or "").strip()
    findings = parse_findings(text)
    covered = _cover_checklist(checklist, reported)
    if not summary:
        summary = _fallback_summary(text)
    if not steps:
        steps = _fallback_steps(summary, covered)
    if findings and not any(step["phase"] == "findings" for step in steps):
        priorities = {item["priority"] for item in findings}
        steps.append(
            {
                "phase": "findings",
                "title": f"{len(findings)} findings",
                "reasoning": "; ".join(item["title"] for item in findings)[:2000],
                "status": "warn" if priorities & {"P0", "P1"} else "completed",
                "duration_ms": 0,
            }
        )
    return {
        "thinking_steps": steps,
        "checklist_results": covered,
        "summary": summary[:4000],
        "findings": findings,
    }


def _checklist_summary_line(checklist: list[dict[str, Any]]) -> str:
    """One line of pass/warn/fail/pending counts for the Brain note."""
    counts = {"pass": 0, "warn": 0, "fail": 0, "pending": 0}
    for item in checklist:
        status = str(item.get("status") or "")
        if status in counts:
            counts[status] += 1
    return (
        f"Checklist: pass {counts['pass']}, warn {counts['warn']}, "
        f"fail {counts['fail']}, pending {counts['pending']}."
    )


def _public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "agents": [
            {
                "id": agent["id"],
                "slug": agent["slug"],
                "name": agent["name"],
                "requires_approval": bool(agent["requires_approval"]),
            }
            for agent in plan["agents"]
        ],
        "projects": [
            {
                "id": project["id"],
                "slug": project["slug"],
                "name": project["name"],
                "category": project.get("category") or "",
                "tags": project.get("tags") or [],
            }
            for project in plan["projects"]
        ],
        "agent_count": plan["agent_count"],
        "project_count": plan["project_count"],
        "matched_task_count": plan["matched_task_count"],
        "task_count": plan["task_count"],
        "approval_gated_count": plan["approval_gated_count"],
        "estimated_cost_usd": plan["estimated_cost_usd"],
        "today_spend_usd": plan["today_spend_usd"],
        "global_daily_budget_usd": plan["global_daily_budget_usd"],
        "remaining_daily_budget_usd": plan["remaining_daily_budget_usd"],
        "truncated": plan["truncated"],
        "max_tasks": plan["max_tasks"],
        "scope": plan["scope"],
    }


def _batch_checklist(
    store: ArgusStore,
    batch_id: str | None,
) -> list[dict[str, Any]] | None:
    if not batch_id:
        return None
    batch = store.get_batch(batch_id)
    if batch is None:
        return None
    return batch.get("custom_checklist")


def _protocol_payload(text: str) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_score = 0
    for item in _json_values(text):
        if not isinstance(item, dict):
            continue
        score = 0
        if isinstance(item.get("thinking_steps"), list):
            score += 4
        if isinstance(item.get("checklist_results"), list):
            score += 4
        summary = item.get("summary")
        if isinstance(summary, str) and summary.strip():
            score += 2
        if isinstance(item.get("findings"), list):
            score += 1
        if score > best_score:
            best = item
            best_score = score
    return best


def _json_values(text: str) -> list[Any]:
    found: list[Any] = []
    for match in _JSON_FENCE.finditer(text):
        body = match.group(1).strip()
        try:
            found.append(json.loads(body))
        except json.JSONDecodeError:
            found.extend(_raw_json_values(body))
    found.extend(_raw_json_values(text))
    return found


def _raw_json_values(text: str) -> list[Any]:
    decoder = json.JSONDecoder()
    found: list[Any] = []
    for match in re.finditer(r"[\{\[]", text):
        try:
            parsed, _end = decoder.raw_decode(text[match.start() :])
        except json.JSONDecodeError:
            continue
        found.append(parsed)
    return found


def _normalize_steps(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    steps: list[dict[str, Any]] = []
    allowed_phase = {"plan", "checklist", "verify", "synthesize", "findings"}
    allowed_status = {"completed", "warn", "failed", "skipped"}
    for item in value:
        if not isinstance(item, dict):
            continue
        phase = str(item.get("phase") or "plan").strip().lower()
        if phase not in allowed_phase:
            phase = "verify"
        status = str(item.get("status") or "completed").strip().lower()
        if status not in allowed_status:
            status = "completed"
        title = str(item.get("title") or phase).strip()[:200]
        reasoning = str(item.get("reasoning") or "").strip()[:4000]
        if not title and not reasoning:
            continue
        steps.append(
            {
                "phase": phase,
                "title": title or phase,
                "reasoning": reasoning,
                "status": status,
                "duration_ms": 0,
            }
        )
    return steps


def _normalize_results(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    allowed = {"pass", "warn", "fail", "pending"}
    cleaned: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "pending").strip().lower()
        if status not in allowed:
            status = "pending"
        label = str(item.get("label") or "").strip()[:200]
        item_id = str(item.get("item_id") or "").strip()[:80]
        if not label and not item_id:
            continue
        cleaned.append(
            {
                "item_id": item_id,
                "label": label,
                "status": status,
                "evidence": str(item.get("evidence") or "").strip()[:2000],
                "recommendation": str(item.get("recommendation") or "").strip()[:2000],
            }
        )
    return cleaned


def _cover_checklist(
    checklist: list[dict[str, Any]],
    results: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {item["item_id"]: item for item in results if item.get("item_id")}
    by_label = {item["label"].lower(): item for item in results if item.get("label")}
    covered: list[dict[str, Any]] = []
    used: set[int] = set()
    for expected in checklist:
        found = by_id.get(expected["id"]) or by_label.get(
            str(expected["label"]).lower()
        )
        if found is None:
            covered.append(
                {
                    "item_id": expected["id"],
                    "label": expected["label"],
                    "status": "pending",
                    "evidence": "",
                    "recommendation": "",
                }
            )
            continue
        used.add(id(found))
        covered.append(
            {
                "item_id": expected["id"],
                "label": expected["label"],
                "status": found["status"],
                "evidence": found["evidence"],
                "recommendation": found["recommendation"],
            }
        )
    for item in results:
        if id(item) in used:
            continue
        covered.append(item)
    return covered


def _fallback_summary(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("{", "```", "[", "#")):
            continue
        return stripped[:500]
    compact = " ".join(text.split())
    return compact[:500] or "Review completed."


def _fallback_steps(
    summary: str,
    checklist: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    fails = sum(1 for item in checklist if item["status"] == "fail")
    warns = sum(1 for item in checklist if item["status"] == "warn")
    check_status = "failed" if fails else "warn" if warns else "completed"
    return [
        {
            "phase": "plan",
            "title": "Plan the review",
            "reasoning": "Read the venture context, open findings, and the checklist.",
            "status": "completed",
            "duration_ms": 0,
        },
        {
            "phase": "checklist",
            "title": "Walk the checklist",
            "reasoning": "Score each checklist item from the model output.",
            "status": check_status,
            "duration_ms": 0,
        },
        {
            "phase": "verify",
            "title": "Verify evidence",
            "reasoning": "Keep findings that the output supports.",
            "status": check_status,
            "duration_ms": 0,
        },
        {
            "phase": "synthesize",
            "title": "Synthesize",
            "reasoning": summary[:2000],
            "status": "completed" if check_status != "failed" else "warn",
            "duration_ms": 0,
        },
    ]


def estimate_cost(
    model: str,
    provider: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    """Estimate USD cost from token counts and the routing price table."""
    prices = _MODEL_PRICE_PER_1M.get(model) or _PROVIDER_PRICE_PER_1M.get(
        provider, (1.0, 3.0)
    )
    return (input_tokens / 1_000_000) * prices[0] + (
        output_tokens / 1_000_000
    ) * prices[1]


async def complete_model(
    model: str,
    messages: list[Message],
    timeout: float,
) -> str:
    """Collect one completion from ``cloud_router.stream_cloud``."""
    from openjarvis.server.cloud_router import stream_cloud

    chunks: list[str] = []

    async def _collect() -> None:
        async for token in stream_cloud(
            model,
            messages,
            temperature=0.2,
            max_tokens=2048,
        ):
            chunks.append(token)

    await asyncio.wait_for(_collect(), timeout)
    return "".join(chunks)


class ArgusScheduler:
    """Background tick compatible with the server lifespan.

    The thread is reference-counted so many app instances in one process
    share a single daemon. Ticks no-op while autonomy is off.
    """

    def __init__(self, interval: float = 30.0) -> None:
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._refs = 0
        self._bound_home = ""

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def acquire(self) -> None:
        """Start the daemon if this is the first live app that needs it."""
        from openjarvis.core.paths import get_config_dir

        with self._lock:
            self._refs += 1
            self._bound_home = str(get_config_dir())
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop,
                name="argus-scheduler",
                daemon=True,
            )
            self._thread.start()

    def release(self) -> None:
        """Stop the daemon once every app that acquired it has shut down."""
        with self._lock:
            self._refs = max(0, self._refs - 1)
            if self._refs > 0:
                return
            self._stop.set()
            thread = self._thread
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=1.0)

    def stop(self) -> None:
        """Request a stop without changing the app reference count."""
        self._stop.set()
        thread = self._thread
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=1.0)

    def _loop(self) -> None:
        from openjarvis.core.paths import get_config_dir

        while not self._stop.wait(self.interval):
            try:
                with self._lock:
                    bound = self._bound_home
                if bound and str(get_config_dir()) != bound:
                    continue
                self.tick()
            except Exception:
                logger.debug("Argus scheduler tick failed", exc_info=True)

    def tick(
        self,
        *,
        store: ArgusStore | None = None,
        runner: ArgusRunner | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Create and run due tasks, bounded by the per-cycle cap.

        When autonomy is off this returns immediately and does not insert
        tasks. Manual runs do not go through this method.
        """
        store = store or get_argus_store()
        runner = runner or ArgusRunner(store)
        moment = time.time() if now is None else now
        settings = store.settings_map()
        if not _as_bool(settings.get("autonomy_enabled")):
            return {"dispatched": [], "skipped": [], "autonomy_enabled": False}
        limit = max(0, int(settings.get("max_tasks_per_cycle") or 0))
        depth_cap = max(0, int(settings.get("max_queue_depth_per_agent") or 0))
        dispatched: list[str] = []
        skipped: list[dict[str, str]] = []
        if limit == 0:
            return {
                "dispatched": dispatched,
                "skipped": skipped,
                "autonomy_enabled": True,
            }
        for agent in store.list_agents():
            if len(dispatched) >= limit:
                break
            if not agent["is_enabled"]:
                continue
            if schedule_disabled(agent):
                skipped.append({"agent_id": agent["id"], "reason": "schedule_disabled"})
                continue
            if not agent_is_due(agent, moment):
                continue
            if store.count_open_tasks(agent["id"]) >= depth_cap:
                skipped.append({"agent_id": agent["id"], "reason": "queue_depth"})
                continue
            project = runner.next_scheduled_project(agent)
            if project is None:
                skipped.append({"agent_id": agent["id"], "reason": "no_project"})
                continue
            reason = runner.budget_block_reason(agent, moment)
            if reason:
                skipped.append({"agent_id": agent["id"], "reason": "budget"})
                continue
            status = "pending_approval" if agent["requires_approval"] else "queued"
            task = store.create_task(
                agent_id=agent["id"],
                project_id=project["id"],
                prompt=runner.build_prompt(agent, project),
                status=status,
                requires_approval=bool(agent["requires_approval"]),
            )
            store.note_scheduled_project(agent["id"], project["id"], moment)
            dispatched.append(task["id"])
            if status == "queued":
                asyncio.run(runner.execute_task(task["id"]))
        return {
            "dispatched": dispatched,
            "skipped": skipped,
            "autonomy_enabled": True,
        }


def schedule_disabled(agent: dict[str, Any]) -> bool:
    """True when runtime_config.schedule_enabled is explicitly false."""
    runtime = agent.get("runtime_config")
    if not isinstance(runtime, dict) or "schedule_enabled" not in runtime:
        return False
    return not _as_bool(runtime.get("schedule_enabled"))


def effective_cron(agent: dict[str, Any]) -> str:
    """Prefer the column, then runtime_config.schedule_cron."""
    direct = str(agent.get("cron_expr") or "").strip()
    if direct:
        return direct
    runtime = agent.get("runtime_config")
    if isinstance(runtime, dict):
        return str(runtime.get("schedule_cron") or "").strip()
    return ""


def agent_is_due(agent: dict[str, Any], now: float) -> bool:
    """True when the agent's cron expression or interval has elapsed.

    ``cron_expr`` wins, then ``runtime_config.schedule_cron``, then
    ``default_interval_ms``. An explicit ``schedule_enabled: false``
    keeps the agent off the scheduler even when ``is_enabled`` is true.
    """
    if schedule_disabled(agent):
        return False
    last = agent.get("last_run_at")
    cron_expr = effective_cron(agent)
    if cron_expr:
        try:
            from croniter import croniter
        except ImportError:
            logger.debug("croniter is not installed; skipping cron agent")
            return False
        base = datetime.fromtimestamp(now, tz=timezone.utc)
        try:
            previous = croniter(cron_expr, base).get_prev(datetime)
        except (ValueError, KeyError):
            return False
        previous_ts = previous.timestamp()
        if last is None:
            return previous_ts <= now
        return float(last) + 1e-6 < previous_ts
    interval_ms = int(agent.get("default_interval_ms") or 0)
    if interval_ms <= 0:
        return False
    if last is None:
        return True
    return (now - float(last)) * 1000 >= interval_ms


def _findings_from_json(text: str) -> list[dict[str, str]]:
    decoder = json.JSONDecoder()
    candidates: list[Any] = []
    for match in _JSON_FENCE.finditer(text):
        try:
            candidates.append(json.loads(match.group(1)))
        except json.JSONDecodeError:
            continue
    for match in re.finditer(r"\{", text):
        try:
            parsed, _end = decoder.raw_decode(text[match.start() :])
        except json.JSONDecodeError:
            continue
        candidates.append(parsed)
    for parsed in candidates:
        items = parsed.get("findings") if isinstance(parsed, dict) else None
        if not isinstance(items, list):
            continue
        cleaned = [_normalize_finding(item) for item in items]
        return [item for item in cleaned if item is not None]
    return []


def _normalize_finding(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    title = str(item.get("title") or "").strip()
    if not title:
        return None
    raw = str(item.get("priority") or "P2").strip().upper()
    if raw in {"0", "CRITICAL"}:
        raw = "P0"
    elif raw in {"1", "HIGH"}:
        raw = "P1"
    elif raw in {"2", "MEDIUM", "LOW"}:
        raw = "P2"
    if raw not in {"P0", "P1", "P2"}:
        raw = "P2"
    summary = str(item.get("summary") or "").strip()
    recommendation = str(item.get("recommendation") or "").strip()
    if recommendation and recommendation not in summary:
        summary = f"{summary}\n{recommendation}".strip()
    return {
        "priority": raw,
        "title": title[:200],
        "summary": summary[:2000],
    }


def _estimate_tokens(text: str) -> int:
    stripped = text.strip()
    if not stripped:
        return 0
    return max(1, len(stripped) // 4)


def _message_text(messages: list[Message]) -> str:
    return "\n".join((message.content or "") for message in messages)


def _provider_for(model: str) -> str:
    from openjarvis.server.cloud_router import get_provider

    return get_provider(model) or "unknown"


def _is_provider_failure(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)):
        return True
    if isinstance(exc, ValueError):
        return True
    try:
        import httpx
    except ImportError:  # pragma: no cover
        return False
    return isinstance(exc, httpx.HTTPError)


def _scrub_secrets(text: str) -> str:
    """Redact credential-shaped fragments before they land in the vault."""
    return _SECRET_RE.sub(lambda match: f"{match.group(1)}***", text or "")


def _safe_error(exc: BaseException) -> str:
    text = _SECRET_RE.sub(lambda match: f"{match.group(1)}***", str(exc))
    text = text.replace("\n", " ").strip()
    if len(text) > 500:
        return text[:500]
    return text or exc.__class__.__name__


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


_scheduler: ArgusScheduler | None = None
_scheduler_lock = threading.Lock()
_batch_threads: dict[str, threading.Thread] = {}
_batch_threads_lock = threading.Lock()


def _start_batch_thread(runner: ArgusRunner, batch_id: str) -> None:
    """Run a batch on a daemon thread and keep the handle so tests can join it."""

    def target() -> None:
        try:
            runner.run_batch(batch_id)
        except Exception:
            logger.exception("Argus batch %s failed", batch_id)
            try:
                current = runner.store.get_batch(batch_id)
                if current and current["status"] in {"queued", "running"}:
                    runner.store.update_batch(
                        batch_id,
                        status="failed",
                        error="batch failed",
                        completed_at=time.time(),
                    )
            except Exception:
                logger.debug("could not mark Argus batch failed", exc_info=True)
        finally:
            with _batch_threads_lock:
                _batch_threads.pop(batch_id, None)

    thread = threading.Thread(
        target=target,
        name=f"argus-batch-{batch_id[:8]}",
        daemon=True,
    )
    with _batch_threads_lock:
        _batch_threads[batch_id] = thread
    thread.start()


def wait_for_batch(batch_id: str, timeout: float = 10.0) -> None:
    """Block until a background batch thread exits. Used by tests."""
    with _batch_threads_lock:
        thread = _batch_threads.get(batch_id)
    if thread is not None:
        thread.join(timeout)


def get_argus_scheduler() -> ArgusScheduler:
    """Return the process-wide scheduler, creating it on first use."""
    global _scheduler
    with _scheduler_lock:
        if _scheduler is None:
            interval = float(os.environ.get("OPENJARVIS_ARGUS_TICK_SECONDS", "30"))
            _scheduler = ArgusScheduler(interval=interval)
        return _scheduler


def reset_argus_scheduler() -> None:
    """Stop and drop the cached scheduler. Used by tests."""
    global _scheduler
    with _scheduler_lock:
        if _scheduler is not None:
            _scheduler.stop()
        _scheduler = None
