"""HTTP API for the Argus portfolio control plane.

Every route is mounted under ``/v1/argus`` so the existing auth middleware
(session cookie plus Origin check, or Bearer ``OPENJARVIS_API_KEY``) covers
it. The handlers do not bypass that middleware.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from openjarvis.server.argus_runner import ArgusRunner, BudgetExceeded
from openjarvis.server.argus_store import get_argus_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/argus", tags=["argus"])


def register_argus_routes(app: Any) -> None:
    """Include the Argus router once. Safe to call from app and api setup."""
    prefix = "/v1/argus/"
    if any(getattr(route, "path", "").startswith(prefix) for route in app.routes):
        return
    app.include_router(router)


def _runner() -> ArgusRunner:
    return ArgusRunner(get_argus_store())


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="JSON object required") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON object required")
    return payload


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


@router.get("/summary")
async def argus_summary() -> dict[str, Any]:
    """Counts for the control-plane HUD, including the kill switch."""
    return get_argus_store().summary()


@router.post("/import")
async def argus_import(request: Request) -> dict[str, Any]:
    """Upsert a private export. Autonomy stays off unless preserve_autonomy."""
    payload = await _json_object(request)
    preserve = _as_bool(payload.get("preserve_autonomy", False))
    try:
        return get_argus_store().import_payload(
            payload,
            preserve_autonomy=preserve,
        )
    except Exception as exc:
        logger.warning("Argus import failed: %s", exc)
        raise HTTPException(status_code=400, detail="Import failed") from exc


@router.get("/agents")
async def list_agents() -> dict[str, Any]:
    """Return every imported agent, including model and approval settings."""
    return {"agents": get_argus_store().list_agents()}


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: str) -> dict[str, Any]:
    agent = get_argus_store().get_agent(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent


@router.patch("/agents/{agent_id}")
async def patch_agent(agent_id: str, request: Request) -> dict[str, Any]:
    """Update model, fallback, cadence, spend cap, prompt, or gates."""
    updates = await _json_object(request)
    try:
        return get_argus_store().update_agent(agent_id, updates)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Agent not found") from exc


@router.post("/agents/{agent_id}/run")
async def run_agent(agent_id: str, request: Request) -> dict[str, Any]:
    """Manual run. Allowed while autonomy is off. May wait for approval."""
    project_id = None
    raw = await request.body()
    if raw.strip():
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="JSON object required") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="JSON object required")
        project_id = payload.get("project_id") or None
    try:
        return await _runner().manual_run(agent_id, project_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Agent or venture not found",
        ) from exc
    except BudgetExceeded as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/projects")
async def list_projects() -> dict[str, Any]:
    """Return imported ventures."""
    return {"projects": get_argus_store().list_projects()}


@router.post("/projects")
async def create_project(request: Request) -> dict[str, Any]:
    payload = await _json_object(request)
    try:
        return get_argus_store().create_project(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/projects/{project_id}")
async def patch_project(project_id: str, request: Request) -> dict[str, Any]:
    updates = await _json_object(request)
    try:
        return get_argus_store().update_project(project_id, updates)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Venture not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/assignments")
async def list_assignments() -> dict[str, Any]:
    return {"assignments": get_argus_store().list_assignments()}


@router.post("/assignments")
async def create_assignment(request: Request) -> dict[str, Any]:
    payload = await _json_object(request)
    try:
        return get_argus_store().create_assignment(payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/assignments/{assignment_id}")
async def delete_assignment(assignment_id: str) -> dict[str, Any]:
    if not get_argus_store().delete_assignment(assignment_id):
        raise HTTPException(status_code=404, detail="Assignment not found")
    return {"deleted": True, "id": assignment_id}


@router.get("/tasks")
async def list_tasks(
    status: str | None = None,
    agent_id: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    return {
        "tasks": get_argus_store().list_tasks(
            status=status,
            agent_id=agent_id,
            limit=limit,
        )
    }


@router.post("/tasks/{task_id}/approve")
async def approve_task(task_id: str) -> dict[str, Any]:
    """Run a human-gated task. This is an operator action, not a schedule."""
    try:
        return await _runner().approve(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Task not found") from exc
    except BudgetExceeded as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> dict[str, Any]:
    try:
        return _runner().cancel(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Task not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/findings")
async def list_findings(
    status: str | None = None,
    priority: str | None = None,
    agent_id: str | None = None,
    project_id: str | None = None,
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    return {
        "findings": get_argus_store().list_findings(
            status=status,
            priority=priority,
            agent_id=agent_id,
            project_id=project_id,
            limit=limit,
        )
    }


@router.patch("/findings/{finding_id}")
async def patch_finding(finding_id: str, request: Request) -> dict[str, Any]:
    """Acknowledge, resolve, or dismiss a finding."""
    updates = await _json_object(request)
    try:
        return get_argus_store().update_finding(finding_id, updates)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Finding not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/settings")
async def get_settings() -> dict[str, Any]:
    """Return the kill switch, budget, and scheduler limits."""
    return get_argus_store().list_settings()


@router.patch("/settings")
async def patch_settings(request: Request) -> dict[str, Any]:
    """Toggle autonomy or update the global daily budget and tick limits."""
    updates = await _json_object(request)
    return get_argus_store().update_settings(updates)
