"""Server-side SQLite threads: sync, branch, and WAL."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from openjarvis.server.auth_middleware import AuthMiddleware  # noqa: E402
from openjarvis.server.thread_routes import router as thread_router  # noqa: E402
from openjarvis.server.thread_store import (  # noqa: E402
    get_thread_store,
    reset_thread_store,
)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    reset_thread_store()
    app = FastAPI()
    app.include_router(thread_router)
    app.add_middleware(AuthMiddleware, api_key="oj_sk_test123")
    with TestClient(app) as test_client:
        yield test_client
    reset_thread_store()


def _auth(client: TestClient):
    client.headers.update({"Authorization": "Bearer oj_sk_test123"})


def test_threads_require_auth_then_round_trip(client, tmp_path):
    assert client.get("/api/threads").status_code == 401
    _auth(client)

    created = client.post("/api/threads", json={"id": "thread1", "title": "Plan"})
    assert created.status_code == 200
    assert created.json()["id"] == "thread1"

    posted = client.post(
        "/api/threads/thread1/messages",
        json={"id": "m1", "role": "user", "content": "Compare the three"},
    )
    assert posted.status_code == 200
    assert posted.json()["messages"][0]["content"] == "Compare the three"

    listed = client.get("/api/threads")
    assert listed.status_code == 200
    assert listed.json()["threads"][0]["message_count"] == 1

    fetched = client.get("/api/threads/thread1")
    assert fetched.json()["messages"][0]["id"] == "m1"

    store = get_thread_store()
    assert store.journal_mode().lower() == "wal"
    assert store.path == tmp_path / "threads.db"


def test_branch_keeps_parent_and_commits_choice(client):
    _auth(client)
    client.post("/api/threads", json={"id": "parent", "title": "Draft"})
    client.post(
        "/api/threads/parent/messages",
        json={"id": "user1", "role": "user", "content": "Explain WAL"},
    )
    client.post(
        "/api/threads/parent/messages",
        json={
            "id": "gpt",
            "role": "assistant",
            "content": "GPT answer",
            "model": "gpt-4o",
        },
    )

    branched = client.post(
        "/api/threads/parent/branch",
        json={
            "message_id": "user1",
            "message": {
                "role": "assistant",
                "content": "Claude answer",
                "model": "claude-sonnet-4-6",
            },
        },
    )
    assert branched.status_code == 200
    body = branched.json()
    assert body["parent_id"] == "parent"
    assert [message["content"] for message in body["messages"]] == [
        "Explain WAL",
        "Claude answer",
    ]
    assert body["id"] != "parent"

    parent = client.get("/api/threads/parent").json()
    assert [message["content"] for message in parent["messages"]] == [
        "Explain WAL",
        "GPT answer",
    ]

    deleted = client.delete(f"/api/threads/{body['id']}")
    assert deleted.status_code == 204
    assert client.get(f"/api/threads/{body['id']}").status_code == 404
    assert client.get("/api/threads/parent").status_code == 200


def test_duplicate_message_id_is_idempotent(client):
    _auth(client)
    client.post("/api/threads", json={"id": "t"})
    first = client.post(
        "/api/threads/t/messages",
        json={"id": "same", "role": "user", "content": "once"},
    )
    second = client.post(
        "/api/threads/t/messages",
        json={"id": "same", "role": "user", "content": "twice"},
    )
    assert first.status_code == 200
    assert len(second.json()["messages"]) == 1
    assert second.json()["messages"][0]["content"] == "once"
