"""Health check endpoint (OBS-03)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import get_session
from homelab_api.core.redis import Redis, get_redis
from homelab_api.modules.health import service
from homelab_api.modules.health.schemas import HealthOut

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    summary="Check API health",
    status_code=status.HTTP_200_OK,
    response_model=HealthOut,
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": HealthOut,
            "description": "A dependency is down. Returns the health body, not problem+json "
            "(DEV-05).",
        }
    },
)
async def health(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> HealthOut:
    """Report whether the API, its database and Redis are working.

    Public: needs no authentication, so Docker, monitoring and Postman can call it.
    Returns 503 with `status: degraded` when a dependency is unreachable. The 503 body
    is the same health object so monitors can see which dependency failed (DEV-05).
    """
    result = await service.check(session, redis)
    if result.status != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return result
