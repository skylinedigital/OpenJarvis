"""Argus HTTP API: auth, idempotent import, and operator controls."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.argus_routes import register_argus_routes, router
from openjarvis.server.auth_middleware import AuthMiddleware
from openjarvis.server.auth_session import sign_session
from tests.server.argus_support import sample_export

API_KEY = "test-argus-key"


@pytest.fixture
def client(argus_home):
    app = FastAPI()
    app.include_router(router)
    app.add_middleware(AuthMiddleware, api_key=API_KEY)
    with TestClient(app) as http:
        yield http


def _auth(extra: dict | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {API_KEY}"}
    if extra:
        headers.update(extra)
    return headers


def test_routes_require_bearer_or_session_and_reject_cross_origin_writes(client):
    assert client.get("/v1/argus/summary").status_code == 401
    assert client.post("/v1/argus/import", json=sample_export()).status_code == 401

    allowed = client.get("/v1/argus/summary", headers=_auth())
    assert allowed.status_code == 200
    assert allowed.json()["autonomy_enabled"] is False

    token = sign_session(API_KEY)
    cookie = {"oj_session": token}
    assert client.get("/v1/argus/summary", cookies=cookie).status_code == 200
    denied = client.post(
        "/v1/argus/import",
        json=sample_export(),
        cookies=cookie,
    )
    assert denied.status_code == 403
    assert denied.json()["detail"] == "Origin not allowed"

    allowed_write = client.post(
        "/v1/argus/import",
        json=sample_export(autonomy=True),
        cookies=cookie,
        headers={"Origin": "http://testserver", "Host": "testserver"},
    )
    assert allowed_write.status_code == 200
    assert allowed_write.json()["autonomy_enabled"] is False
    assert allowed_write.json()["agents"] == 3


def test_import_is_idempotent_and_models_stay_editable(client):
    first = client.post(
        "/v1/argus/import",
        json=sample_export(autonomy=True),
        headers=_auth(),
    )
    assert first.status_code == 200
    body = first.json()
    assert body["projects"] == 2
    assert body["assignments"] == 3
    assert body["autonomy_enabled"] is False

    agents = client.get("/v1/argus/agents", headers=_auth()).json()["agents"]
    by_slug = {agent["slug"]: agent for agent in agents}
    assert by_slug["sentinel"]["primary_model"] == "claude-sonnet-4-6"
    assert by_slug["forge"]["requires_approval"] is True
    assert by_slug["forge"]["primary_model"] == "gpt-4o"
    assert by_slug["recon"]["primary_model"] == "gemini-3.1-flash-lite"
    assert by_slug["recon"]["fallback_model"] == "openrouter/auto"

    payload = sample_export(autonomy=True)
    payload["agents"][2]["name"] = "Sample Recon Revised"
    second = client.post("/v1/argus/import", json=payload, headers=_auth())
    assert second.status_code == 200
    again = client.get("/v1/argus/agents", headers=_auth()).json()["agents"]
    assert len(again) == 3
    revised = next(agent for agent in again if agent["slug"] == "recon")
    assert revised["name"] == "Sample Recon Revised"

    patched = client.patch(
        f"/v1/argus/agents/{revised['id']}",
        json={
            "primary_model": "gpt-4o-mini",
            "fallback_model": "openrouter/auto",
            "max_daily_spend_usd": 0.25,
            "requires_approval": True,
            "cron_expr": "0 7 * * *",
            "is_enabled": False,
            "system_prompt": "Edited from the control plane.",
        },
        headers=_auth(),
    )
    assert patched.status_code == 200
    saved = patched.json()
    assert saved["primary_model"] == "gpt-4o-mini"
    assert saved["requires_approval"] is True
    assert saved["cron_expr"] == "0 7 * * *"
    assert saved["is_enabled"] is False
    assert saved["system_prompt"] == "Edited from the control plane."

    settings = client.patch(
        "/v1/argus/settings",
        json={"autonomy_enabled": True, "global_daily_budget_usd": 8},
        headers=_auth({"X-OpenJarvis-Confirm": "confirm-guardrail-change"}),
    )
    assert settings.status_code == 200
    assert settings.json()["values"]["autonomy_enabled"] is True
    assert settings.json()["values"]["global_daily_budget_usd"] == 8
    summary = client.get("/v1/argus/summary", headers=_auth()).json()
    assert summary["autonomy_enabled"] is True
    assert summary["active_ventures"] == 2


def test_manual_run_approval_cancel_and_findings(client, monkeypatch):
    calls: list[str] = []

    async def complete(model, _messages, _timeout):
        calls.append(model)
        return (
            "Reviewed the fixture.\n\n"
            '{"findings":[{"priority":"P2","title":"Sample note",'
            '"summary":"Nothing urgent in the fixture."}]}'
        )

    monkeypatch.setattr(
        "openjarvis.server.argus_runner.complete_model",
        complete,
    )
    assert (
        client.post(
            "/v1/argus/import",
            json=sample_export(),
            headers=_auth(),
        ).status_code
        == 200
    )
    recon = client.post(
        "/v1/argus/agents/recon/run",
        json={"project_id": "prj-beta"},
        headers=_auth(),
    )
    assert recon.status_code == 200
    assert recon.json()["status"] == "completed"
    assert recon.json()["fallback_used"] is False
    assert calls == ["gemini-3.1-flash-lite"]

    forge = client.post("/v1/argus/agents/forge/run", json={}, headers=_auth())
    assert forge.status_code == 200
    assert forge.json()["status"] == "pending_approval"
    assert calls == ["gemini-3.1-flash-lite"]

    approved = client.post(
        f"/v1/argus/tasks/{forge.json()['id']}/approve",
        headers=_auth(),
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "completed"
    assert calls[-1] == "gpt-4o"

    waiting = client.post("/v1/argus/agents/forge/run", json={}, headers=_auth())
    cancelled = client.post(
        f"/v1/argus/tasks/{waiting.json()['id']}/cancel",
        headers=_auth(),
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    findings = client.get("/v1/argus/findings", headers=_auth()).json()["findings"]
    assert findings
    updated = client.patch(
        f"/v1/argus/findings/{findings[0]['id']}",
        json={"status": "acknowledged"},
        headers=_auth(),
    )
    assert updated.status_code == 200
    assert updated.json()["status"] == "acknowledged"

    created = client.post(
        "/v1/argus/projects",
        json={
            "name": "Sample Gamma",
            "category": "lab",
            "description": "Added in test.",
        },
        headers=_auth(),
    )
    assert created.status_code == 200
    assert created.json()["slug"] == "sample-gamma"


def test_seed_file_imports_on_startup_with_autonomy_forced_off(argus_home):
    payload = sample_export(autonomy=True)
    (argus_home / "argus_seed.json").write_text(json.dumps(payload), encoding="utf-8")
    from openjarvis.core.config import JarvisConfig
    from openjarvis.server.app import create_app

    cfg = JarvisConfig()
    cfg.analytics.enabled = False
    cfg.traces.enabled = False
    cfg.security.enabled = False
    app = create_app(MagicMock(), "test-model", config=cfg, api_key=API_KEY)
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/v1/argus/summary" in paths
    assert "/v1/argus/import" in paths
    with TestClient(app) as http:
        denied = http.get("/v1/argus/summary")
        assert denied.status_code == 401
        summary = http.get("/v1/argus/summary", headers=_auth())
        assert summary.status_code == 200
        body = summary.json()
        assert body["autonomy_enabled"] is False
        assert body["agents"] == 3
        assert body["active_ventures"] == 2


def test_register_helper_is_idempotent():
    app = FastAPI()
    register_argus_routes(app)
    register_argus_routes(app)
    matches = [
        route
        for route in app.routes
        if getattr(route, "path", "") == "/v1/argus/summary"
    ]
    assert len(matches) == 1
