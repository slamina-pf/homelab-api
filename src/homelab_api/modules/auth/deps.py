"""The shared authentication and permission dependencies (SEC-01, SEC-03).

Every protected route takes ``caller: CurrentUser``; routes that need a permission add
``dependencies=[require_permission("users.write")]`` or take its return value.
Never read the ``Authorization`` header anywhere else.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import get_session
from homelab_api.core.errors import ApiError, ForbiddenError
from homelab_api.core.redis import Redis, get_redis
from homelab_api.modules.auth import service
from homelab_api.modules.auth.permissions import ALL_PERMISSIONS, has_permission
from homelab_api.modules.auth.schemas import AuthContext

_bearer = HTTPBearer(
    auto_error=False,
    description="Session token from `POST /api/v1/sessions`.",
)


async def current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(_bearer)],
    session: Annotated[AsyncSession, Depends(get_session)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> AuthContext:
    """Authenticate the request's bearer token.

    Args:
        request: The current request; its ``state.user_id`` is set for the access log.
        credentials: The parsed ``Authorization: Bearer`` header, if any.
        session: Database session.
        redis: Redis client.

    Returns:
        The caller's context.

    Raises:
        UnauthorizedError: No token, or ``INVALID_TOKEN`` / ``SESSION_EXPIRED``.
    """
    if credentials is None:
        raise service.missing_token_error()
    ctx = await service.authenticate_token(session, redis, credentials.credentials)
    request.state.user_id = str(ctx.user_id)  # read by the access log (OBS-02)
    return ctx


CurrentUser = Annotated[AuthContext, Depends(current_user)]

# The 401s any route taking ``CurrentUser`` can return; document them with
# ``problem_responses(*AUTH_ERRORS, ...)`` (DOC-07).
AUTH_ERRORS: tuple[ApiError, ...] = (
    service.missing_token_error(),
    service.invalid_token_error(),
    service.session_expired_error(),
)


def forbidden_error() -> ForbiddenError:
    """Return the 403 ``require_permission`` raises; also for ``problem_responses``."""
    return ForbiddenError("Your role is not allowed to do this.")


def require_permission(permission: str) -> Callable[[AuthContext], Awaitable[AuthContext]]:
    """Build a dependency that lets only roles with ``permission`` through.

    Args:
        permission: A ``<module>.<action>`` name from ``auth/permissions.py``.

    Returns:
        A dependency returning the caller's context, or raising ``ForbiddenError``.

    Raises:
        ValueError: ``permission`` isn't in the table, so a typo fails at import time
            instead of silently forbidding every role.
    """
    if permission not in ALL_PERMISSIONS:
        raise ValueError(f"Unknown permission {permission!r}; add it to auth/permissions.py")

    async def check(caller: CurrentUser) -> AuthContext:
        if not has_permission(caller.role, permission):
            raise forbidden_error()
        return caller

    return check
