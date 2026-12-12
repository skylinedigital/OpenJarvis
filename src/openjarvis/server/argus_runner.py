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
from datetime import datetime, timezone
from typing import Any

from openjarvis.core.types import Message, Role
from openjarvis.server.argus_store import (
    FALLBACK_MODEL,
    ArgusStore,
    get_argus_store,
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

_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_MARKDOWN_FINDING = re.compile(
    r"(?im)^(?:[-*]\s*)?(?:#{1,6}\s*)?"
    r"(?:\[(P[012])\]|(P[012])\s*[:\-—])\s*(.+?)\s*$"
)
_SECRET_RE = re.compile(r"(?i)(key=|bearer\s+|api[_-]?key[=:]\s*)([^\s&\"']+)")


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
        messages = [
            Message(
                role=Role.SYSTEM,
                content=agent["system_prompt"]
                or "You are an Argus portfolio operator. Report concrete findings.",
            ),
            Message(role=Role.USER, content=task["prompt"]),
        ]
        messages = self._with_brain_memory(messages, agent, project, task)
        store.update_task(task_id, status="running", started_at=time.time())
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
        findings = parse_findings(output)
        for finding in findings:
            store.add_finding(
                agent_id=agent["id"],
                project_id=project["id"] if project else task.get("project_id"),
                task_id=task_id,
                priority=finding["priority"],
                title=finding["title"],
                summary=finding["summary"],
            )
        self._remember_in_brain(agent, project, finished, output, findings)
        store.record_agent_run(agent["id"], success=True)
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
    ) -> None:
        """Append an interlinked memory after a run, especially for P0/P1."""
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
            brain.record_argus_memory(
                project_name=str(project.get("name") or "") if project else "",
                agent_name=str(agent.get("name") or ""),
                prompt=_scrub_secrets(str(task.get("prompt") or "")),
                output=_scrub_secrets(output),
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

    def build_prompt(self, agent: dict[str, Any], project: dict[str, Any]) -> str:
        """Build the user prompt from the venture and its open findings."""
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
        if findings:
            lines.append("Open findings:")
            for finding in findings:
                lines.append(
                    f"- [{finding['priority']}] {finding['title']}: "
                    f"{finding['summary']}"
                )
        else:
            lines.append("Open findings: none.")
        lines.append(
            "Report what changed and include a JSON object with a findings "
            'array. Each item needs priority ("P0", "P1", or "P2"), title, '
            "and summary. Example: "
            '{"findings":[{"priority":"P1","title":"...","summary":"..."}]}'
        )
        lines.append(f"Agent role: {agent.get('role') or agent.get('name') or ''}")
        return "\n".join(lines)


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
        priority = (match.group(1) or match.group(2) or "P2").upper()
        title = match.group(3).strip().strip("*").strip()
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
            if not agent_is_due(agent, moment):
                continue
            if store.count_open_tasks(agent["id"]) >= depth_cap:
                skipped.append({"agent_id": agent["id"], "reason": "queue_depth"})
                continue
            project = store.top_project_for_agent(agent["id"])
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
            store.touch_agent_schedule(agent["id"], moment)
            dispatched.append(task["id"])
            if status == "queued":
                asyncio.run(runner.execute_task(task["id"]))
        return {
            "dispatched": dispatched,
            "skipped": skipped,
            "autonomy_enabled": True,
        }


def agent_is_due(agent: dict[str, Any], now: float) -> bool:
    """True when the agent's cron expression or interval has elapsed."""
    last = agent.get("last_run_at")
    cron_expr = str(agent.get("cron_expr") or "").strip()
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
    return {
        "priority": raw,
        "title": title[:200],
        "summary": str(item.get("summary") or "").strip()[:2000],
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
