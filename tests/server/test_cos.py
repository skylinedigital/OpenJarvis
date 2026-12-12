"""Master CoS: auth, briefs, delegation cost, gated dispatch, and decisions."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.argus_routes import router as argus_router
from openjarvis.server.argus_runner import ArgusRunner
from openjarvis.server.argus_store import get_argus_store
from openjarvis.server.auth_middleware import AuthMiddleware
from openjarvis.server.cos_routes import router
from openjarvis.server.cos_store import CosStore
from tests.server.argus_support import sample_export

API_KEY = "test-cos-key"


@pytest.fixture
def cos_home(argus_home, monkeypatch):
    from openjarvis.server.brain_store import reset_brain_store
    from openjarvis.server.cos_store import reset_cos_store

    reset_cos_store()
    reset_brain_store()
    monkeypatch.setattr(
        "openjarvis.server.cos_orchestrator.model_is_configured",
        lambda _model: False,
    )
    yield argus_home
    reset_cos_store()
    reset_brain_store()


@pytest.fixture
def client(cos_home):
    app = FastAPI()
    app.include_router(argus_router)
    app.include_router(router)
    app.add_middleware(AuthMiddleware, api_key=API_KEY)
    with TestClient(app) as http:
        yield http


def _auth(extra: dict | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {API_KEY}"}
    if extra:
        headers.update(extra)
    return headers


def _import(client: TestClient) -> None:
    response = client.post(
        "/v1/argus/import",
        json=sample_export(),
        headers=_auth(),
    )
    assert response.status_code == 200


def _completion_from_prompt(prompt: str) -> str:
    results = []
    for line in prompt.splitlines():
        if not line.startswith("- [") or "] (" not in line:
            continue
        item_id = line.split("]", 1)[0][3:].strip()
        label = line.split(") ", 1)[-1].strip()
        results.append(
            {
                "item_id": item_id,
                "label": label,
                "status": "pass",
                "evidence": "Fixture ok.",
                "recommendation": "",
            }
        )
    return json.dumps(
        {
            "thinking_steps": [
                {
                    "phase": "checklist",
                    "title": "Reviewed the fixture",
                    "reasoning": "Each checklist item passed in the fixture.",
                    "status": "completed",
                }
            ],
            "checklist_results": results,
            "summary": "Fixture review completed.",
            "findings": [
                {
                    "priority": "P2",
                    "title": "Sample note",
                    "summary": "Nothing urgent in the fixture.",
                    "recommendation": "None.",
                }
            ],
        }
    )


@pytest.fixture
def model_calls(monkeypatch):
    calls: list[str] = []

    async def complete(model, messages, _timeout):
        calls.append(model)
        prompt = messages[-1].content or ""
        return _completion_from_prompt(prompt)

    monkeypatch.setattr(
        "openjarvis.server.argus_runner.complete_model",
        complete,
    )
    return calls


def test_store_is_wal_and_config_is_a_singleton(cos_home):
    store = CosStore(cos_home / "cos.db")
    try:
        assert store.journal_mode() == "wal"
        config = store.get_config()
        assert config["codename"] == "MASTER_COS"
        assert config["title"] == "Chief of Staff"
        assert config["model"] == "claude-sonnet-4-6"
        assert config["fallback_model"] == "openrouter/auto"
        assert config["daily_budget_usd"] == 5.0
        again = CosStore(cos_home / "cos.db")
        try:
            assert again.get_config()["codename"] == "MASTER_COS"
        finally:
            again.close()
    finally:
        store.close()


def test_routes_require_auth_and_config_round_trip(client):
    assert client.get("/v1/cos/summary").status_code == 401
    assert (
        client.post("/v1/cos/directives", json={"directive": "Check QA"}).status_code
        == 401
    )

    allowed = client.get("/v1/cos/summary", headers=_auth())
    assert allowed.status_code == 200
    body = allowed.json()
    assert body["codename"] == "MASTER_COS"
    assert body["title"] == "Chief of Staff"
    assert body["argus"]["autonomy_enabled"] is False

    patched = client.patch(
        "/v1/cos/config",
        json={
            "model": "gpt-4o-mini",
            "fallback_model": "openrouter/auto",
            "system_prompt": "Coordinate the fixture portfolio.",
            "daily_budget_usd": 3.5,
            "brief_focus": "Fixture priorities only.",
        },
        headers=_auth(),
    )
    assert patched.status_code == 200
    saved = patched.json()
    assert saved["codename"] == "MASTER_COS"
    assert saved["model"] == "gpt-4o-mini"
    assert saved["daily_budget_usd"] == 3.5
    assert saved["system_prompt"] == "Coordinate the fixture portfolio."
    assert (
        client.get("/v1/cos/config", headers=_auth()).json()["model"] == "gpt-4o-mini"
    )


def test_brief_is_deterministic_and_syncs_to_the_brain(client):
    _import(client)
    sentinel = next(
        agent
        for agent in get_argus_store().list_agents()
        if agent["slug"] == "sentinel"
    )
    project = get_argus_store().list_projects()[0]
    get_argus_store().add_finding(
        agent_id=sentinel["id"],
        project_id=project["id"],
        task_id=None,
        priority="P0",
        title="Sample outage",
        summary="Fixture critical signal.",
    )
    created = client.post(
        "/v1/cos/briefs/generate",
        json={"period": "on_demand"},
        headers=_auth(),
    )
    assert created.status_code == 200
    brief = created.json()
    assert brief["period"] == "on_demand"
    assert "Sample outage" in brief["summary_markdown"]
    assert "Structured locally with no model spend." in brief["summary_markdown"]
    assert brief["metrics"]["open_p0"] == 1
    assert brief["metrics"]["source"] == "deterministic"
    assert brief["top_priorities"][0]["title"] == "Sample outage"
    assert brief["brain_note_path"]
    note = open(brief["brain_note_path"], encoding="utf-8").read()
    assert "Sample outage" in note
    assert "/brain/cos/" in brief["brain_note_path"].replace("\\", "/")
    listed = client.get("/v1/cos/briefs", headers=_auth())
    assert listed.status_code == 200
    assert listed.json()["briefs"][0]["id"] == brief["id"]


def test_brief_uses_fallback_model_when_the_primary_fails(client, monkeypatch):
    _import(client)
    seen: list[str] = []

    def configured(_model: str) -> bool:
        return True

    async def complete(model, _messages, _timeout):
        seen.append(model)
        if model.startswith("claude"):
            raise ValueError("provider down")
        return "Fallback narrative for the fixture."

    monkeypatch.setattr(
        "openjarvis.server.cos_orchestrator.model_is_configured",
        configured,
    )
    monkeypatch.setattr(
        "openjarvis.server.cos_orchestrator.complete_cos_model",
        complete,
    )
    created = client.post("/v1/cos/briefs/generate", json={}, headers=_auth())
    assert created.status_code == 200
    body = created.json()["summary_markdown"]
    assert "Fallback narrative for the fixture." in body
    assert "Structured locally with no model spend." not in body
    assert seen == ["claude-sonnet-4-6", "openrouter/auto"]


def test_directive_plan_uses_the_argus_cost_estimator(client):
    _import(client)
    planned = client.post(
        "/v1/cos/directives",
        json={
            "directive": (
                "Audit all recently launched sites for SEO, QA, and compliance issues"
            ),
        },
        headers=_auth(),
    )
    assert planned.status_code == 200
    body = planned.json()
    assert body["status"] == "awaiting_confirmation"
    codenames = {step["agent_codename"] for step in body["plan"]}
    assert "RECON" in codenames
    assert "SENTINEL" in codenames
    assert "FORGE" not in codenames
    assert body["estimated_cost_usd"] > 0
    assert "Structured locally with no model spend." in body["reasoning"]
    runner = ArgusRunner(get_argus_store())
    for step in body["plan"]:
        assert step["scope_mode"] == "all_active"
        assert step["task_count"] == 2
        assert step["approval_gated_count"] == 0
        filtered = step["scope_mode"] == "filter"
        estimate = runner.estimate_batch(
            [step["agent_id"]],
            {
                "mode": step["scope_mode"],
                "project_ids": step["project_ids"]
                if step["scope_mode"] == "selected"
                else [],
                "categories": step["categories"] if filtered else [],
                "tags": step["tags"] if filtered else [],
            },
        )
        assert step["task_count"] == estimate["task_count"]
        assert step["approval_gated_count"] == estimate["approval_gated_count"]
        assert step["estimated_cost_usd"] == estimate["estimated_cost_usd"]
    joined = " ".join(" ".join(step["checklist_override"]) for step in body["plan"])
    assert "Title and meta description" in joined
    assert "Primary user flow" in joined
    assert "Privacy notice" in joined
    assert client.get("/v1/argus/tasks", headers=_auth()).json()["tasks"] == []

    created = client.post(
        "/v1/argus/projects",
        json={
            "name": "Sample Ledger",
            "category": "fintech",
            "description": "Synthetic ledger used by the planner.",
            "tags": ["ledger"],
        },
        headers=_auth(),
    )
    assert created.status_code == 200
    ledger_id = created.json()["id"]

    scoped = client.post(
        "/v1/cos/directives",
        json={
            "directive": "Check security and analytics across our fintech projects",
        },
        headers=_auth(),
    )
    assert scoped.status_code == 200
    fintech = scoped.json()
    assert fintech["plan"]
    assert {step["scope_mode"] for step in fintech["plan"]} == {"filter"}
    for step in fintech["plan"]:
        assert step["project_ids"] == [ledger_id]
        assert "fintech" in [item.lower() for item in step["categories"]]


def test_execute_parks_gated_work_and_decisions_delegate_to_argus(
    client,
    model_calls,
):
    _import(client)
    planned = client.post(
        "/v1/cos/directives",
        json={"directive": "Deploy the sample sites", "auto_execute": False},
        headers=_auth(),
    )
    assert planned.status_code == 200
    directive = planned.json()
    assert directive["status"] == "awaiting_confirmation"
    assert directive["plan"][0]["agent_codename"] == "FORGE"
    assert directive["plan"][0]["task_count"] == 2
    assert directive["plan"][0]["approval_gated_count"] == 2
    assert model_calls == []

    dispatched = client.post(
        f"/v1/cos/directives/{directive['id']}/execute",
        headers=_auth(),
    )
    assert dispatched.status_code == 200
    running = dispatched.json()
    assert running["status"] == "executing"
    assert running["batch_ids"]
    assert model_calls == []
    assert "did not approve" in running["reasoning"].lower()
    tasks = client.get("/v1/argus/tasks", headers=_auth()).json()["tasks"]
    assert len(tasks) == 2
    assert {task["status"] for task in tasks} == {"pending_approval"}

    again = client.post(
        f"/v1/cos/directives/{directive['id']}/execute",
        headers=_auth(),
    )
    assert again.status_code == 200
    assert again.json()["batch_ids"] == running["batch_ids"]
    assert len(client.get("/v1/argus/tasks", headers=_auth()).json()["tasks"]) == 2

    decisions = client.get("/v1/cos/decisions", headers=_auth()).json()["decisions"]
    approvals = [item for item in decisions if item["kind"] == "approval"]
    assert len(approvals) == 2
    assert {item["agent_codename"] for item in approvals} == {"FORGE"}
    assert any(item["kind"] == "directive" for item in decisions) is False

    approved = client.post(
        f"/v1/cos/decisions/{approvals[0]['task_id']}/approve",
        headers=_auth(),
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "completed"
    assert model_calls == ["gpt-4o"]

    rejected = client.post(
        f"/v1/cos/decisions/{approvals[1]['task_id']}/reject",
        headers=_auth(),
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "cancelled"
    assert model_calls == ["gpt-4o"]

    report = client.post(
        f"/v1/cos/directives/{directive['id']}/synthesize",
        headers=_auth(),
    )
    assert report.status_code == 200
    finished = report.json()
    assert finished["status"] in {"completed", "partial"}
    assert (
        "Executive" in finished["executive_summary"]
        or "Directive:" in finished["executive_summary"]
    )
    assert finished["brain_note_path"]
    note = open(finished["brain_note_path"], encoding="utf-8").read()
    assert "Deploy the sample sites" in note
    assert "pass" in note


def test_ungated_batches_run_and_budget_caps_stop_dispatch(client, model_calls):
    _import(client)
    planned = client.post(
        "/v1/cos/directives",
        json={
            "directive": "Check QA for the sample sites",
            "auto_execute": True,
        },
        headers=_auth(),
    )
    assert planned.status_code == 200
    body = planned.json()
    assert body["status"] == "executing"
    assert body["plan"][0]["agent_codename"] == "RECON"
    assert body["plan"][0]["approval_gated_count"] == 0
    assert model_calls == ["gemini-3.1-flash-lite", "gemini-3.1-flash-lite"]
    assert body["batches"][0]["checklist_summary"]["pass"] > 0

    report = client.post(
        f"/v1/cos/directives/{body['id']}/synthesize",
        headers=_auth(),
    )
    assert report.status_code == 200
    assert report.json()["status"] == "completed"
    assert "Sample note" in report.json()["executive_summary"]

    get_argus_store().update_settings({"global_daily_budget_usd": 0})
    blocked = client.post(
        "/v1/cos/directives",
        json={"directive": "Check QA for the sample sites", "auto_execute": True},
        headers=_auth(),
    )
    assert blocked.status_code == 200
    stopped = blocked.json()
    assert stopped["status"] == "failed"
    assert stopped["batches"][0]["status"] == "stopped_budget"
    assert model_calls == ["gemini-3.1-flash-lite", "gemini-3.1-flash-lite"]
    decisions = client.get("/v1/cos/decisions", headers=_auth()).json()["decisions"]
    assert any(
        item["kind"] == "budget" and item["scope"] == "global" for item in decisions
    )


def test_cancel_stops_a_waiting_directive_and_child_tasks(client, model_calls):
    _import(client)
    planned = client.post(
        "/v1/cos/directives",
        json={"directive": "Deploy the sample sites", "auto_execute": True},
        headers=_auth(),
    )
    assert planned.status_code == 200
    directive_id = planned.json()["id"]
    assert planned.json()["status"] == "executing"
    cancelled = client.post(
        f"/v1/cos/directives/{directive_id}/cancel",
        headers=_auth(),
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    tasks = client.get("/v1/argus/tasks", headers=_auth()).json()["tasks"]
    assert tasks
    assert {task["status"] for task in tasks} == {"cancelled"}
    assert model_calls == []
    missing = client.get("/v1/cos/directives/missing", headers=_auth())
    assert missing.status_code == 404
