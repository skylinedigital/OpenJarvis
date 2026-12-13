"""HTTP API for Stenno meeting intelligence.

Every route is mounted under ``/v1/stenno`` so ``auth_middleware`` applies
the session cookie plus Origin check, or a Bearer ``OPENJARVIS_API_KEY``.
Model calls go through ``cloud_router`` via Argus's ``complete_model``.
When no cloud key is configured, prep, processing, and ask fall back to
deterministic rules. Processed meetings are written into the Memory Brain
as Markdown notes under ``brain/meetings/``.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import threading
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import APIRouter, HTTPException, Query, Request

from openjarvis.server.stenno_store import (
    ACTION_PRIORITIES,
    ACTION_STATUSES,
    MEETING_STATUSES,
    StennoStore,
    get_stenno_store,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/stenno", tags=["stenno"])

_SYSTEM = (
    "You are Stenno, a meeting assistant inside OpenJarvis. "
    "Use only the context provided. Return a single JSON object and no "
    "markdown fences. Do not invent attendees, decisions, or tasks that "
    "are not supported by the notes. Follow-up email bodies are plain text."
)
_DECISION_HINTS = ("decided", "decision:", "agreed", "we will", "resolution:")
_ACTION_HINTS = (
    "action:",
    "todo:",
    "to-do:",
    "follow up",
    "follow-up",
    "need to",
    "please ",
    " will ",
)
_P0_HINTS = ("urgent", "asap", "p0", "blocker", "immediately")
_P1_HINTS = ("soon", "p1", "this week", "important")
_BLOCKED_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
}
_BLOCKED_SUFFIXES = (".localhost", ".localdomain", ".local", ".internal")
_DEFAULT_MAX_ICS_BYTES = 5 * 1024 * 1024
_REDIRECTS = {301, 302, 303, 307, 308}
_ICS_HEADERS = {
    "User-Agent": "OpenJarvis-Stenno/1.0",
    "Accept": "text/calendar, text/plain",
}
_dns_lock = threading.Lock()


def register_stenno_routes(app: Any) -> None:
    """Include the Stenno router once. Safe to call from app and api setup."""
    prefix = "/v1/stenno/"
    if any(getattr(route, "path", "").startswith(prefix) for route in app.routes):
        return
    app.include_router(router)


def select_stenno_model() -> str | None:
    """Pick a configured cloud model, or None when no key is available."""
    from openjarvis.server.cloud_router import _load_keys

    keys = _load_keys()
    if keys.get("GEMINI_API_KEY") or keys.get("GOOGLE_API_KEY"):
        return "gemini-3.1-flash-lite"
    if keys.get("OPENAI_API_KEY"):
        return "gpt-4o-mini"
    if keys.get("ANTHROPIC_API_KEY"):
        return "claude-haiku-4-5"
    if keys.get("OPENROUTER_API_KEY"):
        return "openrouter/auto"
    return None


def supabase_config() -> tuple[str, str] | None:
    """Return the optional Supabase URL and key, without logging either."""
    url = os.environ.get("STENNO_SUPABASE_URL", "").strip().rstrip("/")
    key = os.environ.get("STENNO_SUPABASE_SERVICE_KEY", "").strip()
    if not url or not key:
        return None
    return url, key


def assert_public_https(url: str, *, resolve: bool = True) -> str:
    """Reject non-HTTPS URLs and hosts that point at private or local IPs.

    ``resolve=False`` still blocks literal private addresses, credentials,
    and local hostnames. Feed creation uses that mode so saving a public
    hostname does not require a live DNS lookup. Fetching always resolves.
    """
    parsed = urlparse((url or "").strip())
    if parsed.scheme != "https":
        raise ValueError("URL must use HTTPS")
    if parsed.username or parsed.password:
        raise ValueError("URL must not include credentials")
    host = parsed.hostname
    if not host:
        raise ValueError("URL is missing a host")
    lowered = host.lower().rstrip(".")
    if lowered in _BLOCKED_HOSTS or lowered.endswith(_BLOCKED_SUFFIXES):
        raise ValueError("URL host is not allowed")
    port = parsed.port or 443
    for ip in _host_addresses(lowered, port, resolve=resolve):
        if _is_blocked_ip(ip):
            raise ValueError("URL resolves to a private or local address")
    return url.strip()


def max_ics_bytes() -> int:
    """Largest ICS body that will be kept. Default is 5 MB."""
    raw = os.environ.get("OPENJARVIS_MAX_ICS_BYTES", "").strip()
    if not raw:
        return _DEFAULT_MAX_ICS_BYTES
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_MAX_ICS_BYTES
    if value <= 0:
        return _DEFAULT_MAX_ICS_BYTES
    return value


def _pin_target(url: str) -> tuple[str, str, str]:
    """Resolve once and return ``(url, hostname, pinned public IP)``.

    ``resolve=False`` still rejects literal private addresses. The single
    ``getaddrinfo`` below is the lookup the connection is pinned to.
    """
    cleaned = assert_public_https(url, resolve=False)
    parsed = urlparse(cleaned)
    host = parsed.hostname or ""
    port = parsed.port or 443
    addresses = _host_addresses(host, port, resolve=True)
    for ip in addresses:
        if _is_blocked_ip(ip):
            raise ValueError("URL resolves to a private or local address")
    if not addresses:
        raise ValueError("URL host could not be resolved")
    return cleaned, host, addresses[0]


@contextmanager
def _pin_host_resolution(host: str, ip: str) -> Iterator[None]:
    """Force later lookups of *host* to the IP already validated as public.

    Holding the lock for the request keeps a concurrent fetch from swapping
    the process-wide resolver underneath this connection.
    """
    original = socket.getaddrinfo
    target = host.lower().rstrip(".")

    def pinned(hostname: str, port: int, *args: Any, **kwargs: Any) -> Any:
        name = (hostname or "").lower().rstrip(".")
        if name == target:
            return original(ip, port, *args, **kwargs)
        return original(hostname, port, *args, **kwargs)

    with _dns_lock:
        socket.getaddrinfo = pinned
        try:
            yield
        finally:
            socket.getaddrinfo = original


def _read_ics_body(response: httpx.Response) -> str:
    """Stream the body and abort as soon as it passes the size cap."""
    limit = max_ics_bytes()
    total = 0
    chunks: list[bytes] = []
    for chunk in response.iter_bytes(chunk_size=65536):
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            raise ValueError("ICS feed is too large")
        chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="replace")


def fetch_ics_text(url: str) -> str:
    """Download one ICS document, pinning DNS and refusing private redirects."""
    current = (url or "").strip()
    try:
        for _hop in range(4):
            current, host, ip = _pin_target(current)
            with _pin_host_resolution(host, ip):
                with httpx.Client(timeout=20.0, follow_redirects=False) as client:
                    with client.stream(
                        "GET", current, headers=_ICS_HEADERS
                    ) as response:
                        if response.status_code in _REDIRECTS:
                            location = response.headers.get("location")
                            if not location:
                                raise ValueError("ICS redirect is missing a location")
                            current = urljoin(current, location)
                            continue
                        if response.status_code >= 400:
                            raise ValueError(
                                f"ICS feed returned HTTP {response.status_code}"
                            )
                        return _read_ics_body(response)
    except httpx.HTTPError as exc:
        raise ValueError("ICS fetch failed") from exc
    raise ValueError("ICS feed redirected too many times")


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="JSON object required") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON object required")
    return payload


def _store() -> StennoStore:
    return get_stenno_store()


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail="Not found")
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail="Stenno request failed")


# ---------------------------------------------------------------------------
# Summary and meetings
# ---------------------------------------------------------------------------


@router.get("/summary")
async def stenno_summary() -> dict[str, Any]:
    """Counts for meetings, actions, vocabulary, Brain notes, and Supabase."""
    payload = _store().summary()
    payload["supabase_configured"] = supabase_config() is not None
    return payload


@router.get("/meetings")
async def list_meetings(
    status: str | None = None,
    project_id: str | None = None,
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    """List meetings, live and upcoming first."""
    try:
        meetings = _store().list_meetings(
            status=status,
            project_id=project_id,
            limit=limit,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"meetings": meetings}


@router.post("/meetings")
async def create_meeting(request: Request) -> dict[str, Any]:
    """Create a meeting. ``project_id`` optionally links an Argus venture."""
    payload = await _json_object(request)
    try:
        return _store().create_meeting(payload)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.get("/meetings/{meeting_id}")
async def get_meeting(meeting_id: str) -> dict[str, Any]:
    meeting = _store().get_meeting(meeting_id)
    if meeting is None:
        raise HTTPException(status_code=404, detail="Meeting not found")
    return meeting


@router.patch("/meetings/{meeting_id}")
async def patch_meeting(meeting_id: str, request: Request) -> dict[str, Any]:
    updates = await _json_object(request)
    try:
        return _store().update_meeting(meeting_id, updates)
    except (KeyError, ValueError) as exc:
        raise _http_error(exc) from exc


@router.delete("/meetings/{meeting_id}")
async def delete_meeting(meeting_id: str) -> dict[str, Any]:
    if not _store().delete_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="Meeting not found")
    return {"deleted": True, "id": meeting_id}


@router.post("/meetings/{meeting_id}/transcript")
async def append_transcript(meeting_id: str, request: Request) -> dict[str, Any]:
    """Append a live capture chunk and apply the personal vocabulary."""
    payload = await _json_object(request)
    chunk = payload.get("text")
    if chunk is None:
        chunk = payload.get("chunk")
    try:
        return _store().append_transcript(meeting_id, str(chunk or ""))
    except (KeyError, ValueError) as exc:
        raise _http_error(exc) from exc


@router.post("/meetings/{meeting_id}/prep")
async def prep_meeting(meeting_id: str) -> dict[str, Any]:
    """Build a pre-meeting brief from the Memory Brain and Argus."""
    store = _store()
    meeting = store.get_meeting(meeting_id)
    if meeting is None:
        raise HTTPException(status_code=404, detail="Meeting not found")
    context = _gather_context(meeting)
    generated = await _model_json(
        _prep_prompt(meeting, context),
    )
    engine = "model"
    brief = ""
    if isinstance(generated, dict):
        brief = str(generated.get("prep_brief") or generated.get("brief") or "")
    if not brief.strip():
        engine = "rules"
        brief = rule_prep(
            meeting,
            context["project"],
            context["findings"],
            context["hits"],
        )
    saved = store.update_meeting(meeting_id, {"prep_brief": brief})
    return {
        "meeting": saved,
        "engine": engine,
        "brain_hits": len(context["hits"]),
        "findings": len(context["findings"]),
    }


@router.post("/meetings/{meeting_id}/process")
async def process_meeting(meeting_id: str) -> dict[str, Any]:
    """Turn a transcript into notes, actions, a follow-up, and a Brain note."""
    store = _store()
    meeting = store.get_meeting(meeting_id)
    if meeting is None:
        raise HTTPException(status_code=404, detail="Meeting not found")
    cleaned = _store_vocabulary(store, meeting)
    if cleaned != (meeting.get("transcript") or ""):
        meeting = store.update_meeting(meeting_id, {"transcript": cleaned})
    generated = await _model_json(_process_prompt(meeting))
    engine = "rules"
    parsed = _coerce_process(generated, meeting) if generated else None
    if parsed is None:
        parsed = rule_process(
            meeting.get("transcript") or "",
            meeting["title"],
            list(meeting.get("attendees") or []),
        )
    else:
        engine = "model"
    for action in parsed["actions"]:
        action["project_id"] = meeting.get("project_id")
    try:
        actions = store.replace_meeting_actions(meeting_id, parsed["actions"])
    except ValueError as exc:
        raise _http_error(exc) from exc
    meeting = store.update_meeting(
        meeting_id,
        {
            "summary": parsed["summary"],
            "decisions": parsed["decisions"],
            "followup_subject": parsed["followup_subject"],
            "followup_body": parsed["followup_body"],
            "status": "completed",
        },
    )
    brain_note_path = ""
    brain_error = ""
    try:
        brain_note_path = sync_meeting_note(meeting, actions)
        meeting = store.update_meeting(
            meeting_id,
            {"brain_note_path": brain_note_path},
        )
    except Exception as exc:
        logger.warning("Stenno brain sync failed: %s", exc)
        brain_error = "Memory Brain note was not written"
    return {
        "meeting": meeting,
        "actions": actions,
        "engine": engine,
        "brain_note_path": brain_note_path,
        "brain_error": brain_error,
    }


@router.post("/ask")
async def ask_meetings(request: Request) -> dict[str, Any]:
    """Answer a question across meetings, with citations."""
    payload = await _json_object(request)
    question = str(payload.get("question") or payload.get("query") or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="question is required")
    store = _store()
    meetings = store.search_meetings(question, limit=8)
    if not meetings:
        meetings = _meetings_from_brain(store, question)
    actions = store.list_actions(limit=200)
    tokens = re.findall(r"[A-Za-z0-9]{3,}", question.lower())
    related_actions = [
        action
        for action in actions
        if tokens
        and any(
            token in f"{action['title']} {action.get('owner') or ''}".lower()
            for token in tokens
        )
    ]
    generated = await _model_json(
        _ask_prompt(question, meetings, related_actions),
    )
    if isinstance(generated, dict) and str(generated.get("answer") or "").strip():
        citations = _known_citations(generated.get("citations"), meetings)
        if not citations:
            citations = _rule_citations(meetings, tokens)
        return {
            "answer": str(generated["answer"]).strip(),
            "citations": citations,
            "engine": "model",
        }
    ruled = rule_ask(question, meetings, related_actions)
    return ruled


# ---------------------------------------------------------------------------
# Actions and vocabulary
# ---------------------------------------------------------------------------


@router.get("/actions")
async def list_actions(
    status: str | None = None,
    priority: str | None = None,
    project_id: str | None = None,
    meeting_id: str | None = None,
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    """Single ranked action list across meetings."""
    try:
        actions = _store().list_actions(
            status=status,
            priority=priority,
            project_id=project_id,
            meeting_id=meeting_id,
            limit=limit,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"actions": actions}


@router.post("/actions")
async def create_action(request: Request) -> dict[str, Any]:
    payload = await _json_object(request)
    try:
        return _store().create_action(payload)
    except (KeyError, ValueError) as exc:
        raise _http_error(exc) from exc


@router.patch("/actions/{action_id}")
async def patch_action(action_id: str, request: Request) -> dict[str, Any]:
    updates = await _json_object(request)
    try:
        return _store().update_action(action_id, updates)
    except (KeyError, ValueError) as exc:
        raise _http_error(exc) from exc


@router.delete("/actions/{action_id}")
async def delete_action(action_id: str) -> dict[str, Any]:
    if not _store().delete_action(action_id):
        raise HTTPException(status_code=404, detail="Action not found")
    return {"deleted": True, "id": action_id}


@router.get("/vocabulary")
async def list_vocabulary() -> dict[str, Any]:
    return {"vocabulary": _store().list_vocabulary()}


@router.post("/vocabulary")
async def add_vocabulary(request: Request) -> dict[str, Any]:
    payload = await _json_object(request)
    try:
        return _store().add_vocabulary(payload)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.delete("/vocabulary/{vocab_id}")
async def delete_vocabulary(vocab_id: str) -> dict[str, Any]:
    if not _store().delete_vocabulary(vocab_id):
        raise HTTPException(status_code=404, detail="Vocabulary term not found")
    return {"deleted": True, "id": vocab_id}


# ---------------------------------------------------------------------------
# Calendars and optional Supabase bridge
# ---------------------------------------------------------------------------


@router.get("/calendars")
async def list_calendars() -> dict[str, Any]:
    return {"calendars": _store().list_calendars()}


@router.post("/calendars")
async def create_calendar(request: Request) -> dict[str, Any]:
    """Save an HTTPS ICS feed URL. The host is checked before it is stored."""
    payload = await _json_object(request)
    try:
        assert_public_https(str(payload.get("ics_url") or ""), resolve=False)
        return _store().create_calendar(payload)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.delete("/calendars/{calendar_id}")
async def delete_calendar(calendar_id: str) -> dict[str, Any]:
    if not _store().delete_calendar(calendar_id):
        raise HTTPException(status_code=404, detail="Calendar not found")
    return {"deleted": True, "id": calendar_id}


@router.post("/calendars/sync")
async def sync_calendars() -> dict[str, Any]:
    """Fetch enabled HTTPS feeds. A blocked URL is reported, not fetched."""
    store = _store()
    created = 0
    updated = 0
    errors: list[dict[str, str]] = []
    feeds = 0
    for feed in store.list_calendars():
        if not feed["enabled"]:
            continue
        feeds += 1
        try:
            text = fetch_ics_text(feed["ics_url"])
            result = store.import_ics_document(text)
        except ValueError as exc:
            errors.append({"id": feed["id"], "message": str(exc)})
            continue
        except Exception:
            logger.warning("ICS sync failed for feed %s", feed["id"])
            errors.append({"id": feed["id"], "message": "ICS fetch failed"})
            continue
        store.mark_calendar_synced(feed["id"])
        created += int(result["created"])
        updated += int(result["updated"])
    return {
        "feeds": feeds,
        "created": created,
        "updated": updated,
        "errors": errors,
    }


@router.post("/calendars/import-ics")
async def import_ics(request: Request) -> dict[str, Any]:
    """Import a raw ``.ics`` document sent as JSON ``text`` or a text body."""
    content_type = request.headers.get("content-type", "")
    if "json" in content_type:
        payload = await _json_object(request)
        text = str(payload.get("text") or payload.get("ics") or "")
    else:
        raw = await request.body()
        if len(raw) > max_ics_bytes():
            raise HTTPException(status_code=400, detail="ICS file is too large")
        text = raw.decode("utf-8", errors="replace")
    if len(text.encode("utf-8")) > max_ics_bytes():
        raise HTTPException(status_code=400, detail="ICS file is too large")
    try:
        return _store().import_ics_document(text)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/sync-supabase")
async def sync_supabase() -> dict[str, Any]:
    """Pull Stenno Supabase rows when the bridge env vars are set.

    Missing configuration returns 200 with ``configured: false`` so the
    workspace can offer the button without a crash.
    """
    config = supabase_config()
    if config is None:
        return {
            "configured": False,
            "message": (
                "Stenno Supabase bridge is not configured. Set "
                "STENNO_SUPABASE_URL and STENNO_SUPABASE_SERVICE_KEY to sync."
            ),
        }
    base, key = config
    try:
        assert_public_https(base, resolve=True)
        remote_meetings = _supabase_get(base, key, "meetings")
        remote_actions = _supabase_get(base, key, "action_items")
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Stenno Supabase sync failed")
        raise HTTPException(
            status_code=502,
            detail="Stenno Supabase sync failed",
        ) from exc
    store = _store()
    meeting_ids: dict[str, str] = {}
    synced_meetings = 0
    brain_notes = 0
    for row in remote_meetings:
        mapped = _remote_meeting(row)
        if mapped is None:
            continue
        remote_id = str(mapped.pop("_remote_id"))
        existing = store.get_meeting_by_external(mapped["external_id"])
        try:
            if existing is None:
                saved = store.create_meeting(mapped)
            else:
                saved = store.update_meeting(existing["id"], mapped)
        except ValueError:
            logger.info("Skipped a Supabase meeting row that failed validation")
            continue
        meeting_ids[remote_id] = saved["id"]
        synced_meetings += 1
    synced_actions = 0
    for row in remote_actions:
        mapped_action = _remote_action(row, meeting_ids)
        if mapped_action is None:
            continue
        try:
            existing_action = store.get_action(mapped_action["id"])
            if existing_action is None:
                store.create_action(mapped_action)
            else:
                store.update_action(mapped_action["id"], mapped_action)
        except (KeyError, ValueError):
            logger.info("Skipped a Supabase action row that failed validation")
            continue
        synced_actions += 1
    for meeting_id in meeting_ids.values():
        meeting = store.get_meeting(meeting_id)
        if meeting is None:
            continue
        actions = store.list_actions(meeting_id=meeting_id, limit=100)
        try:
            path = sync_meeting_note(meeting, actions)
            store.update_meeting(meeting_id, {"brain_note_path": path})
            brain_notes += 1
        except Exception:
            logger.warning("Supabase meeting was not written to the Brain")
    return {
        "configured": True,
        "synced_meetings": synced_meetings,
        "synced_actions": synced_actions,
        "brain_notes": brain_notes,
        "message": "Stenno Supabase rows were synced into OpenJarvis.",
    }


# ---------------------------------------------------------------------------
# Intelligence helpers
# ---------------------------------------------------------------------------


def rule_prep(
    meeting: dict[str, Any],
    project: dict[str, Any] | None,
    findings: list[dict[str, Any]],
    hits: list[dict[str, Any]],
) -> str:
    """Deterministic brief used when no cloud model is configured."""
    lines = [f"Pre-meeting brief: {meeting['title']}", ""]
    attendees = meeting.get("attendees") or []
    if attendees:
        lines.append("Attendees: " + ", ".join(str(name) for name in attendees))
    if meeting.get("scheduled_at"):
        lines.append(f"Scheduled: {meeting['scheduled_at']}")
    if project:
        category = project.get("category") or "uncategorized"
        lines.append(f"Argus project: {project.get('name')} ({category})")
        if project.get("description"):
            lines.append(str(project["description"]))
        if project.get("health_score") is not None:
            lines.append(f"Health score: {project['health_score']}")
    if findings:
        lines.extend(["", "Open Argus findings:"])
        for finding in findings[:8]:
            lines.append(
                f"- [{finding.get('priority')}] {finding.get('title')}: "
                f"{finding.get('summary')}"
            )
    if hits:
        lines.extend(["", "Memory Brain:"])
        for hit in hits[:6]:
            title = str(hit.get("title") or hit.get("slug") or "Note")
            snippet = str(hit.get("snippet") or "").replace("\n", " ").strip()
            lines.append(f"- [[{title}]] {snippet[:180]}".rstrip())
    if not project and not findings and not hits:
        lines.append("No prior Brain notes or Argus findings matched this meeting.")
    lines.extend(
        [
            "",
            "Focus: confirm decisions, owners, and due dates before you start.",
        ]
    )
    return "\n".join(lines)


def rule_process(
    transcript: str,
    title: str,
    attendees: list[str],
) -> dict[str, Any]:
    """Extract summary, decisions, ranked actions, and a plain-text email."""
    lines = [line.strip(" -\t") for line in transcript.splitlines() if line.strip()]
    decisions: list[str] = []
    actions: list[dict[str, Any]] = []
    for line in lines:
        lower = line.lower()
        if any(hint in lower for hint in _DECISION_HINTS):
            decisions.append(line[:300])
        if lower.startswith("action") or any(hint in lower for hint in _ACTION_HINTS):
            priority = "P2"
            if any(hint in lower for hint in _P0_HINTS):
                priority = "P0"
            elif any(hint in lower for hint in _P1_HINTS):
                priority = "P1"
            owner = ""
            for person in attendees:
                if person and person.lower() in lower:
                    owner = person
                    break
            if not owner:
                match = re.match(r"^([A-Z][A-Za-z .'-]{1,40}?) will\b", line)
                if match:
                    owner = match.group(1).strip()
            actions.append(
                {
                    "title": line[:240],
                    "owner": owner,
                    "priority": priority,
                    "due_date": None,
                    "source_quote": line[:500],
                    "status": "open",
                }
            )
    if lines:
        summary = " ".join(lines[:4])[:1200]
    else:
        summary = f"No transcript was captured for {title}."
    subject = f"Follow-up: {title}"[:300]
    body = _plain_followup(title, summary, decisions, actions)
    return {
        "summary": summary,
        "decisions": decisions,
        "actions": actions,
        "followup_subject": subject,
        "followup_body": body,
        "engine": "rules",
    }


def rule_ask(
    question: str,
    meetings: list[dict[str, Any]],
    actions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Answer from stored notes when no model is configured."""
    tokens = re.findall(r"[A-Za-z0-9]{3,}", question.lower())
    citations = _rule_citations(meetings, tokens)
    if not citations and not actions:
        answer = "No meeting notes matched that question yet."
    else:
        parts = ["From your meeting notes:"]
        if citations:
            for cite in citations[:5]:
                parts.append(f"- {cite['title']}: {cite['excerpt'][:180]}")
        else:
            parts = ["No meeting transcript matched that question yet."]
        if actions:
            parts.append("Related action items:")
            for action in actions[:5]:
                owner = f" ({action['owner']})" if action.get("owner") else ""
                parts.append(f"- [{action['priority']}] {action['title']}{owner}")
        answer = "\n".join(parts)
    return {"answer": answer, "citations": citations[:8], "engine": "rules"}


