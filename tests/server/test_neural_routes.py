"""GET /v1/neural/topology: auth, live graph shape, and sparse project edges."""

from __future__ import annotations

from collections import Counter

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.argus_store import get_argus_store
from openjarvis.server.auth_middleware import AuthMiddleware
from openjarvis.server.brain_store import BrainStore, reset_brain_store
from openjarvis.server.neural_routes import register_neural_routes
from openjarvis.server.neural_topology import build_project_edges
from tests.server.argus_support import sample_export

API_KEY = "test-neural-key"
_EDGE_KINDS = {
    "brain_db",
    "agent_brain",
    "agent_project",
    "project_brain",
    "project_project",
}


@pytest.fixture
def client(argus_home):
    reset_brain_store()
    argus = get_argus_store()
    argus.import_payload(sample_export(autonomy=True), preserve_autonomy=False)
    argus.create_project(
        {
            "id": "prj-gamma",
            "slug": "sample-gamma",
            "name": "Sample Gamma",
            "category": "lab",
            "description": "Third synthetic venture.",
            "url": "https://example.test/gamma",
            "health_score": 51,
            "is_active": True,
            "tags": ["signal"],
        }
    )
    running = argus.create_task(
        agent_id="agt-recon",
        project_id="prj-beta",
        prompt="UNLISTED-PROMPT-TOKEN recon",
        status="running",
        requires_approval=False,
    )
    argus.update_task(running["id"], started_at=1_700_000_100.0)
    argus.create_task(
        agent_id="agt-forge",
        project_id="prj-alpha",
        prompt="UNLISTED-PROMPT-TOKEN forge",
        status="pending_approval",
        requires_approval=True,
    )
    done = argus.create_task(
        agent_id="agt-sentinel",
        project_id="prj-alpha",
        prompt="UNLISTED-PROMPT-TOKEN sentinel",
        status="completed",
        requires_approval=False,
    )
    argus.update_task(
        done["id"],
        started_at=1_700_000_050.0,
        completed_at=1_700_000_080.0,
    )
    argus.touch_agent_schedule("agt-sentinel")
    argus.add_spend(
        agent_id="agt-sentinel",
        task_id=done["id"],
        model="fixture-model",
        provider="fixture",
        input_tokens=12,
        output_tokens=8,
        cost_usd=1.25,
    )
    brain = BrainStore(argus_home)
    try:
        brain.update_settings(
            {
                "auto_recall_chat": True,
                "auto_recall_argus": True,
                "auto_store_argus": True,
            }
        )
        brain.create_note(
            title="Sample Alpha",
            body="UNLISTED-NOTE-BODY linked to [[Sample Beta]].",
            type="venture",
            folder="ventures",
            slug="ventures/sample-alpha",
            tags=["sample", "signal"],
        )
        brain.create_note(
            title="Sample Beta",
            body="UNLISTED-NOTE-BODY paired with [[Sample Alpha]].",
            type="venture",
            folder="ventures",
            slug="ventures/sample-beta",
            tags=["sample", "signal"],
        )
    finally:
        brain.close()
    reset_brain_store()

    app = FastAPI()
    register_neural_routes(app)
    app.add_middleware(AuthMiddleware, api_key=API_KEY)
    with TestClient(app) as http:
        yield http
    reset_brain_store()


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {API_KEY}"}


def _kinds(body: dict) -> set[str]:
    return {edge["kind"] for edge in body["edges"]}


def _walk_keys(value, found: set[str]) -> None:
    if isinstance(value, dict):
        found.update(str(key) for key in value)
        for item in value.values():
            _walk_keys(item, found)
    elif isinstance(value, list):
        for item in value:
            _walk_keys(item, found)


