"""Family members: my profile and password, list, add and manage members, avatars."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.config import get_settings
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
    PENDING_PASSWORD_AUTH_ERRORS,
    CurrentUser,
    CurrentUserPendingPasswordChange,
    forbidden_error,
    require_permission,
)
from homelab_api.modules.auth.permissions import permissions_for
from homelab_api.modules.auth.schemas import AuthContext, SessionOut
from homelab_api.modules.files.clients import ObjectStore, get_object_store
from homelab_api.modules.files.service import STORE_ERRORS
from homelab_api.modules.users import service
from homelab_api.modules.users.schemas import (
    ChangePasswordIn,
    MeOut,
    ProfileUpdate,
    ResetPasswordIn,
    UserCreate,
    UserOut,
    UserUpdate,
)

router = APIRouter(prefix="/users", tags=["users"])

DbSession = Annotated[AsyncSession, Depends(get_session)]
RedisClient = Annotated[Redis, Depends(get_redis)]
Store = Annotated[ObjectStore, Depends(get_object_store)]
AvatarUpload = Annotated[
    UploadFile, File(description="The picture: JPEG, PNG, WebP or GIF, as `multipart/form-data`.")
]
Admin = Annotated[AuthContext, Depends(require_permission("users.write"))]
SessionManager = Annotated[AuthContext, Depends(require_permission("sessions.manage"))]

USER_NOT_FOUND = NotFoundError("User not found.")


async def _read_capped(file: UploadFile) -> bytes:
    # One byte over the limit is enough for the service to refuse it (413) without
    # loading the rest into memory.
    return await file.read(get_settings().max_upload_bytes + 1)


@router.get(
    "/me",
    summary="Get my profile",
    status_code=status.HTTP_200_OK,
    response_model=MeOut,
    responses=problem_responses(*PENDING_PASSWORD_AUTH_ERRORS, USER_NOT_FOUND),
)
async def get_me(caller: CurrentUserPendingPasswordChange, session: DbSession) -> MeOut:
    """Return the signed-in user, including their role, family and permissions.

    `permissions` lists what the caller's role allows, so the app can hide actions the
    role can't use. It is a hint for the UI: every request is still checked. Works even
    while the user must change their password (`must_change_password: true`).
    """
    user = await service.get_me(session, caller)
    profile = UserOut.model_validate(user).model_dump()
    return MeOut(**profile, permissions=permissions_for(user.role))


@router.patch(
    "/me",
    summary="Change my profile",
    status_code=status.HTTP_200_OK,
    response_model=MeOut,
    responses=problem_responses(*AUTH_ERRORS, USER_NOT_FOUND),
)
async def update_me(body: ProfileUpdate, caller: CurrentUser, session: DbSession) -> MeOut:
    """Change my display name, calendar colour or birth date (JSON Merge Patch).

    Any role. Send only what changes; `birth_date: null` clears it. Username and role
    can't be changed here: an ADMIN changes roles with `PATCH /users/{user_id}`.
    """
    user = await service.update_profile(session, caller, body)
    profile = UserOut.model_validate(user).model_dump()
    return MeOut(**profile, permissions=permissions_for(user.role))


@router.put(
    "/me/avatar",
    summary="Set my profile picture",
    status_code=status.HTTP_200_OK,
    response_model=UserOut,
    responses=problem_responses(*AUTH_ERRORS, USER_NOT_FOUND, *STORE_ERRORS),
)
async def set_my_avatar(
    file: AvatarUpload,
    caller: CurrentUser,
    meta: RequestInfo,
    session: DbSession,
    object_store: Store,
) -> UserOut:
    """Upload my profile picture, replacing the current one.

    Any role. The picture is turned upright, shrunk to fit 512 px and saved as WebP
    without its metadata (such as where a photo was taken). The whole family can see it.
    Each upload gets a new `avatar_file_id`. Recorded in the audit log (`AVATAR_CHANGED`).
    """
    user = await service.set_avatar(
        session,
        object_store,
        caller,
        caller.user_id,
        data=await _read_capped(file),
        filename=file.filename,
        meta=meta,
    )
    return UserOut.model_validate(user)


@router.delete(
    "/me/avatar",
    summary="Remove my profile picture",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*AUTH_ERRORS, USER_NOT_FOUND),
)
async def remove_my_avatar(
    caller: CurrentUser, meta: RequestInfo, session: DbSession, object_store: Store
) -> None:
    """Delete my profile picture. Repeating it changes nothing.

    Any role. Recorded in the audit log (`AVATAR_CHANGED`).
    """
    await service.remove_avatar(session, object_store, caller, caller.user_id, meta)


@router.post(
    "/me:change-password",
    summary="Change my password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(
        BadRequestError("The current password is wrong.", code="WRONG_PASSWORD"),
        *PENDING_PASSWORD_AUTH_ERRORS,
        USER_NOT_FOUND,
        *service.PASSWORD_CHANGE_LIMIT.documented_errors(),
    ),
)
async def change_password(
    body: ChangePasswordIn,
    caller: CurrentUserPendingPasswordChange,
    meta: RequestInfo,
    session: DbSession,
    redis: RedisClient,
) -> None:
    """Change the caller's password.

    Needs the current password (`400 WRONG_PASSWORD` if it doesn't match; after 5
    wrong attempts in 15 minutes, `429`). Signs out every other device; the session
    making this request stays signed in. Clears `must_change_password`, so after an
    ADMIN's reset this is how the member gets full access back.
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
    caller: Admin,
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
    responses=problem_responses(*AUTH_ERRORS, USER_NOT_FOUND),
)
async def get_user(caller: CurrentUser, user_id: uuid.UUID, session: DbSession) -> UserOut:
    """Return a member of the caller's family. Users of other families return `404`."""
    return UserOut.model_validate(await service.get_in_family(session, caller, user_id))


