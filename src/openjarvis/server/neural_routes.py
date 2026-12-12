"""Read-only Central Brain topology.

Mounted under ``/v1/neural`` so :class:`AuthMiddleware` requires a session
cookie or Bearer key. The handler never writes Argus or the vault.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException

from openjarvis.server.neural_topology import build_topology

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/neural", tags=["neural"])


def register_neural_routes(app: Any) -> None:
    """Include the neural router once. Safe to call from app setup."""
    prefix = "/v1/neural/"
    if any(getattr(route, "path", "").startswith(prefix) for route in app.routes):
        return
    app.include_router(router)


@router.get("/topology")
async def neural_topology() -> dict[str, Any]:
    """Live Central Brain graph: core, stores, agents, projects, and edges."""
    from openjarvis.server.argus_store import get_argus_store
    from openjarvis.server.brain_store import get_brain_store

    try:
        argus = get_argus_store()
    except Exception as exc:
        logger.warning("Argus store unavailable for topology")
        raise HTTPException(status_code=503, detail="Topology unavailable") from exc
    brain = None
    try:
        brain = get_brain_store()
    except Exception:
        logger.warning("Brain store unavailable for topology", exc_info=True)
        brain = None
    try:
        return build_topology(argus, brain)
    except Exception as exc:
        logger.warning("Neural topology failed")
        raise HTTPException(status_code=503, detail="Topology unavailable") from exc
