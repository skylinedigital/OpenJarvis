"""Argus batches, checklist traces, scope resolution, and schedule rotation."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.argus_routes import router
from openjarvis.server.argus_runner import (
    ArgusRunner,
    ArgusScheduler,
    agent_is_due,
    parse_findings,
    parse_run_output,
    wait_for_batch,
)
from openjarvis.server.argus_store import ArgusStore
from openjarvis.server.auth_middleware import AuthMiddleware
from openjarvis.server.brain_store import get_brain_store, reset_brain_store
from tests.server.argus_support import sample_export

API_KEY = "test-argus-key"

PROTOCOL = {
    "thinking_steps": [
        {
            "phase": "plan",
            "title": "Read the venture",
            "reasoning": "Start from the fixture brief.",
            "status": "completed",
        },
        {
            "phase": "checklist",
            "title": "Score the checklist",
            "reasoning": "The status item passes and the risk item warns.",
            "status": "warn",
        },
        {
            "phase": "verify",
            "title": "Check the evidence",
            "reasoning": "The output names the stale page.",
            "status": "completed",
        },
        {
            "phase": "synthesize",
            "title": "Write the synthesis",
            "reasoning": "One priority issue needs a person.",
            "status": "completed",
        },
    ],
    "checklist_results": [
        {
            "item_id": "gen-1",
            "label": "The venture status is current",
            "status": "pass",
            "evidence": "The fixture status is fresh.",
            "recommendation": "",
        }
    ],
    "summary": "One issue needs a person.",
    "findings": [
        {
            "priority": "P1",
            "title": "Stale status",
            "summary": "The page is old.",
            "recommendation": "Refresh it.",
        }
    ],
}


@pytest.fixture
def client(argus_home: Path):
    app = FastAPI()
    app.include_router(router)
    app.add_middleware(AuthMiddleware, api_key=API_KEY)
    with TestClient(app) as http:
        yield http


def _store(argus_home: Path) -> ArgusStore:
    store = ArgusStore(argus_home / "argus.db")
    store.import_payload(sample_export(autonomy=False))
    return store


def _complete_factory(store: ArgusStore, sink: list[str] | None = None):
    async def complete(model, _messages, _timeout):
        if sink is not None:
            sink.append(model)
        if sink is not None and len(sink) == 1:
            store.add_spend(
                agent_id=None,
                task_id=None,
                model=model,
                provider="google",
                input_tokens=1,
                output_tokens=1,
                cost_usd=100,
            )
        return json.dumps(PROTOCOL)

    return complete


def test_scope_resolution_covers_every_mode(argus_home: Path):
    store = _store(argus_home)
    runner = ArgusRunner(store, complete=_complete_factory(store))
    try:
        store.create_project(
            {
                "id": "prj-live",
                "slug": "sample-live",
                "name": "Sample Live",
                "category": "live-site",
                "tags": ["fintech", "saas"],
                "is_active": True,
            }
        )
        store.create_project(
            {
                "id": "prj-paused",
                "slug": "sample-paused",
                "name": "Sample Paused",
                "category": "live-site",
                "tags": ["fintech"],
                "is_active": False,
            }
        )
        selected = runner.estimate_batch(
            ["recon"],
            {"mode": "selected", "project_ids": ["prj-alpha", "prj-paused"]},
        )
        assert selected["task_count"] == 1
        assert selected["projects"][0]["id"] == "prj-alpha"

        assigned = runner.estimate_batch(
            ["recon", "sentinel"],
            {"mode": "assigned"},
        )
        pairs = {(item["id"],) for item in assigned["projects"]}
        assert assigned["task_count"] == 2
        assert {project["id"] for project in assigned["projects"]} == {
            "prj-alpha",
            "prj-beta",
        }
        assert pairs

        active = runner.estimate_batch(["recon", "sentinel"], {"mode": "all_active"})
        assert "prj-paused" not in {project["id"] for project in active["projects"]}
        assert active["task_count"] == active["agent_count"] * active["project_count"]
        assert active["agent_count"] == 2

        by_tag = runner.estimate_batch(
            ["recon"],
            {"mode": "filter", "tags": ["fintech"]},
        )
        assert by_tag["task_count"] == 1
        assert by_tag["projects"][0]["id"] == "prj-live"

        by_category = runner.estimate_batch(
            ["sentinel"],
            {"mode": "filter", "categories": ["live-site"]},
        )
        assert by_category["task_count"] == 1
        assert by_category["projects"][0]["category"] == "live-site"

        both = runner.estimate_batch(
            ["recon"],
            {"mode": "filter", "categories": ["live-site"], "tags": ["saas"]},
        )
        assert both["task_count"] == 1
        assert both["remaining_daily_budget_usd"] == 15
        assert both["estimated_cost_usd"] > 0
    finally:
        store.close()


def test_batch_stops_on_budget_and_parks_approval(argus_home: Path):
    store = _store(argus_home)
    calls: list[str] = []
    runner = ArgusRunner(store, complete=_complete_factory(store, calls))
    try:
        stopped = runner.launch_batch(
            agent_ids=["recon", "sentinel"],
            scope={"mode": "all_active"},
            max_concurrency=1,
            background=False,
        )
        assert stopped["status"] == "stopped_budget"
        assert stopped["completed_tasks"] == 1
        assert stopped["skipped_tasks"] >= 1
        assert calls == ["gemini-3.1-flash-lite"]
        skipped = store.list_tasks(batch_id=stopped["id"], status="skipped")
        assert skipped
        assert "budget" in skipped[0]["error_text"]

        calls.clear()
        store.update_agent("recon", {"max_daily_spend_usd": 500})
        store.update_settings({"global_daily_budget_usd": 500})
        gated = runner.launch_batch(
            agent_ids=["forge", "recon"],
            scope={"mode": "selected", "project_ids": ["prj-beta"]},
            max_concurrency=2,
            background=False,
            name="Approval batch",
        )
        assert gated["pending_approval_tasks"] == 1
        assert gated["completed_tasks"] == 1
        assert "gpt-4o" not in calls
        waiting = store.list_tasks(batch_id=gated["id"], status="pending_approval")
        assert waiting[0]["agent_id"] == "agt-forge"
        assert waiting[0]["requires_approval"] is True
    finally:
        store.close()


def test_protocol_parses_json_fences_and_markdown_markers(argus_home: Path):
    checklist = [
        {
            "id": "gen-1",
            "label": "The venture status is current",
            "category": "general",
            "required": True,
        },
        {
            "id": "gen-2",
            "label": "Open findings were reviewed",
            "category": "general",
            "required": True,
        },
    ]
    fenced = "Notes before the object.\n```json\n" + json.dumps(PROTOCOL) + "\n```\n"
    parsed = parse_run_output(fenced, checklist)
    assert [step["phase"] for step in parsed["thinking_steps"][:4]] == [
        "plan",
        "checklist",
        "verify",
        "synthesize",
    ]
    assert parsed["thinking_steps"][-1]["phase"] == "findings"
    assert parsed["summary"] == "One issue needs a person."
    by_id = {item["item_id"]: item for item in parsed["checklist_results"]}
    assert by_id["gen-1"]["status"] == "pass"
    assert by_id["gen-1"]["evidence"] == "The fixture status is fresh."
    assert by_id["gen-2"]["status"] == "pending"
    assert parsed["findings"][0]["priority"] == "P1"
    assert "Refresh it." in parsed["findings"][0]["summary"]

    markdown = parse_findings(
        "(P0) Checkout is down\n"
        "Customers cannot pay.\n\n"
        "**P1** Slow query\n"
        "[P2] Copy is stale\n"
        "**P0:** Certificate expired\n"
        "P1: Duplicate title should stay a second finding\n"
    )
    assert [item["priority"] for item in markdown] == ["P0", "P1", "P2", "P0", "P1"]
    assert markdown[0]["title"] == "Checkout is down"
    assert "pay" in markdown[0]["summary"]
    assert markdown[1]["title"] == "Slow query"
    assert markdown[3]["title"] == "Certificate expired"

    bare = parse_run_output(json.dumps(PROTOCOL), checklist)
    assert bare["checklist_results"][0]["status"] == "pass"

    store = _store(argus_home)
    runner = ArgusRunner(store, complete=_complete_factory(store))
    try:
        task = __import__("asyncio").run(runner.manual_run("recon"))
        assert task["status"] == "completed"
        assert task["thinking_summary"] == "One issue needs a person."
        steps = store.list_run_steps(task["id"])
        assert steps[0]["phase"] == "plan"
        results = store.list_checklist_results(task["id"])
        assert any(item["status"] == "pass" for item in results)
        reset_brain_store()
        note = get_brain_store().get_note("argus/sample-beta")
        assert note is not None
        text = note["body"]
        assert "Checklist: pass " in text
        assert "warn " in text
        assert "fail " in text
        assert "pending " in text
        assert "One issue needs a person." in text
        duplicate = list((get_brain_store().vault / "argus").glob("*.md"))
        assert len(duplicate) == 1
    finally:
        reset_brain_store()
        store.close()


def test_scheduler_rotates_and_honors_schedule_flags(argus_home: Path):
    store = _store(argus_home)
    runner = ArgusRunner(store, complete=_complete_factory(store))
    scheduler = ArgusScheduler(interval=3600)
    try:
        gamma = store.create_project(
            {
                "id": "prj-gamma",
                "slug": "sample-gamma",
                "name": "Sample Gamma",
                "category": "demo",
                "is_active": True,
            }
        )
        delta = store.create_project(
            {
                "id": "prj-delta",
                "slug": "sample-delta",
                "name": "Sample Delta",
                "category": "demo",
                "is_active": True,
            }
        )
        store.create_assignment(
            {
                "agent_id": "agt-recon",
                "project_id": gamma["id"],
                "priority": 10,
                "is_active": True,
            }
        )
        store.create_assignment(
            {
                "agent_id": "agt-recon",
                "project_id": delta["id"],
                "priority": 5,
                "is_active": True,
            }
        )
        store.update_agent("sentinel", {"is_enabled": False})
        store.update_agent("forge", {"is_enabled": False})
        store.update_agent("recon", {"cron_expr": "", "default_interval_ms": 1_000})
        store.update_settings({"autonomy_enabled": True, "max_tasks_per_cycle": 5})
        now = 1_800_000_000.0
        seen: list[str] = []
        for offset in (0, 2, 4):
            tick = scheduler.tick(store=store, runner=runner, now=now + offset)
            assert len(tick["dispatched"]) == 1
            task = store.get_task(tick["dispatched"][0])
            assert task is not None
            seen.append(str(task["project_id"]))
        assert seen == ["prj-gamma", "prj-delta", "prj-beta"]
        assert store.get_agent("recon")["last_project_cursor"] == "prj-beta"

        store.import_payload(
            {
                "agents": [
                    {
                        "id": "agt-quiet",
                        "slug": "quiet-monitor",
                        "name": "Quiet Monitor",
                        "role": "Ops",
                        "default_interval_ms": 1_000,
                        "cron_expr": "",
                        "is_enabled": True,
                        "runtime_config": {
                            "schedule_enabled": False,
                            "schedule_cron": "0 * * * *",
                        },
                    },
                    {
                        "id": "agt-hourly",
                        "slug": "hourly-monitor",
                        "name": "Hourly Monitor",
                        "role": "Ops",
                        "default_interval_ms": 0,
                        "cron_expr": "",
                        "is_enabled": True,
                        "runtime_config": {"schedule_cron": "0 * * * *"},
                    },
                ],
                "assignments": [
                    {
                        "agent_id": "agt-hourly",
                        "project_id": "prj-alpha",
                        "priority": 1,
                        "is_active": True,
                    }
                ],
            },
            preserve_autonomy=True,
        )
        quiet = store.get_agent("quiet-monitor")
        hourly = store.get_agent("hourly-monitor")
        assert quiet is not None and hourly is not None
        noon = datetime(2026, 6, 1, 12, 30, tzinfo=timezone.utc).timestamp()
        assert agent_is_due(quiet, noon) is False
        assert hourly["cron_expr"] == ""
        assert agent_is_due(hourly, noon) is True
        store.update_agent("recon", {"is_enabled": False})
        skipped = scheduler.tick(store=store, runner=runner, now=noon)
        reasons = {item["agent_id"]: item["reason"] for item in skipped["skipped"]}
        assert reasons.get(quiet["id"]) == "schedule_disabled"
        dispatched_agents = []
        for task_id in skipped["dispatched"]:
            task = store.get_task(task_id)
            assert task is not None
            dispatched_agents.append(task["agent_id"])
        assert quiet["id"] not in dispatched_agents
        assert hourly["id"] in dispatched_agents
    finally:
        store.close()


def test_cancel_stops_tasks_that_have_not_started(argus_home: Path):
    store = _store(argus_home)
    started = threading.Event()
    release = threading.Event()

    async def complete(_model, _messages, _timeout):
        started.set()
        assert release.wait(2)
        return json.dumps(PROTOCOL)

    runner = ArgusRunner(store, complete=complete)
    try:
        batch = runner.launch_batch(
            agent_ids=["recon", "sentinel"],
            scope={"mode": "selected", "project_ids": ["prj-beta"]},
            max_concurrency=1,
            background=True,
        )
        assert started.wait(2)
        cancelled = runner.cancel_batch(batch["id"])
        assert cancelled["status"] == "cancelled"
        release.set()
        wait_for_batch(batch["id"])
        final = store.get_batch(batch["id"])
        assert final is not None
        assert final["status"] == "cancelled"
        tasks = store.list_tasks(batch_id=batch["id"], limit=10)
        assert any(task["status"] == "cancelled" for task in tasks)
    finally:
        release.set()
        wait_for_batch(batch["id"]) if "batch" in locals() else None
        store.close()


def test_legacy_database_migrates_batch_columns(argus_home: Path):
    path = argus_home / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE argus_agents (
            id TEXT PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT '',
            system_prompt TEXT NOT NULL DEFAULT '',
            glyph TEXT NOT NULL DEFAULT '',
            color TEXT NOT NULL DEFAULT '',
            domain TEXT NOT NULL DEFAULT '',
            default_interval_ms INTEGER NOT NULL DEFAULT 0,
            cron_expr TEXT NOT NULL DEFAULT '',
            primary_model TEXT NOT NULL DEFAULT '',
            fallback_model TEXT NOT NULL DEFAULT 'openrouter/auto',
            max_daily_spend_usd REAL NOT NULL DEFAULT 5.0,
            consecutive_failure_limit INTEGER NOT NULL DEFAULT 3,
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            requires_approval INTEGER NOT NULL DEFAULT 0,
            is_enabled INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'idle',
            last_run_at REAL,
            notes TEXT NOT NULL DEFAULT '',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            runtime_config_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE argus_tasks (
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL,
            project_id TEXT,
            prompt TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            requires_approval INTEGER NOT NULL DEFAULT 0,
            model_used TEXT NOT NULL DEFAULT '',
            provider_used TEXT NOT NULL DEFAULT '',
            fallback_used INTEGER NOT NULL DEFAULT 0,
            output_text TEXT NOT NULL DEFAULT '',
            error_text TEXT NOT NULL DEFAULT '',
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            estimated_cost_usd REAL NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            started_at REAL,
            completed_at REAL
        );
        """
    )
    conn.close()
    store = ArgusStore(path)
    try:
        agent_cols = {
            row[1] for row in store._conn.execute("PRAGMA table_info(argus_agents)")
        }
        task_cols = {
            row[1] for row in store._conn.execute("PRAGMA table_info(argus_tasks)")
        }
        tables = {
            row[0]
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {
            "checklist_json",
            "project_scope_json",
            "last_project_cursor",
        } <= agent_cols
        assert {"batch_id", "thinking_summary"} <= task_cols
        assert {"argus_batches", "argus_run_steps", "argus_checklist_results"} <= tables
        store.import_payload(sample_export())
        updated = store.update_agent(
            "recon",
            {
                "checklist_json": [
                    {"id": "c1", "label": "Status is current", "required": True}
                ],
                "project_scope_json": {
                    "mode": "filter",
                    "categories": ["demo"],
                    "tags": [],
                },
            },
        )
        assert updated["checklist"][0]["label"] == "Status is current"
        assert updated["project_scope"]["mode"] == "filter"
        again = ArgusStore(path)
        again.close()
    finally:
        store.close()


def test_batch_http_endpoints_require_auth_and_return_a_trace(client, monkeypatch):
    def _auth() -> dict[str, str]:
        return {"Authorization": f"Bearer {API_KEY}"}

    unauthenticated = [
        ("GET", "/v1/argus/checklist-templates"),
        ("POST", "/v1/argus/batches/estimate"),
        ("POST", "/v1/argus/batches"),
        ("GET", "/v1/argus/batches"),
        ("GET", "/v1/argus/batches/missing"),
        ("POST", "/v1/argus/batches/missing/cancel"),
        ("GET", "/v1/argus/tasks/missing/trace"),
    ]
    for method, path in unauthenticated:
        assert client.request(method, path).status_code == 401

    async def complete(_model, _messages, _timeout):
        return json.dumps(PROTOCOL)

    monkeypatch.setattr("openjarvis.server.argus_runner.complete_model", complete)
    imported = client.post(
        "/v1/argus/import",
        json=sample_export(),
        headers=_auth(),
    )
    assert imported.status_code == 200
    templates = client.get("/v1/argus/checklist-templates", headers=_auth())
    assert templates.status_code == 200
    assert any(item["id"] == "security" for item in templates.json()["templates"])

    patched = client.patch(
        "/v1/argus/agents/recon",
        json={
            "checklist_json": [
                {
                    "id": "c1",
                    "label": "Status is current",
                    "category": "general",
                    "required": True,
                }
            ],
            "project_scope_json": {"mode": "assigned"},
        },
        headers=_auth(),
    )
    assert patched.status_code == 200
    assert patched.json()["checklist"][0]["id"] == "c1"
    assert patched.json()["project_scope"]["mode"] == "assigned"

    estimate = client.post(
        "/v1/argus/batches/estimate",
        json={
            "agent_ids": ["recon", "forge"],
            "scope": {"mode": "selected", "project_ids": ["prj-beta"]},
        },
        headers=_auth(),
    )
    assert estimate.status_code == 200
    body = estimate.json()
    assert body["task_count"] == 2
    assert body["approval_gated_count"] == 1
    assert body["estimated_cost_usd"] > 0

    launched = client.post(
        "/v1/argus/batches",
        json={
            "name": "Fixture batch",
            "agent_ids": ["recon"],
            "scope": {"mode": "selected", "project_ids": ["prj-beta"]},
            "max_concurrency": 9,
            "custom_checklist": [
                {
                    "id": "gen-1",
                    "label": "The venture status is current",
                    "category": "general",
                    "required": True,
                }
            ],
        },
        headers=_auth(),
    )
    assert launched.status_code == 200
    batch_id = launched.json()["id"]
    assert launched.json()["max_concurrency"] == 4
    wait_for_batch(batch_id)
    detail = client.get(f"/v1/argus/batches/{batch_id}", headers=_auth())
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["status"] == "completed"
    assert payload["checklist_summary"]["pass"] >= 1
    assert payload["spend"]["actual_cost_usd"] >= 0
    task_id = payload["tasks"][0]["id"]
    trace = client.get(f"/v1/argus/tasks/{task_id}/trace", headers=_auth())
    assert trace.status_code == 200
    traced = trace.json()
    assert traced["thinking_steps"][0]["phase"] == "plan"
    assert traced["checklist_results"][0]["status"] == "pass"
    assert traced["findings"][0]["priority"] == "P1"

    cancelled = client.post(
        "/v1/argus/batches",
        json={
            "agent_ids": ["forge"],
            "scope": {"mode": "selected", "project_ids": ["prj-alpha"]},
        },
        headers=_auth(),
    )
    assert cancelled.status_code == 200
    batch = cancelled.json()
    wait_for_batch(batch["id"], timeout=2)
    response = client.post(f"/v1/argus/batches/{batch['id']}/cancel", headers=_auth())
    assert response.status_code == 409
    listed = client.get("/v1/argus/batches", headers=_auth())
    assert listed.status_code == 200
    assert any(item["id"] == batch_id for item in listed.json()["batches"])