@router.patch(
    "/{user_id}",
    summary="Change a family member",
    status_code=status.HTTP_200_OK,
    response_model=UserOut,
    responses=problem_responses(
        *AUTH_ERRORS,
        forbidden_error(),
        USER_NOT_FOUND,
        service.cannot_change_self_error(),
        service.last_admin_error(),
    ),
)
async def update_user(
    user_id: uuid.UUID,
    body: UserUpdate,
    caller: Admin,
    meta: RequestInfo,
    session: DbSession,
    redis: RedisClient,
) -> UserOut:
    """Change a member's name, role, calendar colour or birth date (JSON Merge Patch).

    ADMIN only (`users.write`). Send only what changes; `birth_date: null` clears it.
    Changing the role signs the member out on every device,
    so their next sign-in gets the new role's permissions. An ADMIN can't change their own
    role (`409 CANNOT_CHANGE_SELF`), and the family's last active ADMIN can't be demoted
    (`409 LAST_ADMIN`). Recorded in the audit log (`MEMBER_UPDATED`).
    """
    user = await service.update_member(session, redis, caller, user_id, body, meta)
    return UserOut.model_validate(user)


@router.put(
    "/{user_id}/avatar",
    summary="Set a family member's profile picture",
    status_code=status.HTTP_200_OK,
    response_model=UserOut,
    responses=problem_responses(*AUTH_ERRORS, forbidden_error(), USER_NOT_FOUND, *STORE_ERRORS),
)
async def set_user_avatar(
    user_id: uuid.UUID,
    file: AvatarUpload,
    caller: Admin,
    meta: RequestInfo,
    session: DbSession,
    object_store: Store,
) -> UserOut:
    """Upload a member's profile picture, e.g. for a small child.

    ADMIN only (`users.write`); members set their own with `PUT /users/me/avatar`, which
    describes how the picture is processed. Recorded in the audit log (`AVATAR_CHANGED`).
    """
    user = await service.set_avatar(
        session,
        object_store,
        caller,
        user_id,
        data=await _read_capped(file),
        filename=file.filename,
        meta=meta,
    )
    return UserOut.model_validate(user)


@router.delete(
    "/{user_id}/avatar",
    summary="Remove a family member's profile picture",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*AUTH_ERRORS, forbidden_error(), USER_NOT_FOUND),
)
async def remove_user_avatar(
    user_id: uuid.UUID,
    caller: Admin,
    meta: RequestInfo,
    session: DbSession,
    object_store: Store,
) -> None:
    """Delete a member's profile picture. Repeating it changes nothing.

    ADMIN only (`users.write`). Recorded in the audit log (`AVATAR_CHANGED`).
    """
    await service.remove_avatar(session, object_store, caller, user_id, meta)


