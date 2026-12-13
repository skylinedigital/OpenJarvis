"""Stenno meeting intelligence: auth, capture, ICS, Brain sync, and ask."""

from __future__ import annotations

import json
import socket
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.auth_middleware import AuthMiddleware
from openjarvis.server.auth_session import sign_session
from openjarvis.server.stenno_routes import (
    assert_public_https,
    register_stenno_routes,
)
from openjarvis.server.stenno_store import parse_ics_events

API_KEY = "test-stenno-key"

ICS_DOCUMENT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//OpenJarvis//Stenno Test//EN
BEGIN:VEVENT
UID:fixture-roadmap-1
DTSTART:20301201T150000Z
DTEND:20301201T160000Z
SUMMARY:Roadmap review
DESCRIPTION:Sample calendar item
ATTENDEE;CN=Jordan Lee:mailto:participant@example.test
STATUS:CONFIRMED
END:VEVENT
BEGIN:VEVENT
UID:fixture-cancelled
DTSTART:20301202T150000Z
SUMMARY:Cancelled sample
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR
"""

TRANSCRIPT = (
    "Jordan Lee will send the recap today. This is urgent.\n"
    "We decided to ship the sample checklist.\n"
    "Alex will review the notes this week. This is important.\n"
)


@pytest.fixture
def stenno_home(tmp_path, monkeypatch):
    """Point Stenno, Brain, and Argus at a temp home."""
    from openjarvis.server.argus_store import reset_argus_store
    from openjarvis.server.brain_store import reset_brain_store
    from openjarvis.server.stenno_store import reset_stenno_store

    home = tmp_path / "stenno-home"
    home.mkdir()
    monkeypatch.setenv("OPENJARVIS_HOME", str(home))
    reset_stenno_store()
    reset_brain_store()
    reset_argus_store()
    yield home
    reset_stenno_store()
    reset_brain_store()
    reset_argus_store()


@pytest.fixture
def client(stenno_home):
    app = FastAPI()
    register_stenno_routes(app)
    app.add_middleware(AuthMiddleware, api_key=API_KEY)
    with TestClient(app) as http:
        yield http


@pytest.fixture(autouse=True)
def _rules_only(monkeypatch):
    """Keep the suite on the rule fallback and an unconfigured bridge."""
    monkeypatch.setattr(
        "openjarvis.server.stenno_routes.select_stenno_model",
        lambda: None,
    )
    monkeypatch.delenv("STENNO_SUPABASE_URL", raising=False)
    monkeypatch.delenv("STENNO_SUPABASE_SERVICE_KEY", raising=False)


def _auth(extra: dict | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {API_KEY}"}
    if extra:
        headers.update(extra)
    return headers


def _public_dns(_host, _port, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


def _private_dns(_host, _port, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))]


class _Response:
    def __init__(self, status_code, *, text="", payload=None, headers=None):
        self.status_code = status_code
        self.text = text
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _Streamed:
    """Context manager that yields the fake response body in chunks."""

    def __init__(self, response: _Response) -> None:
        self.status_code = response.status_code
        self.headers = response.headers
        self._text = response.text or ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_bytes(self, chunk_size=65536):
        if self._text:
            yield self._text.encode("utf-8")


class _Client:
    def __init__(self, *args, **kwargs):
        self.urls: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, headers=None):
        self.urls.append(url)
        if "action_items" in url:
            return _Response(200, payload=REMOTE_ACTIONS)
        if "/rest/v1/meetings" in url:
            return _Response(200, payload=REMOTE_MEETINGS)
        if url.endswith("/redirect.ics"):
            return _Response(
                302,
                headers={"location": "https://127.0.0.1/secret.ics"},
            )
        return _Response(200, text=ICS_DOCUMENT)

    def stream(self, method, url, headers=None):
        """Streaming stand-in for the pinned ICS download."""
        response = self.get(url, headers=headers)
        return _Streamed(response)


REMOTE_MEETINGS = [
    {
        "id": "remote-1",
        "title": "Sample sync",
        "status": "completed",
        "transcript": "We decided to keep the sample checklist.",
        "summary": "Kept the sample checklist.",
        "attendees": [{"name": "Jordan Lee"}],
    }
]
REMOTE_ACTIONS = [
    {
        "id": "act-1",
        "meeting_id": "remote-1",
        "title": "Send the sample checklist",
        "owner": "Jordan Lee",
        "priority": "P1",
        "status": "open",
    }
]


def test_routes_require_auth_and_accept_a_bearer(client):
    assert client.get("/v1/stenno/summary").status_code == 401
    allowed = client.get("/v1/stenno/summary", headers=_auth())
    assert allowed.status_code == 200
    body = allowed.json()
    assert body["total_meetings"] == 0
    assert body["open_action_items"] == {"P0": 0, "P1": 0, "P2": 0}
    assert body["supabase_configured"] is False
    from openjarvis.server.stenno_store import get_stenno_store

    assert get_stenno_store().journal_mode() == "wal"

    token = sign_session(API_KEY)
    cookie = {"oj_session": token}
    assert client.get("/v1/stenno/summary", cookies=cookie).status_code == 200
    denied = client.post(
        "/v1/stenno/meetings",
        json={"title": "Cross origin"},
        cookies=cookie,
    )
    assert denied.status_code == 403


def test_meeting_and_action_crud(client):
    created = client.post(
        "/v1/stenno/meetings",
        json={
            "title": "Roadmap review",
            "attendees": ["Jordan Lee", "Alex"],
            "scheduled_at": "2030-12-01T15:00:00Z",
        },
        headers=_auth(),
    )
    assert created.status_code == 200
    meeting = created.json()
    assert meeting["status"] == "upcoming"
    assert meeting["source"] == "native"

    patched = client.patch(
        f"/v1/stenno/meetings/{meeting['id']}",
        json={"title": "Roadmap review revised"},
        headers=_auth(),
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Roadmap review revised"
    fetched = client.get(f"/v1/stenno/meetings/{meeting['id']}", headers=_auth())
    assert fetched.status_code == 200

    action = client.post(
        "/v1/stenno/actions",
        json={
            "meeting_id": meeting["id"],
            "title": "Send the sample recap",
            "owner": "Jordan Lee",
            "priority": "P0",
            "due_date": "2030-12-02",
        },
        headers=_auth(),
    )
    assert action.status_code == 200
    assert action.json()["priority"] == "P0"
    done = client.patch(
        f"/v1/stenno/actions/{action.json()['id']}",
        json={"status": "done"},
        headers=_auth(),
    )
    assert done.status_code == 200
    assert done.json()["status"] == "done"
    open_actions = client.get("/v1/stenno/actions?status=open", headers=_auth())
    assert open_actions.json()["actions"] == []
    assert (
        client.delete(
            f"/v1/stenno/actions/{action.json()['id']}",
            headers=_auth(),
        ).status_code
        == 200
    )
    assert (
        client.delete(
            f"/v1/stenno/meetings/{meeting['id']}", headers=_auth()
        ).status_code
        == 200
    )
    assert (
        client.get(f"/v1/stenno/meetings/{meeting['id']}", headers=_auth()).status_code
        == 404
    )


def test_vocabulary_replacement_on_live_transcript(client):
    saved = client.post(
        "/v1/stenno/vocabulary",
        json={
            "term": "Jordon",
            "replacement": "Jordan Lee",
            "category": "name",
            "notes": "Spelling correction",
        },
        headers=_auth(),
    )
    assert saved.status_code == 200
    meeting = client.post(
        "/v1/stenno/meetings",
        json={"title": "Capture", "attendees": ["Jordan Lee"]},
        headers=_auth(),
    ).json()
    appended = client.post(
        f"/v1/stenno/meetings/{meeting['id']}/transcript",
        json={"text": "Jordon will send the recap today."},
        headers=_auth(),
    )
    assert appended.status_code == 200
    assert "Jordan Lee will send the recap today." in appended.json()["transcript"]
    assert "Jordon" not in appended.json()["transcript"]
    assert appended.json()["status"] == "live"
    listed = client.get("/v1/stenno/vocabulary", headers=_auth()).json()["vocabulary"]
    assert listed[0]["term"] == "Jordon"
    assert (
        client.delete(
            f"/v1/stenno/vocabulary/{saved.json()['id']}",
            headers=_auth(),
        ).status_code
        == 200
    )


def test_ics_import_is_idempotent_and_ssrf_guard_blocks_private_hosts(
    client, monkeypatch
):
    events = parse_ics_events(
        ICS_DOCUMENT,
        now=datetime(2026, 12, 12, tzinfo=timezone.utc),
    )
    assert len(events) == 1
    assert events[0]["external_id"] == "fixture-roadmap-1"
    assert events[0]["attendees"] == ["Jordan Lee"]
    assert events[0]["status"] == "upcoming"
    assert "example.test" not in json.dumps(events)

    with pytest.raises(ValueError, match="HTTPS"):
        assert_public_https("http://calendar.example.test/feed.ics")
    with pytest.raises(ValueError, match="private or local"):
        assert_public_https("https://127.0.0.1/feed.ics")
    with pytest.raises(ValueError, match="private or local"):
        assert_public_https("https://169.254.169.254/latest")
    with pytest.raises(ValueError, match="private or local"):
        assert_public_https("https://[::1]/feed.ics")
    with pytest.raises(ValueError, match="not allowed"):
        assert_public_https("https://localhost/feed.ics", resolve=False)

    first = client.post(
        "/v1/stenno/calendars/import-ics",
        json={"text": ICS_DOCUMENT},
        headers=_auth(),
    )
    assert first.status_code == 200
    assert first.json()["created"] == 1
    second = client.post(
        "/v1/stenno/calendars/import-ics",
        json={"text": ICS_DOCUMENT},
        headers=_auth(),
    )
    assert second.status_code == 200
    assert second.json() == {"created": 0, "updated": 1, "events": 1}
    meetings = client.get("/v1/stenno/meetings", headers=_auth()).json()["meetings"]
    assert len(meetings) == 1
    assert meetings[0]["source"] == "ics"
    assert meetings[0]["title"] == "Roadmap review"

    blocked = client.post(
        "/v1/stenno/calendars",
        json={"name": "Loopback", "ics_url": "https://127.0.0.1/feed.ics"},
        headers=_auth(),
    )
    assert blocked.status_code == 400
    plain = client.post(
        "/v1/stenno/calendars",
        json={"name": "Plain", "ics_url": "http://calendar.example.test/feed.ics"},
        headers=_auth(),
    )
    assert plain.status_code == 400

    monkeypatch.setattr(
        "openjarvis.server.stenno_routes.socket.getaddrinfo",
        _private_dns,
    )
    created = client.post(
        "/v1/stenno/calendars",
        json={
            "name": "Sample feed",
            "ics_url": "https://calendar.example.test/feed.ics",
        },
        headers=_auth(),
    )
    assert created.status_code == 200
    synced = client.post("/v1/stenno/calendars/sync", headers=_auth())
    assert synced.status_code == 200
    assert synced.json()["created"] == 0
    assert synced.json()["errors"]
    assert "private or local" in synced.json()["errors"][0]["message"]

    monkeypatch.setattr(
        "openjarvis.server.stenno_routes.socket.getaddrinfo",
        _public_dns,
    )
    monkeypatch.setattr(
        "openjarvis.server.stenno_routes.httpx.Client",
        _Client,
    )
    fetched = client.post("/v1/stenno/calendars/sync", headers=_auth())
    assert fetched.status_code == 200
    assert fetched.json()["errors"] == []
    assert fetched.json()["created"] + fetched.json()["updated"] == 1

    redirect = client.post(
        "/v1/stenno/calendars",
        json={
            "name": "Redirect",
            "ics_url": "https://calendar.example.test/redirect.ics",
        },
        headers=_auth(),
    )
    assert redirect.status_code == 200
    redirected = client.post("/v1/stenno/calendars/sync", headers=_auth())
    assert redirected.status_code == 200
    assert any(
        "private or local" in item["message"] for item in redirected.json()["errors"]
    )


def test_rule_processing_syncs_a_brain_note_and_ranks_actions(client, stenno_home):
    from openjarvis.server.argus_store import get_argus_store
    from openjarvis.server.brain_store import get_brain_store

    project = get_argus_store().create_project(
        {
            "name": "Sample Venture",
            "category": "lab",
            "description": "A sample venture used by the meeting brief.",
        }
    )
    get_argus_store().add_finding(
        agent_id=None,
        project_id=project["id"],
        task_id=None,
        priority="P1",
        title="Sample launch checklist",
        summary="Open item for the roadmap review.",
    )
    get_brain_store().create_note(
        title="Roadmap checklist",
        body="Notes for Roadmap review and the sample checklist.",
        type="note",
        folder="notes",
        tags=["sample"],
        source="manual",
    )
    meeting = client.post(
        "/v1/stenno/meetings",
        json={
            "title": "Roadmap review",
            "project_id": project["id"],
            "attendees": ["Jordan Lee", "Alex"],
        },
        headers=_auth(),
    ).json()
    brief = client.post(f"/v1/stenno/meetings/{meeting['id']}/prep", headers=_auth())
    assert brief.status_code == 200
    assert brief.json()["engine"] == "rules"
    assert "Sample Venture" in brief.json()["meeting"]["prep_brief"]
    assert "Sample launch checklist" in brief.json()["meeting"]["prep_brief"]

    client.post(
        f"/v1/stenno/meetings/{meeting['id']}/transcript",
        json={"text": TRANSCRIPT},
        headers=_auth(),
    )
    processed = client.post(
        f"/v1/stenno/meetings/{meeting['id']}/process",
        headers=_auth(),
    )
    assert processed.status_code == 200
    body = processed.json()
    assert body["engine"] == "rules"
    assert "sample checklist" in body["meeting"]["summary"].lower()
    assert any("decided" in item.lower() for item in body["meeting"]["decisions"])
    assert body["meeting"]["followup_body"].startswith("Hello,")
    assert "```" not in body["meeting"]["followup_body"]
    assert body["meeting"]["status"] == "completed"
    note_path = body["brain_note_path"]
    assert note_path.endswith(".md")
    assert "/brain/meetings/" in note_path.replace("\\", "/")
    note = (stenno_home / "brain").joinpath(note_path.split("/brain/", 1)[1])
    text = note.read_text(encoding="utf-8")
    assert "[[Meetings]]" in text
    assert "[[Jordan Lee]]" in text
    assert "[[Sample Venture]]" in text
    priorities = [item["priority"] for item in body["actions"]]
    assert priorities[0] == "P0"
    assert "P1" in priorities
    ranked = client.get("/v1/stenno/actions", headers=_auth()).json()["actions"]
    assert ranked[0]["priority"] == "P0"
    assert ranked[0]["owner"] == "Jordan Lee"
    filtered = client.get(
        f"/v1/stenno/actions?priority=P0&project_id={project['id']}",
        headers=_auth(),
    )
    assert len(filtered.json()["actions"]) == 1

    answer = client.post(
        "/v1/stenno/ask",
        json={"question": "What did we decide about the checklist?"},
        headers=_auth(),
    )
    assert answer.status_code == 200
    asked = answer.json()
    assert asked["engine"] == "rules"
    assert asked["citations"]
    assert asked["citations"][0]["meeting_id"] == meeting["id"]
    assert "checklist" in asked["answer"].lower()

    summary = client.get("/v1/stenno/summary", headers=_auth()).json()
    assert summary["completed"] == 1
    assert summary["synced_brain_notes"] == 1
    assert summary["vocabulary_terms"] == 0
    assert summary["open_action_items"]["P0"] == 1


def test_model_json_is_used_when_a_cloud_model_is_configured(client, monkeypatch):
    async def complete(_model, _messages, _timeout):
        return json.dumps(
            {
                "summary": "The model summarized the sample roadmap review.",
                "decisions": ["Ship the sample checklist."],
                "actions": [
                    {
                        "title": "Send the sample recap",
                        "owner": "Jordan Lee",
                        "priority": "P0",
                        "due_date": "2030-01-02",
                        "source_quote": "send the recap",
                    }
                ],
                "followup_subject": "Follow-up: Roadmap review",
                "followup_body": "Hello,\n\nThanks for the sample roadmap review.",
            }
        )

    monkeypatch.setattr(
        "openjarvis.server.stenno_routes.select_stenno_model",
        lambda: "gpt-4o-mini",
    )
    monkeypatch.setattr(
        "openjarvis.server.argus_runner.complete_model",
        complete,
    )
    meeting = client.post(
        "/v1/stenno/meetings",
        json={"title": "Roadmap review", "attendees": ["Jordan Lee"]},
        headers=_auth(),
    ).json()
    client.post(
        f"/v1/stenno/meetings/{meeting['id']}/transcript",
        json={"text": "Please send the recap."},
        headers=_auth(),
    )
    processed = client.post(
        f"/v1/stenno/meetings/{meeting['id']}/process",
        headers=_auth(),
    )
    assert processed.status_code == 200
    assert processed.json()["engine"] == "model"
    assert processed.json()["actions"][0]["title"] == "Send the sample recap"
    assert processed.json()["meeting"]["brain_note_path"]


def test_supabase_bridge_is_quiet_when_unconfigured_and_idempotent_when_set(
    client, monkeypatch
):
    quiet = client.post("/v1/stenno/sync-supabase", headers=_auth())
    assert quiet.status_code == 200
    assert quiet.json()["configured"] is False
    assert "STENNO_SUPABASE_URL" in quiet.json()["message"]
    assert "test-service-key-value" not in quiet.text

    monkeypatch.setenv("STENNO_SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("STENNO_SUPABASE_SERVICE_KEY", "test-service-key-value")
    monkeypatch.setattr(
        "openjarvis.server.stenno_routes.socket.getaddrinfo",
        _public_dns,
    )
    monkeypatch.setattr("openjarvis.server.stenno_routes.httpx.Client", _Client)
    first = client.post("/v1/stenno/sync-supabase", headers=_auth())
    assert first.status_code == 200
    payload = first.json()
    assert payload["configured"] is True
    assert payload["synced_meetings"] == 1
    assert payload["synced_actions"] == 1
    assert payload["brain_notes"] == 1
    assert "test-service-key-value" not in first.text
    second = client.post("/v1/stenno/sync-supabase", headers=_auth())
    assert second.status_code == 200
    assert second.json()["synced_meetings"] == 1
    meetings = client.get("/v1/stenno/meetings", headers=_auth()).json()["meetings"]
    assert len(meetings) == 1
    assert meetings[0]["source"] == "supabase_sync"
    assert meetings[0]["external_id"] == "supabase:remote-1"
    assert meetings[0]["attendees"] == ["Jordan Lee"]
    actions = client.get("/v1/stenno/actions", headers=_auth()).json()["actions"]
    assert len(actions) == 1
    assert actions[0]["priority"] == "P1"
