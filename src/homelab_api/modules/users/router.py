"""Family members: who am I, list and add members, change my password."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import get_session
from homelab_api.core.errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    problem_responses,
)
from homelab_api.core.pagination import PAGINATION_ERRORS, Page, PageQuery
from homelab_api.core.redis import Redis, get_redis
from homelab_api.core.request_meta import RequestInfo
from homelab_api.modules.auth.deps import (
    AUTH_ERRORS,
    CurrentUser,
    forbidden_error,
    require_permission,
)
from homelab_api.modules.auth.permissions import permissions_for
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.users import service
from homelab_api.modules.users.schemas import ChangePasswordIn, MeOut, UserCreate, UserOut

router = APIRouter(prefix="/users", tags=["users"])

DbSession = Annotated[AsyncSession, Depends(get_session)]
RedisClient = Annotated[Redis, Depends(get_redis)]


@router.get(
    "/me",
    summary="Get my profile",
    status_code=status.HTTP_200_OK,
    response_model=MeOut,
    responses=problem_responses(*AUTH_ERRORS, NotFoundError("User not found.")),
)
async def get_me(caller: CurrentUser, session: DbSession) -> MeOut:
    """Return the signed-in user, including their role, family and permissions.

    `permissions` lists what the caller's role allows, so the app can hide actions the
    role can't use. It is a hint for the UI: every request is still checked.
    """
    user = await service.get_me(session, caller)
    profile = UserOut.model_validate(user).model_dump()
    return MeOut(**profile, permissions=permissions_for(user.role))


@router.post(
    "/me:change-password",
    summary="Change my password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(
        BadRequestError("The current password is wrong.", code="WRONG_PASSWORD"),
        *AUTH_ERRORS,
        NotFoundError("User not found."),
        *service.PASSWORD_CHANGE_LIMIT.documented_errors(),
    ),
)
async def change_password(
    body: ChangePasswordIn,
    caller: CurrentUser,
    meta: RequestInfo,
    session: DbSession,
    redis: RedisClient,
) -> None:
    """Change the caller's password.

    Needs the current password (`400 WRONG_PASSWORD` if it doesn't match; after 5
    wrong attempts in 15 minutes, `429`). Signs out every other device; the session
    making this request stays signed in.
    """
    await service.change_password(session, redis, caller, body, meta)


@router.get(
    "",
    summary="List family members",
    status_code=status.HTTP_200_OK,
    response_model=Page[UserOut],
    responses=problem_responses(*PAGINATION_ERRORS, *AUTH_ERRORS),
)
async def list_users(caller: CurrentUser, page: PageQuery, session: DbSession) -> Page[UserOut]:
    """List the members of the caller's family, oldest account first.

    Any role can list their own family. Deactivated members are included, with
    `is_active: false`. Users of other families never appear.
    """
    return await service.list_in_family(session, caller, page)


@router.post(
    "",
    summary="Add a family member",
    status_code=status.HTTP_201_CREATED,
    response_model=UserOut,
    responses=problem_responses(
        *AUTH_ERRORS,
        forbidden_error(),
        ConflictError("That username is already taken.", code="USERNAME_TAKEN"),
    ),
)
async def create_user(
    body: UserCreate,
    request: Request,
    response: Response,
    caller: Annotated[AuthContext, Depends(require_permission("users.write"))],
    meta: RequestInfo,
    session: DbSession,
) -> UserOut:
    """Create an account for a family member. This is the only way to add users.

    ADMIN only (`users.write`). The new user joins the caller's family; the family
    can't be chosen. Usernames are unique across all families (`409 USERNAME_TAKEN`).
    """
    user = await service.create_user(session, caller, body, meta)
    response.headers["Location"] = str(request.url_for("get_user", user_id=user.id).path)
    return UserOut.model_validate(user)


@router.get(
    "/{user_id}",
    summary="Get a family member",
    status_code=status.HTTP_200_OK,
    response_model=UserOut,
    responses=problem_responses(*AUTH_ERRORS, NotFoundError("User not found.")),
)
async def get_user(caller: CurrentUser, user_id: uuid.UUID, session: DbSession) -> UserOut:
    """Return a member of the caller's family. Users of other families return `404`."""
    return UserOut.model_validate(await service.get_in_family(session, caller, user_id))