@router.post(
    "/{user_id}:deactivate",
    summary="Deactivate a family member",
    status_code=status.HTTP_200_OK,
    response_model=UserOut,
    responses=problem_responses(
        *AUTH_ERRORS,
        forbidden_error(),
        USER_NOT_FOUND,
        service.cannot_change_self_error(),
        service.last_admin_error(),
    ),
)
async def deactivate_user(
    user_id: uuid.UUID, caller: Admin, meta: RequestInfo, session: DbSession, redis: RedisClient
) -> UserOut:
    """Stop a member from signing in and sign them out on every device.

    ADMIN only (`users.write`). Their data is kept; reactivate to undo. Deactivating an
    inactive member changes nothing. Not allowed on yourself (`409 CANNOT_CHANGE_SELF`)
    or on the family's last active ADMIN (`409 LAST_ADMIN`). Recorded in the audit log
    (`MEMBER_DEACTIVATED`).
    """
    return UserOut.model_validate(
        await service.deactivate_member(session, redis, caller, user_id, meta)
    )


@router.post(
    "/{user_id}:reactivate",
    summary="Reactivate a family member",
    status_code=status.HTTP_200_OK,
    response_model=UserOut,
    responses=problem_responses(*AUTH_ERRORS, forbidden_error(), USER_NOT_FOUND),
)
async def reactivate_user(
    user_id: uuid.UUID, caller: Admin, meta: RequestInfo, session: DbSession
) -> UserOut:
    """Let a deactivated member sign in again with their existing password.

    ADMIN only (`users.write`). Reactivating an active member changes nothing. Recorded
    in the audit log (`MEMBER_REACTIVATED`).
    """
    return UserOut.model_validate(await service.reactivate_member(session, caller, user_id, meta))


@router.post(
    "/{user_id}:reset-password",
    summary="Reset a family member's password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(
        *AUTH_ERRORS,
        forbidden_error(),
        USER_NOT_FOUND,
        service.cannot_change_self_error(),
    ),
)
async def reset_user_password(
    user_id: uuid.UUID,
    body: ResetPasswordIn,
    caller: Admin,
    meta: RequestInfo,
    session: DbSession,
    redis: RedisClient,
) -> None:
    """Give a member a temporary password, e.g. when they forgot theirs.

    ADMIN only (`users.write`). The member is signed out on every device and any sign-in
    lock-out is lifted. At their next sign-in they must choose their own password: until
    then their requests return `403 PASSWORD_CHANGE_REQUIRED`. For your own password use
    `POST /users/me:change-password` (`409 CANNOT_CHANGE_SELF`). Recorded in the audit log
    (`PASSWORD_RESET`).
    """
    await service.reset_member_password(session, redis, caller, user_id, body, meta)


@router.get(
    "/{user_id}/sessions",
    summary="List a family member's sessions",
    status_code=status.HTTP_200_OK,
    response_model=Page[SessionOut],
    responses=problem_responses(
        *PAGINATION_ERRORS, *AUTH_ERRORS, forbidden_error(), USER_NOT_FOUND
    ),
)
async def list_user_sessions(
    user_id: uuid.UUID, caller: SessionManager, page: PageQuery, session: DbSession
) -> Page[SessionOut]:
    """List the devices a member is signed in on, oldest first.

    ADMIN only (`sessions.manage`), e.g. to find a lost phone. Members of other families
    return `404`.
    """
    return await service.list_member_sessions(session, caller, user_id, page)


@router.delete(
    "/{user_id}/sessions",
    summary="Sign a family member out everywhere",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*AUTH_ERRORS, forbidden_error(), USER_NOT_FOUND),
)
async def revoke_user_sessions(
    user_id: uuid.UUID,
    caller: SessionManager,
    meta: RequestInfo,
    session: DbSession,
    redis: RedisClient,
) -> None:
    """End every session of a member. Their tokens stop working immediately.

    ADMIN only (`sessions.manage`). Repeating it changes nothing. Recorded in the audit
    log (`ALL_SESSIONS_REVOKED`) when at least one session was ended.
    """
    await service.revoke_member_sessions(session, redis, caller, user_id, meta)


@router.delete(
    "/{user_id}/sessions/{session_id}",
    summary="Sign a family member out of a device",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(
        *AUTH_ERRORS, forbidden_error(), USER_NOT_FOUND, NotFoundError("Session not found.")
    ),
)
async def revoke_user_session(
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    caller: SessionManager,
    meta: RequestInfo,
    session: DbSession,
    redis: RedisClient,
) -> None:
    """End one of a member's sessions, e.g. a lost phone. Its token stops working at once.

    ADMIN only (`sessions.manage`). Sessions already ended, or of someone else, return
    `404`. Recorded in the audit log (`SESSION_REVOKED`).
    """
    await service.revoke_member_session(session, redis, caller, user_id, session_id, meta)
