"""Argus runner: fallback, budgets, approval, and the 3-strike disable."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import httpx

from openjarvis.server.argus_runner import (
    ArgusRunner,
    ArgusScheduler,
    BudgetExceeded,
    agent_is_due,
    parse_findings,
)
from openjarvis.server.argus_store import ArgusStore
from tests.server.argus_support import sample_export


def _store(argus_home) -> ArgusStore:
    store = ArgusStore(argus_home / "argus.db")
    store.import_payload(sample_export(autonomy=False))
    return store


def test_parse_findings_from_json_and_markdown():
    text = """
    Notes.

    ```json
    {"findings":[
      {"priority":"P0","title":"Cert expired","summary":"Fixture cert lapsed."}
    ]}
    ```
    """
    parsed = parse_findings(text)
    assert parsed == [
        {
            "priority": "P0",
            "title": "Cert expired",
            "summary": "Fixture cert lapsed.",
        }
    ]
    markdown = parse_findings(
        "## P1: Stale dependency\n"
        "The lockfile is old.\n\n"
        "- [P2] Copy drift — headline differs.\n"
    )
    assert [item["priority"] for item in markdown] == ["P1", "P2"]
    assert markdown[0]["title"] == "Stale dependency"
    assert "lockfile" in markdown[0]["summary"]


def test_primary_failure_retries_fallback_once(argus_home):
    store = _store(argus_home)
    calls: list[str] = []

    async def complete(model, _messages, _timeout):
        calls.append(model)
        if model == "gemini-3.1-flash-lite":
            raise httpx.ConnectError("primary unavailable")
        return (
            '{"findings":[{"priority":"P1","title":"Sample lag",'
            '"summary":"The fixture queue is behind."}]}'
        )

    runner = ArgusRunner(store, complete=complete)
    try:
        task = asyncio.run(runner.manual_run("recon"))
        assert calls == ["gemini-3.1-flash-lite", "openrouter/auto"]
        assert task["status"] == "completed"
        assert task["fallback_used"] is True
        assert task["model_used"] == "openrouter/auto"
        assert task["provider_used"] == "openrouter"
        findings = store.list_findings(project_id="prj-beta")
        assert len(findings) == 1
        assert findings[0]["priority"] == "P1"
        assert store.summary()["today_spend_usd"] == task["estimated_cost_usd"]
        assert store.get_agent("recon")["consecutive_failures"] == 0
    finally:
        store.close()


def test_non_provider_error_does_not_fallback(argus_home):
    store = _store(argus_home)
    calls: list[str] = []

    async def complete(model, _messages, _timeout):
        calls.append(model)
        raise RuntimeError("bug in the runner fixture")

    runner = ArgusRunner(store, complete=complete)
    try:
        task = asyncio.run(runner.manual_run("recon"))
        assert calls == ["gemini-3.1-flash-lite"]
        assert task["status"] == "failed"
        assert "bug in the runner fixture" in task["error_text"]
    finally:
        store.close()


def test_agent_and_global_budgets_block_before_dispatch(argus_home):
    store = _store(argus_home)
    calls: list[str] = []

    async def complete(model, _messages, _timeout):
        calls.append(model)
        return "ok"

    runner = ArgusRunner(store, complete=complete)
    try:
        store.add_spend(
            agent_id="agt-recon",
            task_id=None,
            model="gemini-3.1-flash-lite",
            provider="google",
            input_tokens=10,
            output_tokens=10,
            cost_usd=1.0,
        )
        try:
            asyncio.run(runner.manual_run("recon"))
            raise AssertionError("agent cap should block the run")
        except BudgetExceeded as exc:
            assert "agent daily spend cap" in str(exc)
        assert calls == []

        store.update_agent("recon", {"max_daily_spend_usd": 50})
        store.update_settings({"global_daily_budget_usd": 1})
        try:
            asyncio.run(runner.manual_run("recon"))
            raise AssertionError("global budget should block the run")
        except BudgetExceeded as exc:
            assert "global daily budget" in str(exc)
        assert calls == []
        assert store.get_agent("recon")["consecutive_failures"] == 0
    finally:
        store.close()


def test_gated_agent_waits_for_approval(argus_home):
    store = _store(argus_home)
    calls: list[str] = []

    async def complete(_model, _messages, _timeout):
        calls.append("called")
        return "approved output"

    runner = ArgusRunner(store, complete=complete)
    try:
        waiting = asyncio.run(runner.manual_run("forge"))
        assert waiting["status"] == "pending_approval"
        assert waiting["requires_approval"] is True
        assert calls == []
        approved = asyncio.run(runner.approve(waiting["id"]))
        assert approved["status"] == "completed"
        assert approved["output_text"] == "approved output"
        assert calls == ["called"]
        assert store.summary()["pending_approvals"] == 0
    finally:
        store.close()


def test_three_failures_disable_the_agent_and_success_clears_strikes(argus_home):
    store = _store(argus_home)
    mode = {"fail": True}

    async def complete(_model, _messages, _timeout):
        if mode["fail"]:
            raise httpx.TimeoutException("timed out")
        return "recovered"

    runner = ArgusRunner(store, complete=complete)
    try:
        for _ in range(2):
            task = asyncio.run(runner.manual_run("recon"))
            assert task["status"] == "failed"
        agent = store.get_agent("recon")
        assert agent is not None
        assert agent["consecutive_failures"] == 2
        assert agent["is_enabled"] is True

        mode["fail"] = False
        done = asyncio.run(runner.manual_run("recon"))
        assert done["status"] == "completed"
        cleared = store.get_agent("recon")
        assert cleared is not None
        assert cleared["consecutive_failures"] == 0
        assert cleared["is_enabled"] is True

        mode["fail"] = True
        for _ in range(3):
            asyncio.run(runner.manual_run("recon"))
        disabled = store.get_agent("recon")
        assert disabled is not None
        assert disabled["consecutive_failures"] == 3
        assert disabled["is_enabled"] is False
        assert disabled["status"] == "disabled"
    finally:
        store.close()


def test_scheduler_respects_kill_switch_budget_and_cycle_cap(argus_home):
    store = _store(argus_home)
    calls: list[str] = []

    async def complete(model, _messages, _timeout):
        calls.append(model)
        return "tick ok"

    runner = ArgusRunner(store, complete=complete)
    scheduler = ArgusScheduler(interval=3600)
    now = time.time()
    try:
        idle = scheduler.tick(store=store, runner=runner, now=now)
        assert idle["dispatched"] == []
        assert idle["autonomy_enabled"] is False
        assert store.list_tasks() == []

        store.update_settings({"autonomy_enabled": True, "max_tasks_per_cycle": 2})
        first = scheduler.tick(store=store, runner=runner, now=now)
        assert len(first["dispatched"]) == 2
        # Forge is human-gated, so a scheduled tick parks it instead of calling
        # the model. The other dispatched agent runs immediately.
        assert "gpt-4o" not in calls
        assert calls
        second = scheduler.tick(store=store, runner=runner, now=now)
        assert len(second["dispatched"]) == 1
        third = scheduler.tick(store=store, runner=runner, now=now)
        assert third["dispatched"] == []
        pending = store.list_tasks(status="pending_approval")
        assert len(pending) == 1
        assert pending[0]["agent_id"] == "agt-forge"

        before = len(calls)
        store.update_agent(
            "sentinel",
            {"cron_expr": "", "default_interval_ms": 86_400_000},
        )
        store.update_agent("forge", {"default_interval_ms": 86_400_000})
        store.update_agent("recon", {"max_daily_spend_usd": 0})
        store.touch_agent_schedule("agt-recon", now - 10_000)
        blocked = scheduler.tick(store=store, runner=runner, now=now + 120)
        assert any(
            item["agent_id"] == "agt-recon" and item["reason"] == "budget"
            for item in blocked["skipped"]
        )
        assert len(calls) == before
    finally:
        store.close()


def test_scheduler_skips_full_queues_and_cron_helpers(argus_home):
    store = _store(argus_home)

    async def complete(_model, _messages, _timeout):
        return "not used for a full queue"

    runner = ArgusRunner(store, complete=complete)
    scheduler = ArgusScheduler(interval=3600)
    try:
        store.update_agent("forge", {"is_enabled": False})
        store.update_agent("sentinel", {"is_enabled": False})
        store.update_settings(
            {
                "autonomy_enabled": True,
                "max_tasks_per_cycle": 5,
                "max_queue_depth_per_agent": 3,
            }
        )
        store.update_agent("recon", {"cron_expr": "", "default_interval_ms": 1_000})
        for _ in range(3):
            store.create_task(
                agent_id="agt-recon",
                project_id="prj-beta",
                prompt="queued fixture",
                status="queued",
                requires_approval=False,
            )
        result = scheduler.tick(store=store, runner=runner, now=1_800_000_100.0)
        assert "agt-recon" not in result["dispatched"]
        reasons = {item["agent_id"]: item["reason"] for item in result["skipped"]}
        assert reasons.get("agt-recon") == "queue_depth"
        assert store.count_open_tasks("recon") == 3
    finally:
        store.close()


def test_interval_and_cron_due_rules():
    interval = {
        "cron_expr": "",
        "default_interval_ms": 60_000,
        "last_run_at": None,
    }
    assert agent_is_due(interval, 1_000)
    interval["last_run_at"] = 1_000
    assert agent_is_due(interval, 1_000 + 30) is False
    assert agent_is_due(interval, 1_000 + 61) is True

    manual = {"cron_expr": "", "default_interval_ms": 0, "last_run_at": None}
    assert agent_is_due(manual, 1_000) is False

    cron = {
        "cron_expr": "0 * * * *",
        "default_interval_ms": 0,
        "last_run_at": None,
    }
    noon = datetime(2026, 6, 1, 12, 30, tzinfo=timezone.utc).timestamp()
    assert agent_is_due(cron, noon) is True
    cron["last_run_at"] = noon
    assert agent_is_due(cron, noon) is False
    cron["last_run_at"] = datetime(2026, 6, 1, 11, 0, tzinfo=timezone.utc).timestamp()
    assert agent_is_due(cron, noon) is True
