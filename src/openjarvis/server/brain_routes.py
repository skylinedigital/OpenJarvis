"""Protected ``/v1/brain`` routes for the Obsidian-style memory vault.

These handlers sit under ``/v1/`` so ``auth_middleware`` applies the session
cookie plus Origin check, or a Bearer ``OPENJARVIS_API_KEY``. They do not
implement a second auth path.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from openjarvis.server.brain_store import (
    BrainPathError,
    BrainStore,
    get_brain_store,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/brain", tags=["brain"])


class NoteWrite(BaseModel):
    """Create or replace a vault note."""

    title: str | None = None
    content: str | None = None
    body: str | None = None
    type: str | None = None
    folder: str | None = None
    tags: list[str] | None = None
    aliases: list[str] | None = None
    source: str | None = None
    pinned: bool | None = None
    slug: str | None = None


class RememberBody(BaseModel):
    """Capture a fact, message, or decision into the vault."""

    title: str | None = None
    content: str
    type: str | None = None
    tags: list[str] | None = None
    folder: str | None = None
    source: str | None = None


class ImportBody(BaseModel):
    """Batch of notes. Importing the same slug twice does not duplicate it."""

    notes: list[dict[str, Any]] = Field(default_factory=list)


class SettingsPatch(BaseModel):
    """Subset of brain recall and storage switches."""

    auto_recall_chat: bool | None = None
    auto_recall_argus: bool | None = None
    auto_store_argus: bool | None = None


def register_brain_routes(app: Any) -> None:
    """Include the brain router once."""
    prefix = "/v1/brain/"
    if any(getattr(route, "path", "").startswith(prefix) for route in app.routes):
        return
    app.include_router(router)


def _store(request: Request) -> BrainStore:
    brain = getattr(request.app.state, "brain", None)
    if brain is None:
        try:
            brain = get_brain_store()
        except Exception as exc:
            logger.warning("Brain vault is unavailable: %s", exc)
            raise HTTPException(
                status_code=503, detail="Brain vault is unavailable"
            ) from exc
        request.app.state.brain = brain
    return brain


def _guard(fn: Any) -> Any:
    try:
        return fn()
    except BrainPathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Note not found") from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail="Note already exists") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/summary")
async def brain_summary(request: Request) -> dict[str, Any]:
    """Counts, top tags, recent notes, and recall settings."""
    return _guard(lambda: _store(request).summary())


@router.get("/notes")
async def list_notes(
    request: Request,
    q: str = "",
    folder: str = "",
    tag: str = "",
    type: str = "",
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    """Search or filter the vault."""
    notes = _guard(
        lambda: _store(request).list_notes(
            query=q,
            folder=folder,
            tag=tag,
            type=type,
            limit=limit,
        )
    )
    return {"notes": notes}


@router.get("/notes/{slug:path}")
async def get_note(slug: str, request: Request) -> dict[str, Any]:
    """Return one note with backlinks, outlinks, and related FTS hits."""
    return _guard(lambda: _store(request).get_note_detail(slug))


@router.post("/notes", status_code=201)
async def create_note(body: NoteWrite, request: Request) -> dict[str, Any]:
    """Create a markdown note in the vault."""
    if not (body.title or "").strip():
        raise HTTPException(status_code=400, detail="title is required")
    note = _guard(
        lambda: _store(request).create_note(
            title=body.title or "",
            body=body.body if body.body is not None else (body.content or ""),
            type=body.type or "note",
            folder=body.folder,
            tags=body.tags,
            aliases=body.aliases,
            source=body.source or "manual",
            pinned=bool(body.pinned),
            slug=body.slug,
        )
    )
    return {"note": note}


@router.put("/notes/{slug:path}")
async def update_note(slug: str, body: NoteWrite, request: Request) -> dict[str, Any]:
    """Update note metadata or body and refresh the index."""
    updates = body.model_dump(exclude_unset=True)
    note = _guard(lambda: _store(request).update_note(slug, updates))
    return {"note": note}


@router.delete("/notes/{slug:path}", status_code=204)
async def delete_note(slug: str, request: Request) -> None:
    """Delete a note from the vault and the index."""
    _guard(lambda: _store(request).delete_note(slug))


@router.get("/recall")
async def recall(
    request: Request,
    q: str = "",
    limit: int = Query(default=8, ge=1, le=50),
    types: str = "",
) -> dict[str, Any]:
    """Rank notes with FTS5 and expand one hop of wikilinks."""
    type_list = [item.strip() for item in types.split(",") if item.strip()]
    hits = _guard(
        lambda: _store(request).recall(
            q,
            limit=limit,
            types=type_list or None,
            include_neighbors=True,
        )
    )
    return {"query": q, "hits": hits}


@router.post("/remember", status_code=201)
async def remember(body: RememberBody, request: Request) -> dict[str, Any]:
    """Save text into the vault and autolink known note titles."""
    note = _guard(
        lambda: _store(request).remember(
            content=body.content,
            title=body.title,
            type=body.type,
            tags=body.tags,
            folder=body.folder,
            source=body.source,
        )
    )
    return {"note": note}


@router.get("/graph")
async def graph(request: Request) -> dict[str, Any]:
    """Force-graph payload: nodes, wikilink and shared-tag edges, stats."""
    return _guard(lambda: _store(request).get_graph())


@router.post("/import")
async def import_notes(body: ImportBody, request: Request) -> dict[str, int]:
    """Idempotent batch import."""
    return _guard(lambda: _store(request).import_notes(body.notes))


@router.post("/sync-argus")
async def sync_argus(request: Request) -> dict[str, int]:
    """Upsert Argus agents, ventures, and assignments as linked vault notes."""
    from openjarvis.server.argus_store import get_argus_store

    try:
        argus = get_argus_store()
    except Exception as exc:
        logger.warning("Argus store is unavailable: %s", exc)
        raise HTTPException(
            status_code=503, detail="Argus store is unavailable"
        ) from exc
    return _guard(lambda: _store(request).sync_argus(argus))


@router.get("/settings")
async def get_settings(request: Request) -> dict[str, bool]:
    """Return chat and Argus recall switches."""
    return _guard(lambda: _store(request).get_settings())


@router.patch("/settings")
async def patch_settings(body: SettingsPatch, request: Request) -> dict[str, bool]:
    """Update chat and Argus recall switches."""
    patch = body.model_dump(exclude_unset=True)
    return _guard(lambda: _store(request).update_settings(patch))