def test_topology_requires_auth_and_returns_a_live_graph(client):
    assert client.get("/v1/neural/topology").status_code == 401

    response = client.get("/v1/neural/topology", headers=_auth())
    assert response.status_code == 200
    body = response.json()

    core = body["core"]
    assert core["id"] == "central-brain"
    assert core["note_count"] == 2
    assert core["wikilink_count"] >= 1
    assert core["tag_count"] >= 1
    assert core["active_recall"] is True
    assert core["autonomy_enabled"] is False
    assert core["today_spend_usd"] == pytest.approx(1.25)
    assert core["budget_usd"] == pytest.approx(15)

    databases = {item["id"]: item for item in body["databases"]}
    assert set(databases) == {
        "brain-sqlite",
        "fts5-index",
        "argus-store",
        "vault-markdown",
    }
    assert databases["brain-sqlite"]["count"] == 2
    assert databases["brain-sqlite"]["health"] == "ok"
    assert databases["fts5-index"]["health"] == "ok"
    assert databases["fts5-index"]["count"] == 2
    assert databases["vault-markdown"]["count"] == 2
    assert databases["argus-store"]["health"] == "ok"
    assert databases["argus-store"]["count"] == 3

    agents = {item["codename"]: item for item in body["agents"]}
    assert set(agents) == {"sentinel", "forge", "recon"}
    assert agents["recon"]["status"] == "running"
    assert agents["recon"]["recent_task_status"] == "running"
    assert agents["forge"]["status"] == "pending_approval"
    assert agents["forge"]["requires_approval"] is True
    assert agents["sentinel"]["status"] == "recent"
    assert agents["sentinel"]["recent_task_status"] == "completed"
    assert agents["sentinel"]["model"] == "claude-sonnet-4-6"
    assert agents["sentinel"]["assigned_count"] == 1
    assert agents["sentinel"]["is_enabled"] is True
    for agent in body["agents"]:
        assert {"id", "codename", "role", "model", "last_run_at"} <= set(agent)

    projects = {item["slug"]: item for item in body["projects"]}
    assert projects["sample-alpha"]["brain_note_path"] == "ventures/sample-alpha"
    assert projects["sample-beta"]["brain_note_path"] == "ventures/sample-beta"
    assert projects["sample-gamma"]["brain_note_path"] is None
    assert projects["sample-alpha"]["assigned_agent_count"] == 2
    assert projects["sample-alpha"]["category"] == "demo"
    assert "sample" in projects["sample-alpha"]["tags"]
    assert projects["sample-alpha"]["is_active"] is True
    assert projects["sample-alpha"]["url"] == "https://example.test/alpha"
    assert projects["sample-alpha"]["health_score"] == 82
    assert projects["sample-alpha"]["recent_activity_score"] > 0
    assert projects["sample-gamma"]["name"] == "Sample Gamma"

    assert _kinds(body) == _EDGE_KINDS
    brain_db = [edge for edge in body["edges"] if edge["kind"] == "brain_db"]
    assert {edge["target"] for edge in brain_db} == set(databases)
    assert all(edge["source"] == "central-brain" for edge in brain_db)
    assert all(edge["active"] is True and edge["energy"] == 1 for edge in brain_db)

    agent_brain = [edge for edge in body["edges"] if edge["kind"] == "agent_brain"]
    assert {edge["source"] for edge in agent_brain} == {
        agent["id"] for agent in body["agents"]
    }
    recon_id = agents["recon"]["id"]
    recon_links = [
        edge
        for edge in agent_brain
        if edge["source"] == recon_id and edge["target"] == "central-brain"
    ]
    assert recon_links[0]["energy"] == 1

    pair = [
        edge
        for edge in body["edges"]
        if edge["kind"] == "agent_project"
        and edge["source"] == recon_id
        and edge["target"] == "prj-beta"
    ]
    assert pair and pair[0]["energy"] == 1
    forge_pair = [
        edge
        for edge in body["edges"]
        if edge["kind"] == "agent_project" and edge["source"] == agents["forge"]["id"]
    ]
    assert forge_pair and forge_pair[0]["energy"] >= 0.8

    linked = {
        edge["source"] for edge in body["edges"] if edge["kind"] == "project_brain"
    }
    assert linked == {"prj-alpha", "prj-beta"}
    project_pairs = {
        tuple(sorted((edge["source"], edge["target"])))
        for edge in body["edges"]
        if edge["kind"] == "project_project"
    }
    assert ("prj-alpha", "prj-beta") in project_pairs

    feed = body["activity_feed"]
    assert 1 <= len(feed) <= 10
    kinds = {item["kind"] for item in feed}
    assert "task_running" in kinds
    assert "pending_approval" in kinds
    assert "brain_update" in kinds or "task_completed" in kinds
    assert all({"id", "kind", "title", "at", "node_id"} <= set(item) for item in feed)

    raw = response.text
    keys: set[str] = set()
    _walk_keys(body, keys)
    assert "system_prompt" not in keys
    assert "prompt" not in keys
    assert "output_text" not in keys
    assert "UNLISTED-PROMPT-TOKEN" not in raw
    assert "UNLISTED-NOTE-BODY" not in raw
    assert "Report only issues" not in raw


def test_project_project_edges_stay_under_the_degree_cap():
    projects = [
        {
            "id": f"prj-{index}",
            "category": "lab",
            "tags": ["signal"],
            "recent_activity_score": 0,
        }
        for index in range(12)
    ]
    clique = [
        (f"prj-{left}", f"prj-{right}")
        for left in range(12)
        for right in range(left + 1, 12)
    ]
    edges = build_project_edges(projects, wikilinks=clique)
    assert len(edges) <= 64
    assert len(edges) < len(clique)
    degree: Counter[str] = Counter()
    for edge in edges:
        assert edge["kind"] == "project_project"
        degree[edge["source"]] += 1
        degree[edge["target"]] += 1
    assert max(degree.values()) <= 4
