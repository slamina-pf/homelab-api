"""Business rules for families and users (CODE-02, CODE-03).

There is no self sign-up: users are created by the CLI (first family and its ADMIN)
or by an ADMIN through the API, always inside the ADMIN's own family (SEC-02).
"""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.errors import BadRequestError, ConflictError, NotFoundError
from homelab_api.core.pagination import Page, PageParams, paginate
from homelab_api.core.ratelimit import FailureLimit
from homelab_api.core.redis import Redis
from homelab_api.core.request_meta import RequestMeta
from homelab_api.modules.audit import service as audit
from homelab_api.modules.audit.models import AuditEventType
from homelab_api.modules.auth import security
from homelab_api.modules.auth import service as auth_service
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.users.models import Family, Role, User
from homelab_api.modules.users.schemas import ChangePasswordIn, UserCreate, UserOut

# Someone holding a stolen session token must not be able to guess the password.
PASSWORD_CHANGE_LIMIT = FailureLimit("password-user", limit=5, window_seconds=15 * 60)


async def get_by_username(session: AsyncSession, username: str) -> User | None:
    """Find a user by username, for sign-in.

    Args:
        session: Database session.
        username: Normalised (lowercase) username.

    Returns:
        The user, active or not, or None.
    """
    return await session.scalar(select(User).where(User.username == username))


async def get_by_id(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """Find a user by ID, without any family check. For other services, not routes.

    Args:
        session: Database session.
        user_id: The user's ID.

    Returns:
        The user, or None.
    """
    return await session.get(User, user_id)


async def get_me(session: AsyncSession, caller: AuthContext) -> User:
    """Return the signed-in user.

    Args:
        session: Database session.
        caller: The authenticated caller.

    Returns:
        The caller's user record.

    Raises:
        NotFoundError: The user was deleted while the request was in flight.
    """
    user = await session.get(User, caller.user_id)
    if user is None:
        raise NotFoundError("User not found.")
    return user


async def get_in_family(session: AsyncSession, caller: AuthContext, user_id: uuid.UUID) -> User:
    """Return a member of the caller's family.

    Args:
        session: Database session.
        caller: The authenticated caller.
        user_id: The user to fetch.

    Returns:
        The user.

    Raises:
        NotFoundError: No such user in the caller's family (SEC-02: users of other
            families look exactly like missing ones).
    """
    user = await session.scalar(
        select(User).where(User.id == user_id, User.family_id == caller.family_id)
    )
    if user is None:
        raise NotFoundError("User not found.")
    return user


async def list_in_family(
    session: AsyncSession, caller: AuthContext, params: PageParams
) -> Page[UserOut]:
    """List the members of the caller's family, oldest account first.

    Includes deactivated members (they carry ``is_active: false``).

    Args:
        session: Database session.
        caller: The authenticated caller.
        params: Pagination parameters.

    Returns:
        One page of the family's users.
    """
    stmt = select(User).where(User.family_id == caller.family_id)
    page = await paginate(session, stmt, User.id, params)
    return Page[UserOut](
        items=[UserOut.model_validate(u) for u in page.items], next_cursor=page.next_cursor
    )


async def _insert_user(
    session: AsyncSession,
    user: User,
    *,
    actor_id: uuid.UUID | None,
    meta: RequestMeta | None,
    via: str,
) -> User:
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("That username is already taken.", code="USERNAME_TAKEN") from exc
    audit.record(
        session,
        AuditEventType.MEMBER_CREATED,
        family_id=user.family_id,
        actor_id=actor_id,
        subject_user_id=user.id,
        meta=meta,
        details={"role": user.role.value, "via": via},
    )
    await session.commit()
    return user


async def create_user(
    session: AsyncSession, caller: AuthContext, data: UserCreate, meta: RequestMeta
) -> User:
    """Add a member to the caller's family. The route checks ``users.write``.

    Args:
        session: Database session.
        caller: The authenticated ADMIN.
        data: The new member's details.
        meta: Where the request came from, for the audit log.

    Returns:
        The created user.

    Raises:
        ConflictError: ``USERNAME_TAKEN`` if the username exists in any family.
    """
    user = User(
        family_id=caller.family_id,
        username=data.username,
        display_name=data.display_name,
        password_hash=await security.hash_password(data.password),
        role=data.role,
    )
    return await _insert_user(session, user, actor_id=caller.user_id, meta=meta, via="api")


async def change_password(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    data: ChangePasswordIn,
    meta: RequestMeta,
) -> None:
    """Change the caller's password and sign out their other devices.

    Args:
        session: Database session.
        redis: Redis client, for the rate limit and session cache.
        caller: The authenticated caller.
        data: Current and new password.
        meta: Where the request came from, for the audit log.

    Raises:
        TooManyRequestsError: Too many wrong current passwords recently.
        BadRequestError: ``WRONG_PASSWORD`` if ``current_password`` doesn't match.
        ServiceUnavailableError: Redis is down (the rate limit can't be enforced).
    """
    subject = str(caller.user_id)
    await PASSWORD_CHANGE_LIMIT.acquire(redis, subject)
    user = await get_me(session, caller)
    if not await security.verify_password(user.password_hash, data.current_password):
        raise BadRequestError("The current password is wrong.", code="WRONG_PASSWORD")
    await PASSWORD_CHANGE_LIMIT.reset(redis, subject)

    user.password_hash = await security.hash_password(data.new_password)
    audit.record(
        session,
        AuditEventType.PASSWORD_CHANGED,
        family_id=caller.family_id,
        actor_id=caller.user_id,
        subject_user_id=caller.user_id,
        meta=meta,
    )
    # Commits the new hash, the audit row and the revocations together.
    await auth_service.revoke_other_sessions(session, redis, caller)


async def create_family_with_admin(
    session: AsyncSession, *, family_name: str, username: str, display_name: str, password: str
) -> User:
    """Create a family and its first ADMIN. Used by the ``homelab-api`` CLI only.

    Args:
        session: Database session.
        family_name: Name of the household.
        username: Normalised username for the ADMIN.
        display_name: Name shown in the app.
        password: The ADMIN's password.

    Returns:
        The created ADMIN user.

    Raises:
        ConflictError: ``USERNAME_TAKEN`` if the username exists.
    """
    family = Family(name=family_name)
    session.add(family)
    await session.flush()
    user = User(
        family_id=family.id,
        username=username,
        display_name=display_name,
        password_hash=await security.hash_password(password),
        role=Role.ADMIN,
    )
    return await _insert_user(session, user, actor_id=None, meta=None, via="cli")


async def set_password(
    session: AsyncSession, redis: Redis, *, username: str, password: str
) -> User:
    """Reset a user's password, sign them out everywhere and lift any sign-in lock-out.

    Used by the CLI only.

    Args:
        session: Database session.
        redis: Redis client, to drop cached sessions.
        username: Normalised username.
        password: The new password.

    Returns:
        The updated user.

    Raises:
        NotFoundError: No user with that username.
    """
    user = await get_by_username(session, username)
    if user is None:
        raise NotFoundError("User not found.")
    user.password_hash = await security.hash_password(password)
    audit.record(
        session,
        AuditEventType.PASSWORD_RESET,
        family_id=user.family_id,
        actor_id=None,
        subject_user_id=user.id,
        details={"via": "cli"},
    )
    # Commits the new hash, the audit row and the revocations together.
    await auth_service.revoke_all_for_user(session, redis, user.id)
    await auth_service.clear_login_limits(redis, user.username)
    return user
