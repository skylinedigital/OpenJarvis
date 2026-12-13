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

from openjarvis.server.argus_runner import (
    ArgusRunner,
    BudgetExceeded,
    checklist_template_catalog,
    resolve_checklist,
)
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


def _public_agent(agent: dict[str, Any]) -> dict[str, Any]:
    """Attach the checklist a run would use when the agent has none saved."""
    published = dict(agent)
    published["effective_checklist"] = resolve_checklist(agent, None)
    return published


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
    agents = get_argus_store().list_agents()
    return {"agents": [_public_agent(agent) for agent in agents]}


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: str) -> dict[str, Any]:
    agent = get_argus_store().get_agent(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return _public_agent(agent)


@router.patch("/agents/{agent_id}")
async def patch_agent(agent_id: str, request: Request) -> dict[str, Any]:
    """Update model, fallback, cadence, spend cap, prompt, or gates."""
    from openjarvis.server.guardrail_confirm import (
        is_falsey,
        is_raise,
        require_guardrail_confirmation,
    )
    from openjarvis.server.security_store import exceeds_daily_ceiling

    updates = await _json_object(request)
    store = get_argus_store()
    current = store.get_agent(agent_id)
    if current is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    needs_confirm = False
    if "requires_approval" in updates and is_falsey(updates.get("requires_approval")):
        # Clearing an approval gate, including on FORGE and DISPATCH.
        needs_confirm = True
    if "max_daily_spend_usd" in updates:
        try:
            new_cap = float(updates["max_daily_spend_usd"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail="max_daily_spend_usd must be a number"
            ) from exc
        if exceeds_daily_ceiling(new_cap):
            raise HTTPException(
                status_code=400,
                detail="daily_cap_usd cannot exceed the server ceiling",
            )
        if is_raise(new_cap, float(current.get("max_daily_spend_usd") or 0)):
            needs_confirm = True
    if needs_confirm:
        require_guardrail_confirmation(request.headers)
    try:
        return _public_agent(store.update_agent(agent_id, updates))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Agent not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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


def _agent_ids(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("agent_ids") or []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail="agent_ids must be a list")
    return [str(item) for item in raw if str(item).strip()]


def _scope_from_body(payload: dict[str, Any]) -> dict[str, Any]:
    scope = payload.get("scope")
    if scope is None:
        scope = {"mode": "assigned"}
    if not isinstance(scope, dict):
        raise HTTPException(status_code=400, detail="scope must be an object")
    return scope


@router.get("/checklist-templates")
async def list_checklist_templates() -> dict[str, Any]:
    """Role-based checklist presets. No private prompts are included."""
    return {"templates": checklist_template_catalog()}


@router.post("/batches/estimate")
async def estimate_batch(request: Request) -> dict[str, Any]:
    """Price a batch before any task is created."""
    payload = await _json_object(request)
    try:
        return _runner().estimate_batch(
            _agent_ids(payload),
            _scope_from_body(payload),
            max_tasks=payload.get("max_tasks"),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Agent not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/batches")
async def create_batch(request: Request) -> dict[str, Any]:
    """Launch a manual batch. Allowed while autonomy is off."""
    payload = await _json_object(request)
    custom = payload.get("custom_checklist") if "custom_checklist" in payload else None
    try:
        return _runner().launch_batch(
            agent_ids=_agent_ids(payload),
            scope=_scope_from_body(payload),
            name=str(payload.get("name") or ""),
            custom_checklist=custom,
            max_concurrency=payload.get("max_concurrency"),
            max_tasks=payload.get("max_tasks"),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Agent not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/batches")
async def list_batches(
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """Recent batch runs with progress counters."""
    store = get_argus_store()
    batches = []
    for batch in store.list_batches(limit=limit):
        batches.append(
            {
                **batch,
                "tasks": store.list_tasks(batch_id=batch["id"], limit=100),
                "checklist_summary": store.checklist_summary(batch["id"]),
            }
        )
    return {"batches": batches}


@router.get("/batches/{batch_id}")
async def get_batch(batch_id: str) -> dict[str, Any]:
    """Batch detail, its tasks, checklist counts, and spend."""
    store = get_argus_store()
    batch = store.get_batch(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found")
    tasks = store.list_tasks(batch_id=batch_id, limit=500)
    return {
        **batch,
        "tasks": tasks,
        "checklist_summary": store.checklist_summary(batch_id),
        "spend": {
            "estimated_cost_usd": batch["estimated_cost_usd"],
            "actual_cost_usd": batch["actual_cost_usd"],
        },
    }


@router.post("/batches/{batch_id}/cancel")
async def cancel_batch(batch_id: str) -> dict[str, Any]:
    """Cancel tasks in a batch that have not started."""
    try:
        return _runner().cancel_batch(batch_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Batch not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/tasks/{task_id}/trace")
async def task_trace(task_id: str) -> dict[str, Any]:
    """Thinking steps, checklist results, and findings for one task."""
    store = get_argus_store()
    task = store.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return {
        "task": task,
        "thinking_steps": store.list_run_steps(task_id),
        "checklist_results": store.list_checklist_results(task_id),
        "findings": store.list_findings(task_id=task_id, limit=100),
    }


@router.get("/settings")
async def get_settings() -> dict[str, Any]:
    """Return the kill switch, budget, and scheduler limits."""
    return get_argus_store().list_settings()


@router.patch("/settings")
async def patch_settings(request: Request) -> dict[str, Any]:
    """Toggle autonomy or update the global daily budget and tick limits.

    Turning autonomy on, or raising ``daily_cap_usd`` /
    ``global_daily_budget_usd``, requires the step-up confirmation header.
    """
    from openjarvis.server.guardrail_confirm import (
        is_raise,
        is_truthy,
        require_guardrail_confirmation,
    )
    from openjarvis.server.security_store import (
        exceeds_daily_ceiling,
        update_budget_limits,
    )

    updates = await _json_object(request)
    store = get_argus_store()
    current = store.list_settings()["values"]
    needs_confirm = False
    if "autonomy_enabled" in updates and is_truthy(updates.get("autonomy_enabled")):
        needs_confirm = True
    for key in ("daily_cap_usd", "global_daily_budget_usd"):
        if key not in updates:
            continue
        try:
            new_cap = float(updates[key])
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail=f"{key} must be a number"
            ) from exc
        if exceeds_daily_ceiling(new_cap):
            raise HTTPException(
                status_code=400,
                detail="daily_cap_usd cannot exceed the server ceiling",
            )
        previous = current.get("global_daily_budget_usd")
        if key == "daily_cap_usd":
            from openjarvis.server.security_store import get_budget_state

            previous = get_budget_state()["limits"]["daily_cap_usd"]
        if is_raise(new_cap, float(previous or 0)):
            needs_confirm = True
    if needs_confirm:
        require_guardrail_confirmation(request.headers)
    if "daily_cap_usd" in updates:
        try:
            update_budget_limits(daily_cap_usd=float(updates["daily_cap_usd"]))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return store.update_settings(updates)
