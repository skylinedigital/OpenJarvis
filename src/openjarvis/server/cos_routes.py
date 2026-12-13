"""HTTP API for the Master Chief of Staff.

Every route is mounted under ``/v1/cos`` so the existing auth middleware
covers it. Master CoS never approves a gated Argus task by itself; the
approve route delegates to Argus, which still enforces spend caps.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from openjarvis.server.argus_runner import ArgusRunner, BudgetExceeded
from openjarvis.server.argus_store import get_argus_store
from openjarvis.server.cos_orchestrator import CosOrchestrator

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/cos", tags=["cos"])


def register_cos_routes(app: Any) -> None:
    """Include the CoS router once. Safe to call from app and api setup."""
    prefix = "/v1/cos/"
    if any(getattr(route, "path", "").startswith(prefix) for route in app.routes):
        return
    app.include_router(router)


def _orchestrator() -> CosOrchestrator:
    return CosOrchestrator()


def _argus_runner() -> ArgusRunner:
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
async def cos_summary() -> dict[str, Any]:
    """Master CoS status, latest brief, and the Argus roster."""
    return _orchestrator().summary()


@router.get("/config")
async def get_config() -> dict[str, Any]:
    return _orchestrator().get_config()


@router.patch("/config")
async def patch_config(request: Request) -> dict[str, Any]:
    from openjarvis.server.guardrail_confirm import (
        is_raise,
        require_guardrail_confirmation,
    )
    from openjarvis.server.security_store import exceeds_daily_ceiling

    updates = await _json_object(request)
    orchestrator = _orchestrator()
    if "daily_budget_usd" in updates and updates.get("daily_budget_usd") is not None:
        try:
            new_cap = float(updates["daily_budget_usd"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail="daily_budget_usd must be a number"
            ) from exc
        if exceeds_daily_ceiling(new_cap):
            raise HTTPException(
                status_code=400,
                detail="daily_cap_usd cannot exceed the server ceiling",
            )
        current = float(orchestrator.get_config().get("daily_budget_usd") or 0)
        if is_raise(new_cap, current):
            require_guardrail_confirmation(request.headers)
    try:
        return orchestrator.update_config(updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/decisions")
async def list_decisions() -> dict[str, Any]:
    """Pending approvals, unconfirmed directives, P0s, and budget stops."""
    return _orchestrator().get_decisions()


@router.post("/decisions/{task_id}/approve")
async def approve_decision(task_id: str) -> dict[str, Any]:
    """Run a human-gated Argus task. This does not bypass Argus."""
    try:
        return await _argus_runner().approve(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Task not found") from exc
    except BudgetExceeded as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/decisions/{task_id}/reject")
async def reject_decision(task_id: str) -> dict[str, Any]:
    """Cancel a human-gated Argus task."""
    try:
        return _argus_runner().cancel(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Task not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/briefs")
async def list_briefs(
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    return {"briefs": _orchestrator().store.list_briefs(limit=limit)}


@router.post("/briefs/generate")
async def generate_brief(request: Request) -> dict[str, Any]:
    period = "on_demand"
    raw = await request.body()
    if raw.strip():
        payload = await _json_object(request)
        if payload.get("period"):
            period = str(payload["period"])
    try:
        return await _orchestrator().generate_brief(period=period)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/directives")
async def list_directives(
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    return {"directives": _orchestrator().list_directives(limit=limit)}


@router.get("/directives/{directive_id}")
async def get_directive(directive_id: str) -> dict[str, Any]:
    try:
        return _orchestrator().get_directive(directive_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Directive not found") from exc


@router.post("/directives")
async def create_directive(request: Request) -> dict[str, Any]:
    """Plan a directive. Execution waits unless auto_execute is true."""
    payload = await _json_object(request)
    directive = payload.get("directive") or payload.get("text") or ""
    auto_execute = _as_bool(payload.get("auto_execute", False))
    try:
        return await _orchestrator().plan_directive(
            str(directive),
            auto_execute=auto_execute,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/directives/{directive_id}/execute")
async def execute_directive(directive_id: str) -> dict[str, Any]:
    try:
        return await _orchestrator().execute_directive(directive_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Directive not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/directives/{directive_id}/synthesize")
async def synthesize_directive(directive_id: str) -> dict[str, Any]:
    try:
        return await _orchestrator().synthesize_directive(directive_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Directive not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/directives/{directive_id}/cancel")
async def cancel_directive(directive_id: str) -> dict[str, Any]:
    try:
        return _orchestrator().cancel_directive(directive_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Directive not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