def sync_meeting_note(
    meeting: dict[str, Any],
    actions: list[dict[str, Any]],
) -> str:
    """Write or update the meeting's Markdown note in the Memory Brain.

    The file lives at ``$OPENJARVIS_HOME/brain/meetings/<slug>.md``. When the
    home directory is ``/mnt/openjarvis``, that is
    ``/mnt/openjarvis/brain/meetings/...``.
    """
    from openjarvis.server.brain_store import get_brain_store

    brain = get_brain_store()
    slug = _meeting_slug(meeting)
    body = _meeting_markdown(meeting, actions, _project_name(meeting.get("project_id")))
    existing = brain.get_note(slug)
    if existing is None:
        brain.create_note(
            title=meeting["title"],
            body=body,
            type="note",
            folder="meetings",
            tags=["meeting", "stenno"],
            source="import",
            slug=slug,
        )
    else:
        brain.update_note(
            slug,
            {
                "title": meeting["title"],
                "body": body,
                "tags": ["meeting", "stenno"],
                "folder": "meetings",
            },
        )
    return str(brain._note_path(slug))


def _meeting_slug(meeting: dict[str, Any]) -> str:
    lowered = str(meeting.get("title") or "meeting").strip().lower()
    leaf = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")[:60] or "meeting"
    return f"meetings/{leaf}-{str(meeting.get('id') or '')[:8]}"


