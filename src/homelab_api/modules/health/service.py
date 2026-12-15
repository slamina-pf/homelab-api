"""Checks the API's dependencies (OBS-03)."""

import logging
from importlib.metadata import version
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.modules.health.schemas import HealthOut

logger = logging.getLogger(__name__)


async def check(session: AsyncSession) -> HealthOut:
    """Check every hard dependency.

    Args:
        session: Database session used to reach PostgreSQL.

    Returns:
        Overall and per-dependency status. Never raises: a failing dependency is
        reported as ``error`` and logged.
    """
    try:
        await session.execute(text("SELECT 1"))
        db: Literal["ok", "error"] = "ok"
    except Exception:
        logger.exception("Database health check failed")
        db = "error"

    return HealthOut(
        status="ok" if db == "ok" else "degraded",
        version=version("homelab-api"),
        db=db,
    )
