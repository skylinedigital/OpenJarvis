"""Vault roundtrip, path safety, recall, Argus sync, and /v1/brain auth."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from openjarvis.server.auth_middleware import AuthMiddleware  # noqa: E402
from openjarvis.server.auth_session import sign_session  # noqa: E402
from openjarvis.server.brain_routes import router as brain_router  # noqa: E402
from openjarvis.server.brain_store import (  # noqa: E402
    BrainPathError,
    BrainStore,
    apply_chat_recall,
    reset_brain_store,
    split_frontmatter,
)
from openjarvis.server.models import ChatMessage  # noqa: E402
from tests.server.argus_support import sample_export  # noqa: E402

API_KEY = "oj_sk_brain_test"


@pytest.fixture
def brain(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    reset_brain_store()
    store = BrainStore(tmp_path)
    try:
        yield store
    finally:
        store.close()
        reset_brain_store()


def test_frontmatter_roundtrip_and_inline_tags(brain, tmp_path):
    note = brain.create_note(
        title="Decision Log",
        body="Choose the fixture path.\n\nTagged #signal in prose.",
        type="decision",
        folder="decisions",
        tags=["ops"],
        aliases=["the log"],
        source="manual",
        pinned=True,
    )
    text = (tmp_path / "brain" / "decisions" / "decision-log.md").read_text(
        encoding="utf-8"
    )
    meta, body = split_frontmatter(text)
    assert meta["id"] == note["id"]
    assert meta["slug"] == "decisions/decision-log"
    assert meta["title"] == "Decision Log"
    assert meta["type"] == "decision"
    assert meta["folder"] == "decisions"
    assert meta["tags"] == ["ops"]
    assert meta["aliases"] == ["the log"]
    assert meta["source"] == "manual"
    assert meta["pinned"] is True
    assert "Choose the fixture path." in body
    again = BrainStore(tmp_path)
    try:
        stored = again.get_note("decisions/decision-log")
        assert stored is not None
        assert stored["pinned"] is True
        assert stored["aliases"] == ["the log"]
        tagged = again.list_notes(tag="signal")
        assert [item["slug"] for item in tagged] == ["decisions/decision-log"]
    finally:
        again.close()


def test_path_traversal_and_symlink_escape(brain, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("top secret fixture", encoding="utf-8")
    for slug in (
        "../secret",
        "/etc/passwd",
        "notes/../../outside",
        "notes/../secret",
        "notes\\..\\secret",
        ".hidden/note",
    ):
        with pytest.raises(BrainPathError):
            brain.create_note(title="nope", body="x", slug=slug)
    (brain.vault / "leak.md").symlink_to(outside / "secret.md")
    brain.reindex()
    assert brain.get_note("leak") is None
    assert all("top secret" not in note["body"] for note in brain.list_notes())
    (brain.vault / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(BrainPathError):
        brain.create_note(title="nope", body="x", slug="linked/note")


def test_wikilinks_backlinks_and_code_fences(brain):
    brain.create_note(
        title="Northwind",
        body="A fixture venture.",
        type="venture",
        folder="ventures",
        slug="ventures/northwind",
    )
    brain.create_note(
        title="Ship decision",
        body=(
            "We follow [[Northwind|the venture]] this week.\n\n"
            "```\n[[Hidden Target]]\n```\n"
        ),
        type="decision",
        folder="decisions",
        slug="decisions/ship",
    )
    detail = brain.get_note_detail("ventures/northwind")
    assert detail["backlinks"][0]["slug"] == "decisions/ship"
    assert "the venture" in detail["backlinks"][0]["link_text"]
    assert "follow" in detail["backlinks"][0]["context_snippet"]
    outlinks = brain.get_note_detail("decisions/ship")["outlinks"]
    assert [item["slug"] for item in outlinks] == ["ventures/northwind"]
    assert all("Hidden" not in item["link_text"] for item in outlinks)


def test_fts_recall_includes_one_hop_neighbors_and_prefers_pinned(brain):
    brain.create_note(
        title="Northwind",
        body="supply chain logistics for the fixture.",
        type="venture",
        folder="ventures",
        slug="ventures/northwind",
    )
    brain.create_note(
        title="Delay decision",
        body="Wait because of [[Northwind]].",
        type="decision",
        folder="decisions",
        slug="decisions/delay",
        pinned=True,
    )
    brain.create_note(
        title="Loose memo",
        body="lumen signal in the fixture.",
        type="note",
        folder="notes",
        slug="notes/loose",
    )
    brain.create_note(
        title="Pinned memo",
        body="lumen signal in the fixture.",
        type="note",
        folder="notes",
        slug="notes/pinned",
        pinned=True,
    )
    hits = brain.recall("logistics", limit=1, include_neighbors=True)
    assert hits[0]["slug"] == "ventures/northwind"
    assert hits[0]["neighbor"] is False
    assert any(hit["slug"] == "decisions/delay" and hit["neighbor"] for hit in hits)
    ranked = brain.recall("lumen", limit=2, include_neighbors=False)
    assert ranked[0]["slug"] == "notes/pinned"
    typed = brain.recall("lumen", limit=5, types=["decision"], include_neighbors=False)
    assert typed == []


def test_graph_counts_links_tags_and_orphans(brain):
    brain.create_note(
        title="Northwind",
        body="Shared #fixture venture.",
        type="venture",
        folder="ventures",
        slug="ventures/northwind",
        tags=["fixture"],
    )
    brain.create_note(
        title="Delay decision",
        body="See [[Northwind]]. #fixture",
        type="decision",
        folder="decisions",
        slug="decisions/delay",
        tags=["fixture"],
    )
    brain.create_note(
        title="Orphan note",
        body="Nothing points here.",
        type="note",
        folder="notes",
        slug="notes/orphan",
    )
    graph = brain.get_graph()
    assert graph["stats"]["total_notes"] == 3
    assert graph["stats"]["total_links"] == 1
    assert graph["stats"]["orphan_count"] == 1
    assert graph["stats"]["total_tags"] >= 1
    assert any(edge["kind"] == "wikilink" for edge in graph["edges"])
    assert any(edge["kind"] == "shared_tag" for edge in graph["edges"])
    node = next(item for item in graph["nodes"] if item["slug"] == "ventures/northwind")
    assert node["link_count"] >= 1
    assert node["type"] == "venture"


def test_remember_autolinks_existing_titles(brain):
    brain.create_note(
        title="Sample Alpha",
        body="A fixture venture.",
        type="venture",
        folder="ventures",
        slug="ventures/sample-alpha",
    )
    saved = brain.remember(
        content="We met about Sample Alpha today.",
        source="chat",
        type="memory",
    )
    assert "[[Sample Alpha]]" in saved["body"]
    assert saved["source"] == "chat"


def test_import_is_idempotent_and_seed_runs_once(tmp_path):
    home = tmp_path / "seeded"
    home.mkdir()
    (home / "brain_seed.json").write_text(
        json.dumps(
            {
                "notes": [
                    {
                        "title": "Seeded fixture",
                        "content": "hello seed",
                        "folder": "notes",
                        "type": "note",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    store = BrainStore(home)
    try:
        seeded = store.get_note("notes/seeded-fixture")
        assert seeded is not None
        assert seeded["body"].strip() == "hello seed"
        first = store.import_notes(
            [
                {
                    "title": "Imported",
                    "content": "once",
                    "slug": "notes/imported",
                    "type": "note",
                }
            ]
        )
        second = store.import_notes(
            [
                {
                    "title": "Imported",
                    "content": "once",
                    "slug": "notes/imported",
                    "type": "note",
                }
            ]
        )
        assert first["created"] == 1
        assert second["skipped"] == 1
        assert len(list((home / "brain").rglob("*.md"))) == 2
    finally:
        store.close()
    again = BrainStore(home)
    try:
        assert again.count_notes() == 2
    finally:
        again.close()


def test_reindex_picks_up_handwritten_markdown(tmp_path):
    vault = tmp_path / "brain" / "notes"
    vault.mkdir(parents=True)
    (vault / "hand.md").write_text(
        "\n".join(
            [
                "---",
                'id: "abc123"',
                'slug: "notes/hand"',
                'title: "Hand Note"',
                "type: note",
                "folder: notes",
                "tags: []",
                "aliases: []",
                "source: manual",
                "pinned: false",
                'created_at: "2026-01-01T00:00:00Z"',
                'updated_at: "2026-01-01T00:00:00Z"',
                "---",
                "Hand body",
                "",
            ]
        ),
        encoding="utf-8",
    )
    store = BrainStore(tmp_path)
    try:
        note = store.get_note("notes/hand")
        assert note is not None
        assert note["title"] == "Hand Note"
        assert note["body"].strip() == "Hand body"
    finally:
        store.close()


def test_sync_argus_preserves_user_sections(brain, tmp_path):
    from openjarvis.server.argus_store import ArgusStore

    argus = ArgusStore(tmp_path / "argus.db")
    try:
        argus.import_payload(sample_export())
        first = brain.sync_argus(argus)
        assert first["ventures"] == 2
        assert first["agents"] == 3
        venture = brain.get_note("ventures/sample-alpha")
        assert venture is not None
        assert "[[Sample Sentinel]]" in venture["body"]
        assert "[[Sample Forge]]" in venture["body"]
        agent = brain.get_note("agents/recon")
        assert agent is not None
        assert "[[Sample Beta]]" in agent["body"]
        brain.update_note(
            "ventures/sample-alpha",
            {"body": venture["body"].rstrip() + "\n\nMy bench note stays.\n"},
        )
        second = brain.sync_argus(argus)
        assert second["unchanged"] >= 1
        kept = brain.get_note("ventures/sample-alpha")
        assert kept is not None
        assert "My bench note stays." in kept["body"]
        assert kept["body"].count("Assigned agents:") == 1
    finally:
        argus.close()


def test_argus_runner_recalls_and_stores_memory(argus_home):
    import asyncio

    from openjarvis.server.argus_runner import ArgusRunner
    from openjarvis.server.argus_store import ArgusStore

    argus = ArgusStore(argus_home / "argus.db")
    argus.import_payload(sample_export(autonomy=False))
    reset_brain_store()
    brain = BrainStore(argus_home)
    brain.create_note(
        title="Sample Beta runway",
        body="The fixture venture tracks a lumen-queue signal.",
        type="venture",
        folder="ventures",
        slug="ventures/sample-beta-runway",
    )
    brain.close()
    reset_brain_store()
    seen: dict[str, str] = {}

    async def complete(_model, messages, _timeout):
        seen["text"] = "\n".join(message.content or "" for message in messages)
        return "P1: Fixture lag\nThe queue is behind."

    runner = ArgusRunner(argus, complete=complete)
    try:
        task = asyncio.run(runner.manual_run("recon"))
        assert task["status"] == "completed"
        assert "<brain_memory>" in seen["text"]
        assert "Sample Beta runway" in seen["text"]
        reset_brain_store()
        stored = BrainStore(argus_home)
        try:
            notes = stored.list_notes(folder="argus")
            assert notes
            body = notes[0]["body"]
            assert "[[Sample Beta]]" in body
            assert "[[Sample Recon]]" in body
            assert "P1" in body
        finally:
            stored.close()
        stored_off = BrainStore(argus_home)
        try:
            stored_off.update_settings(
                {"auto_recall_argus": False, "auto_store_argus": False}
            )
        finally:
            stored_off.close()
        reset_brain_store()
        seen.clear()

        async def quiet(_model, messages, _timeout):
            seen["text"] = "\n".join(message.content or "" for message in messages)
            return "no findings here"

        quiet_runner = ArgusRunner(argus, complete=quiet)
        counted = BrainStore(argus_home)
        try:
            before = counted.count_notes()
        finally:
            counted.close()
        asyncio.run(quiet_runner.manual_run("recon"))
        assert "<brain_memory>" not in seen["text"]
        reset_brain_store()
        after = BrainStore(argus_home)
        try:
            assert after.count_notes() == before
        finally:
            after.close()
    finally:
        argus.close()
        reset_brain_store()


def test_chat_recall_respects_the_setting(brain):
    brain.create_note(
        title="Fixture preference",
        body="The user likes concise fixture answers.",
        type="memory",
        folder="notes",
        slug="notes/preference",
    )
    messages = [ChatMessage(role="user", content="What fixture answers do I like?")]
    updated = apply_chat_recall(messages, messages[0].content, brain)
    assert updated[0].role == "system"
    assert "<brain_memory>" in updated[0].content
    assert "Fixture preference" in updated[0].content
    brain.update_settings({"auto_recall_chat": False})
    skipped = apply_chat_recall(messages, "fixture answers", brain)
    assert skipped[0].role == "user"


def _client(store: BrainStore) -> TestClient:
    app = FastAPI()
    app.state.brain = store
    app.include_router(brain_router)
    app.add_middleware(AuthMiddleware, api_key=API_KEY)
    return TestClient(app)


def test_brain_routes_require_bearer_or_same_origin_cookie(brain):
    client = _client(brain)
    assert client.get("/v1/brain/summary").status_code == 401
    denied = client.post(
        "/v1/brain/notes",
        json={"title": "Nope"},
        headers={"Authorization": "Bearer wrong"},
    )
    assert denied.status_code == 401
    headers = {"Authorization": f"Bearer {API_KEY}"}
    created = client.post(
        "/v1/brain/notes",
        json={
            "title": "Route note",
            "content": "See [[Route note]] later.",
            "type": "note",
            "folder": "notes",
            "tags": ["route"],
        },
        headers=headers,
    )
    assert created.status_code == 201
    slug = created.json()["note"]["slug"]
    assert client.get("/v1/brain/summary", headers=headers).status_code == 200
    listed = client.get("/v1/brain/notes", params={"q": "Route"}, headers=headers)
    assert listed.status_code == 200
    assert listed.json()["notes"][0]["slug"] == slug
    detail = client.get(f"/v1/brain/notes/{slug}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["note"]["title"] == "Route note"
    recalled = client.get(
        "/v1/brain/recall", params={"q": "Route", "limit": 4}, headers=headers
    )
    assert recalled.status_code == 200
    assert recalled.json()["hits"]
    assert client.get("/v1/brain/graph", headers=headers).status_code == 200
    remembered = client.post(
        "/v1/brain/remember",
        json={"content": "Route note is worth keeping.", "source": "manual"},
        headers=headers,
    )
    assert remembered.status_code == 201
    assert "[[Route note]]" in remembered.json()["note"]["body"]
    imported = client.post(
        "/v1/brain/import",
        json={
            "notes": [
                {
                    "title": "Batch",
                    "content": "batch",
                    "slug": "notes/batch",
                    "type": "note",
                }
            ]
        },
        headers=headers,
    )
    assert imported.json()["created"] == 1
    assert (
        client.post(
            "/v1/brain/import",
            json={
                "notes": [
                    {
                        "title": "Batch",
                        "content": "batch",
                        "slug": "notes/batch",
                        "type": "note",
                    }
                ]
            },
            headers=headers,
        ).json()["skipped"]
        == 1
    )
    patched = client.patch(
        "/v1/brain/settings",
        json={"auto_recall_chat": False},
        headers=headers,
    )
    assert patched.status_code == 200
    assert patched.json()["auto_recall_chat"] is False
    assert (
        client.get("/v1/brain/settings", headers=headers).json()["auto_store_argus"]
        is True
    )
    missing = client.put(
        "/v1/brain/notes/notes/missing",
        json={"title": "Missing"},
        headers=headers,
    )
    assert missing.status_code == 404
    escaped = client.get("/v1/brain/notes/%2e%2e/secret", headers=headers)
    assert escaped.status_code in {400, 404}
    rejected = client.post(
        "/v1/brain/notes",
        json={"title": "Escape", "slug": "../secret"},
        headers=headers,
    )
    assert rejected.status_code == 400
    token = sign_session(API_KEY)
    cookie = {"cookie": f"oj_session={token}"}
    blocked = client.post("/v1/brain/notes", json={"title": "Cookie"}, headers=cookie)
    assert blocked.status_code == 403
    allowed = client.post(
        "/v1/brain/notes",
        json={"title": "Cookie note", "content": "from the browser"},
        headers={**cookie, "Origin": "http://testserver"},
    )
    assert allowed.status_code == 201
    removed = client.delete(f"/v1/brain/notes/{slug}", headers=headers)
    assert removed.status_code == 204
    assert client.get(f"/v1/brain/notes/{slug}", headers=headers).status_code == 404


def test_chat_completion_injects_brain_memory(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    reset_brain_store()
    store = BrainStore(tmp_path)
    store.create_note(
        title="Fixture preference",
        body="The user likes concise fixture answers.",
        type="memory",
        folder="notes",
        slug="notes/preference",
    )
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["test-model"]
    engine.generate.return_value = {
        "content": "ok",
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        "model": "test-model",
        "finish_reason": "stop",
    }
    from openjarvis.core.config import JarvisConfig
    from openjarvis.server.app import create_app

    config = JarvisConfig()
    config.analytics.enabled = False
    config.traces.enabled = False
    config.security.enabled = False
    app = create_app(engine, "test-model", config=config)
    app.state.brain = store
    client = TestClient(app)
    try:
        response = client.post(
            "/v1/chat/completions",
            json={
                "model": "test-model",
                "messages": [
                    {"role": "user", "content": "What fixture answers do I like?"}
                ],
            },
        )
        assert response.status_code == 200
        messages = engine.generate.call_args[0][0]
        blob = "\n".join(getattr(message, "content", "") or "" for message in messages)
        assert "<brain_memory>" in blob
        assert "Fixture preference" in blob
    finally:
        store.close()
        reset_brain_store()