def _wikilink(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or "@" in cleaned or "]]" in cleaned or "\n" in cleaned:
        return cleaned
    return f"[[{cleaned}]]"


def _meeting_markdown(
    meeting: dict[str, Any],
    actions: list[dict[str, Any]],
    project_name: str,
) -> str:
    lines = [f"# {meeting['title']}", "", "Related: [[Meetings]]"]
    attendees = [
        str(name) for name in meeting.get("attendees") or [] if str(name).strip()
    ]
    if attendees:
        lines.append("Attendees: " + ", ".join(_wikilink(name) for name in attendees))
    if project_name:
        lines.append(f"Project: {_wikilink(project_name)}")
    lines.extend(["", "## Summary", meeting.get("summary") or "No summary yet.", ""])
    lines.append("## Decisions")
    decisions = meeting.get("decisions") or []
    if decisions:
        lines.extend(f"- {item}" for item in decisions)
    else:
        lines.append("- None recorded.")
    lines.extend(["", "## Action items"])
    if actions:
        for action in actions:
            owner = str(action.get("owner") or "").strip()
            who = f" ({_wikilink(owner)})" if owner else ""
            priority = action.get("priority") or "P2"
            lines.append(f"- [{priority}] {action.get('title')}{who}")
    else:
        lines.append("- None recorded.")
    transcript = str(meeting.get("transcript") or "").strip()
    if transcript:
        lines.extend(["", "## Transcript", transcript[:8000]])
    lines.append("")
    return "\n".join(lines)


def _plain_followup(
    title: str,
    summary: str,
    decisions: list[str],
    actions: list[dict[str, Any]],
) -> str:
    lines = [
        "Hello,",
        "",
        f"Thanks for meeting about {title}.",
        "",
        "Summary:",
        summary,
        "",
    ]
    if decisions:
        lines.append("Decisions:")
        lines.extend(f"- {item}" for item in decisions)
        lines.append("")
    if actions:
        lines.append("Action items:")
        for action in actions:
            owner = f" ({action['owner']})" if action.get("owner") else ""
            lines.append(f"- [{action['priority']}] {action['title']}{owner}")
        lines.append("")
    lines.append("Please reply if anything here should be corrected.")
    return "\n".join(lines)


def _gather_context(meeting: dict[str, Any]) -> dict[str, Any]:
    project = None
    findings: list[dict[str, Any]] = []
    project_name = ""
    project_id = meeting.get("project_id")
    if project_id:
        try:
            from openjarvis.server.argus_store import get_argus_store

            argus = get_argus_store()
            project = argus.get_project(str(project_id))
            if project:
                project_name = str(project.get("name") or "")
                findings = argus.list_findings(
                    project_id=project["id"],
                    status="open",
                    limit=8,
                )
        except Exception:
            logger.info("Argus context was unavailable for Stenno prep")
    query = " ".join(
        part
        for part in (
            str(meeting.get("title") or ""),
            " ".join(str(name) for name in meeting.get("attendees") or []),
            project_name,
        )
        if part.strip()
    )
    hits: list[dict[str, Any]] = []
    if query.strip():
        try:
            from openjarvis.server.brain_store import get_brain_store

            hits = get_brain_store().recall(query, limit=6, include_neighbors=True)
        except Exception:
            logger.info("Brain recall was unavailable for Stenno prep")
    return {"project": project, "findings": findings, "hits": hits}


def _project_name(project_id: Any) -> str:
    if not project_id:
        return ""
    try:
        from openjarvis.server.argus_store import get_argus_store

        project = get_argus_store().get_project(str(project_id))
    except Exception:
        return ""
    if not project:
        return ""
    return str(project.get("name") or "")


def _store_vocabulary(store: StennoStore, meeting: dict[str, Any]) -> str:
    from openjarvis.server.stenno_store import apply_vocabulary

    return apply_vocabulary(
        str(meeting.get("transcript") or ""),
        store.list_vocabulary(),
    )


async def _model_json(prompt: str) -> dict[str, Any] | None:
    text = await _complete_text(prompt)
    if not text:
        return None
    return _extract_json(text)


async def _complete_text(prompt: str) -> str | None:
    model = select_stenno_model()
    if not model:
        return None
    from openjarvis.core.types import Message, Role
    from openjarvis.server.argus_runner import complete_model

    messages = [
        Message(role=Role.SYSTEM, content=_SYSTEM),
        Message(role=Role.USER, content=prompt[:14000]),
    ]
    try:
        return await complete_model(model, messages, 40.0)
    except Exception:
        logger.info("Stenno model call failed; using the rule fallback")
        return None


def _extract_json(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _prep_prompt(meeting: dict[str, Any], context: dict[str, Any]) -> str:
    project = context.get("project") or {}
    findings = context.get("findings") or []
    hits = context.get("hits") or []
    return "\n".join(
        [
            "Write a pre-meeting brief as JSON:",
            '{"prep_brief": "plain text brief"}',
            f"Title: {meeting.get('title')}",
            f"Attendees: {', '.join(meeting.get('attendees') or [])}",
            f"Argus project: {project.get('name') or 'none'}",
            "Project notes: "
            f"{project.get('description') or ''} {project.get('notes') or ''}",
            "Open findings:",
            *[
                f"- [{item.get('priority')}] {item.get('title')}: {item.get('summary')}"
                for item in findings[:8]
            ],
            "Brain notes:",
            *[
                f"- {item.get('title')}: {item.get('snippet') or ''}"
                for item in hits[:6]
            ],
        ]
    )


def _process_prompt(meeting: dict[str, Any]) -> str:
    transcript = str(meeting.get("transcript") or "")[:12000]
    return "\n".join(
        [
            "Process this transcript into JSON with keys summary, decisions, "
            "actions, followup_subject, followup_body.",
            "actions is a list of objects with title, owner, priority "
            "(P0, P1, or P2), due_date, and source_quote.",
            "followup_body is a plain-text email, not markdown.",
            f"Title: {meeting.get('title')}",
            f"Attendees: {', '.join(meeting.get('attendees') or [])}",
            "Transcript:",
            transcript or "(empty)",
        ]
    )


def _ask_prompt(
    question: str,
    meetings: list[dict[str, Any]],
    actions: list[dict[str, Any]],
) -> str:
    lines = [
        "Answer the question as JSON:",
        '{"answer": "...", "citations": ['
        '{"meeting_id": "", "title": "", "excerpt": ""}]}',
        "Cite only meeting ids from the notes below.",
        f"Question: {question}",
        "Meetings:",
    ]
    tokens = re.findall(r"[A-Za-z0-9]{3,}", question.lower())
    for meeting in meetings[:8]:
        lines.append(
            f"- id={meeting['id']} title={meeting['title']} "
            f"excerpt={_excerpt(meeting, tokens)[:400]}"
        )
    if actions:
        lines.append("Actions:")
        for action in actions[:8]:
            lines.append(
                f"- [{action['priority']}] {action['title']} "
                f"owner={action.get('owner') or ''}"
            )
    return "\n".join(lines)


def _coerce_process(
    payload: dict[str, Any] | None,
    meeting: dict[str, Any],
) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    summary = str(payload.get("summary") or "").strip()
    if not summary:
        return None
    decisions = (
        payload.get("decisions") if isinstance(payload.get("decisions"), list) else []
    )
    actions = _normalize_actions(payload.get("actions"))
    subject = str(payload.get("followup_subject") or f"Follow-up: {meeting['title']}")
    body = str(payload.get("followup_body") or "").strip()
    if not body:
        body = _plain_followup(
            meeting["title"],
            summary,
            [str(item) for item in decisions],
            actions,
        )
    return {
        "summary": summary[:4000],
        "decisions": [
            str(item).strip()[:500] for item in decisions if str(item).strip()
        ],
        "actions": actions,
        "followup_subject": subject[:300],
        "followup_body": body,
    }


def _normalize_actions(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    actions: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("task") or "").strip()
        if not title:
            continue
        priority = str(item.get("priority") or "P2").strip().upper()
        if priority not in ACTION_PRIORITIES:
            priority = "P2"
        status = str(item.get("status") or "open").strip().lower()
        if status not in ACTION_STATUSES:
            status = "open"
        due = item.get("due_date") or None
        if isinstance(due, str) and not due.strip():
            due = None
        actions.append(
            {
                "title": title[:300],
                "owner": str(item.get("owner") or item.get("assignee") or "").strip()[
                    :120
                ],
                "priority": priority,
                "due_date": due,
                "source_quote": str(item.get("source_quote") or "")[:1000],
                "status": status,
            }
        )
    return actions


def _excerpt(meeting: dict[str, Any], tokens: list[str]) -> str:
    summary = str(meeting.get("summary") or "").strip()
    if summary:
        return summary[:400]
    text = str(meeting.get("transcript") or "")
    lower = text.lower()
    for token in tokens:
        index = lower.find(token)
        if index >= 0:
            start = max(0, index - 80)
            return text[start : start + 320].strip()
    return text[:320].strip()


def _rule_citations(
    meetings: list[dict[str, Any]],
    tokens: list[str],
) -> list[dict[str, str]]:
    citations = []
    for meeting in meetings[:8]:
        citations.append(
            {
                "meeting_id": meeting["id"],
                "title": meeting["title"],
                "excerpt": _excerpt(meeting, tokens),
            }
        )
    return citations


def _known_citations(raw: Any, meetings: list[dict[str, Any]]) -> list[dict[str, str]]:
    by_id = {meeting["id"]: meeting for meeting in meetings}
    if not isinstance(raw, list):
        return []
    citations: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        meeting_id = str(item.get("meeting_id") or "")
        meeting = by_id.get(meeting_id)
        if meeting is None:
            continue
        excerpt = str(item.get("excerpt") or meeting.get("summary") or "")[:400]
        citations.append(
            {
                "meeting_id": meeting_id,
                "title": str(item.get("title") or meeting["title"]),
                "excerpt": excerpt,
            }
        )
    return citations


def _meetings_from_brain(store: StennoStore, question: str) -> list[dict[str, Any]]:
    try:
        from openjarvis.server.brain_store import get_brain_store

        hits = get_brain_store().recall(question, limit=6, include_neighbors=False)
    except Exception:
        return []
    wanted = {str(hit.get("slug") or "") for hit in hits}
    if not wanted:
        return []
    matched = []
    for meeting in store.list_meetings(limit=300):
        if meeting.get("brain_note_slug") in wanted:
            matched.append(meeting)
    return matched


def _remote_meeting(row: dict[str, Any]) -> dict[str, Any] | None:
    remote_id = str(row.get("id") or row.get("external_id") or "").strip()
    if not remote_id:
        return None
    title = str(row.get("title") or row.get("name") or "").strip() or "Synced meeting"
    status = str(row.get("status") or "completed").strip().lower()
    if status not in MEETING_STATUSES:
        status = "completed"
    summary = row.get("summary") if isinstance(row.get("summary"), str) else ""
    return {
        "title": title[:300],
        "project_id": row.get("project_id") or None,
        "scheduled_at": row.get("scheduled_at") or row.get("starts_at"),
        "started_at": row.get("started_at"),
        "ended_at": row.get("ended_at") or row.get("ends_at"),
        "status": status,
        "attendees": row.get("attendees")
        if row.get("attendees") is not None
        else row.get("attendees_json"),
        "transcript": row.get("transcript") or "",
        "summary": summary,
        "decisions": row.get("decisions")
        if row.get("decisions") is not None
        else row.get("decisions_json"),
        "followup_subject": row.get("followup_subject")
        or row.get("follow_up_subject")
        or "",
        "followup_body": row.get("followup_body") or row.get("follow_up_body") or "",
        "prep_brief": row.get("prep_brief") or "",
        "source": "supabase_sync",
        "external_id": f"supabase:{remote_id}",
        "_remote_id": remote_id,
    }


def _remote_action(
    row: dict[str, Any],
    meeting_ids: dict[str, str],
) -> dict[str, Any] | None:
    remote_id = str(row.get("id") or "").strip()
    title = str(row.get("title") or row.get("task") or row.get("text") or "").strip()
    if not remote_id or not title:
        return None
    priority = str(row.get("priority") or "P2").strip().upper()
    if priority not in ACTION_PRIORITIES:
        priority = "P2"
    status = str(row.get("status") or "open").strip().lower()
    if status not in ACTION_STATUSES:
        status = "open"
    remote_meeting = str(row.get("meeting_id") or "").strip()
    due = row.get("due_date") or row.get("due") or None
    if isinstance(due, str) and not due.strip():
        due = None
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", remote_id)[:48] or "item"
    return {
        "id": f"sb-{safe_id}",
        "meeting_id": meeting_ids.get(remote_meeting),
        "project_id": row.get("project_id") or None,
        "title": title[:300],
        "owner": str(row.get("owner") or row.get("assignee") or "").strip()[:120],
        "priority": priority,
        "rank": row.get("rank"),
        "due_date": due,
        "status": status,
        "source_quote": str(row.get("source_quote") or row.get("quote") or "")[:1000],
    }


def _supabase_get(base: str, key: str, table: str) -> list[dict[str, Any]]:
    endpoint = f"{base}/rest/v1/{table}?select=*&limit=500"
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
    }
    try:
        with httpx.Client(timeout=20.0, follow_redirects=False) as client:
            response = client.get(endpoint, headers=headers)
    except httpx.HTTPError as exc:
        raise ValueError("Stenno Supabase sync failed") from exc
    if response.status_code >= 400:
        raise ValueError(f"Supabase {table} returned HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise ValueError(f"Supabase {table} did not return JSON") from exc
    if not isinstance(payload, list):
        raise ValueError(f"Supabase {table} did not return a list")
    return [item for item in payload if isinstance(item, dict)]


def _host_addresses(host: str, port: int, *, resolve: bool) -> list[str]:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return [host]
    if not resolve:
        return []
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("URL host could not be resolved") from exc
    addresses = [str(info[4][0]).split("%", 1)[0] for info in infos if info[4]]
    if not addresses:
        raise ValueError("URL host could not be resolved")
    return addresses


def _is_blocked_ip(ip: str) -> bool:
    """True for loopback, private, link-local, multicast, and IPv6 ULA."""
    addr = ipaddress.ip_address(ip.split("%", 1)[0])
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    # ``is_global`` is True for some multicast addresses, so check it explicitly.
    if (
        addr.is_multicast
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_private
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    ):
        return True
    return False
