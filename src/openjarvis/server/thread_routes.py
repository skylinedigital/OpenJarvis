"""HTTP API for server-side chat threads."""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from openjarvis.server.thread_store import get_thread_store

router = APIRouter(prefix="/api/threads", tags=["threads"])

_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_ROLES = {"user", "assistant", "system"}


class ThreadCreate(BaseModel):
    id: str | None = None
    title: str = ""
    model: str = ""


class MessageCreate(BaseModel):
    id: str | None = None
    role: str
    content: str
    model: str = ""


class BranchCreate(BaseModel):
    message_id: str | None = None
    message: MessageCreate = Field(description="Chosen reply to commit on the branch.")


def _check_id(value: str | None, *, what: str) -> str | None:
    if value is None or value == "":
        return None
    if not _ID.fullmatch(value):
        raise HTTPException(status_code=400, detail=f"Invalid {what}")
    return value


def _check_role(role: str) -> str:
    if role not in _ROLES:
        raise HTTPException(status_code=400, detail="Invalid message role")
    return role


@router.get("")
async def list_threads() -> dict[str, list[dict]]:
    return {"threads": get_thread_store().list_threads()}


@router.post("")
async def create_thread(body: ThreadCreate) -> dict:
    thread_id = _check_id(body.id, what="thread id")
    return get_thread_store().create_thread(
        thread_id=thread_id,
        title=body.title.strip(),
        model=body.model.strip(),
    )


@router.get("/{thread_id}")
async def get_thread(thread_id: str) -> dict:
    checked = _check_id(thread_id, what="thread id")
    thread = get_thread_store().get_thread(checked or "")
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    return thread


@router.post("/{thread_id}/messages")
async def add_message(thread_id: str, body: MessageCreate) -> dict:
    checked = _check_id(thread_id, what="thread id")
    message_id = _check_id(body.id, what="message id")
    try:
        return get_thread_store().append_message(
            checked or "",
            message_id=message_id,
            role=_check_role(body.role),
            content=body.content,
            model=body.model.strip(),
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Thread not found") from None


@router.post("/{thread_id}/branch")
async def branch_thread(thread_id: str, body: BranchCreate) -> dict:
    checked = _check_id(thread_id, what="thread id")
    message_id = _check_id(body.message_id, what="message id")
    try:
        return get_thread_store().branch_thread(
            checked or "",
            message_id=message_id,
            role=_check_role(body.message.role),
            content=body.message.content,
            model=body.message.model.strip(),
        )
    except KeyError as exc:
        missing = str(exc.args[0]) if exc.args else ""
        if missing == (checked or ""):
            raise HTTPException(status_code=404, detail="Thread not found") from None
        raise HTTPException(status_code=404, detail="Message not found") from None


@router.delete("/{thread_id}", status_code=204)
async def delete_thread(thread_id: str) -> None:
    checked = _check_id(thread_id, what="thread id")
    if not get_thread_store().delete_thread(checked or ""):
        raise HTTPException(status_code=404, detail="Thread not found")
