"""Sign-in sessions: log in, log out, list and revoke devices."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import get_session
from homelab_api.core.errors import NotFoundError, UnauthorizedError, problem_responses
from homelab_api.core.pagination import PAGINATION_ERRORS, Page, PageQuery
from homelab_api.core.redis import Redis, get_redis
from homelab_api.core.request_meta import RequestInfo
from homelab_api.modules.auth import service
from homelab_api.modules.auth.deps import (
    AUTH_ERRORS,
    PENDING_PASSWORD_AUTH_ERRORS,
    CurrentUser,
    CurrentUserPendingPasswordChange,
)
from homelab_api.modules.auth.schemas import LoginIn, SessionOut, TokenOut

router = APIRouter(prefix="/sessions", tags=["sessions"])

DbSession = Annotated[AsyncSession, Depends(get_session)]
RedisClient = Annotated[Redis, Depends(get_redis)]


@router.post(
    "",
    summary="Sign in",
    status_code=status.HTTP_201_CREATED,
    response_model=TokenOut,
    responses=problem_responses(
        UnauthorizedError("Wrong username or password.", code="INVALID_CREDENTIALS"),
        *service.LOGIN_USER_IP_LIMIT.documented_errors(),
    ),
)
async def login(
    body: LoginIn,
    request: Request,
    response: Response,
    meta: RequestInfo,
    session: DbSession,
    redis: RedisClient,
) -> TokenOut:
    """Exchange a username and password for a session token.

    Public: no token needed. There is no sign-up; accounts are created by an ADMIN.
    A wrong password, an unknown username and a deactivated account all return the
    same `401 INVALID_CREDENTIALS`. If an ADMIN reset the password, the token comes with
    `must_change_password: true` and only works for `GET /users/me`,
    `POST /users/me:change-password` and signing out until a new password is set.
    After 5 failures for one username, or 20 from one IP, within 15 minutes, returns
    `429` with `Retry-After`. Returns `503` if the rate
    limiter's store (Redis) is down, rather than allowing unlimited guesses.
    """
    token = await service.login(
        session,
        redis,
        username=body.username,
        password=body.password,
        meta=meta,
    )
    response.headers["Location"] = str(
        request.url_for("get_session", session_id=token.session_id).path
    )
    return token


@router.get(
    "",
    summary="List my sessions",
    status_code=status.HTTP_200_OK,
    response_model=Page[SessionOut],
    responses=problem_responses(*PAGINATION_ERRORS, *AUTH_ERRORS),
)
async def list_sessions(
    caller: CurrentUser, page: PageQuery, session: DbSession
) -> Page[SessionOut]:
    """List the devices the caller is signed in on, oldest first.

    Only the caller's own active sessions; the one making this request has `current: true`.
    """
    return await service.list_sessions(session, caller, page)


@router.delete(
    "/current",
    summary="Sign out",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*PENDING_PASSWORD_AUTH_ERRORS),
)
async def logout(
    caller: CurrentUserPendingPasswordChange,
    meta: RequestInfo,
    session: DbSession,
    redis: RedisClient,
) -> None:
    """End the session making this request. Its token stops working immediately.

    Works even while the user must change their password.
    """
    await service.logout(session, redis, caller, meta)


@router.get(
    "/{session_id}",
    summary="Get one of my sessions",
    status_code=status.HTTP_200_OK,
    response_model=SessionOut,
    responses=problem_responses(*AUTH_ERRORS, NotFoundError("Session not found.")),
)
async def get_session(caller: CurrentUser, session_id: uuid.UUID, session: DbSession) -> SessionOut:
    """Return one of the caller's active sessions. Other users' sessions return `404`."""
    return await service.get_session(session, caller, session_id)


@router.delete(
    "/{session_id}",
    summary="Sign out a device",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*AUTH_ERRORS, NotFoundError("Session not found.")),
)
async def revoke_session(
    caller: CurrentUser,
    session_id: uuid.UUID,
    meta: RequestInfo,
    session: DbSession,
    redis: RedisClient,
) -> None:
    """End one of the caller's sessions, e.g. a lost phone. Its token stops working immediately.

    Other users' sessions, and sessions already ended, return `404`.
    """
    await service.revoke_session(session, redis, caller, session_id, meta)
