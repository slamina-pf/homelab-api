"""Business rules for families and users (CODE-02, CODE-03).

There is no self sign-up: users are created by the CLI (first family and its ADMIN)
or by an ADMIN through the API, always inside the ADMIN's own family (SEC-02).
"""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from homelab_api.core.pagination import Page, PageParams, paginate
from homelab_api.core.ratelimit import FailureLimit
from homelab_api.core.redis import Redis
from homelab_api.core.request_meta import RequestMeta
from homelab_api.core.visibility import Visibility
from homelab_api.modules.audit import service as audit
from homelab_api.modules.audit.models import AuditEventType
from homelab_api.modules.auth import security
from homelab_api.modules.auth import service as auth_service
from homelab_api.modules.auth.schemas import AuthContext, SessionOut
from homelab_api.modules.files import service as files_service
from homelab_api.modules.files.clients import ObjectStore
from homelab_api.modules.files.models import FilePurpose
from homelab_api.modules.users.models import CALENDAR_PALETTE, Family, Role, User
from homelab_api.modules.users.schemas import (
    ChangePasswordIn,
    ProfileUpdate,
    ResetPasswordIn,
    UserCreate,
    UserOut,
    UserUpdate,
)

logger = logging.getLogger(__name__)


def cannot_change_self_error() -> ConflictError:
    """Return the 409 for an ADMIN changing their own role, status or password here."""
    return ConflictError(
        "You can't change your own role, deactivate yourself or reset your own password. "
        "Ask another ADMIN, or use change-password for your own password.",
        code="CANNOT_CHANGE_SELF",
    )


def last_admin_error() -> ConflictError:
    """Return the 409 for a change that would leave the family without an active ADMIN."""
    return ConflictError("The family must keep at least one active ADMIN.", code="LAST_ADMIN")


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


async def all_active_in_family(
    session: AsyncSession, family_id: uuid.UUID, user_ids: set[uuid.UUID]
) -> bool:
    """Check that every ID is an active member of a family. For other services.

    Args:
        session: Database session.
        family_id: The family.
        user_ids: The IDs to check.

    Returns:
        True if all of them are active members of ``family_id``.
    """
    found = await session.scalars(
        select(User.id).where(User.id.in_(user_ids), User.family_id == family_id, User.is_active)
    )
    return set(found.all()) == user_ids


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


async def _next_color(session: AsyncSession, family_id: uuid.UUID) -> str:
    """Pick the first palette colour nobody in the family has; cycle when all are used."""
    colors = list(
        (
            await session.scalars(select(User.calendar_color).where(User.family_id == family_id))
        ).all()
    )
    free = [c for c in CALENDAR_PALETTE if c not in colors]
    return free[0] if free else CALENDAR_PALETTE[len(colors) % len(CALENDAR_PALETTE)]


def _audit_value(value: object) -> str | None:
    return None if value is None else str(value)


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
        must_change_password=data.must_change_password,
        calendar_color=await _next_color(session, caller.family_id),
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

    was_required = user.must_change_password
    user.password_hash = await security.hash_password(data.new_password)
    user.must_change_password = False
    audit.record(
        session,
        AuditEventType.PASSWORD_CHANGED,
        family_id=caller.family_id,
        actor_id=caller.user_id,
        subject_user_id=caller.user_id,
        meta=meta,
        details={"was_required": True} if was_required else None,
    )
    # Commits the new hash, the audit row and the revocations together.
    await auth_service.revoke_other_sessions(session, redis, caller)
    if was_required:
        # Lift the block at once instead of when the cached session expires.
        await auth_service.refresh_cached_session(
            session, redis, caller, must_change_password=False
        )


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
        calendar_color=CALENDAR_PALETTE[0],
    )
    return await _insert_user(session, user, actor_id=None, meta=None, via="cli")


async def set_password(
    session: AsyncSession, redis: Redis, *, username: str, password: str
) -> User:
    """Reset a user's password, sign them out everywhere and lift any sign-in lock-out.

    Used by the CLI only. Unlike an ADMIN's reset, it doesn't force a password change:
    whoever runs it on the server is choosing the user's password with them.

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


async def _lock_active_admins(session: AsyncSession, family_id: uuid.UUID) -> set[uuid.UUID]:
    """Lock the family's active ADMIN rows until commit and return their IDs.

    Two ADMINs demoting or deactivating each other at the same moment both wait here,
    so the second one sees the first one's change and the family keeps an ADMIN.
    """
    rows = await session.scalars(
        select(User.id)
        .where(User.family_id == family_id, User.role == Role.ADMIN, User.is_active)
        .order_by(User.id)
        # FOR NO KEY UPDATE: admins still wait for each other, but rows that merely
        # reference a user (shares, events) don't, which could deadlock.
        .with_for_update(key_share=True)
    )
    return set(rows.all())


async def _ensure_admin_remains(
    session: AsyncSession, family_id: uuid.UUID, losing: uuid.UUID
) -> None:
    if not (await _lock_active_admins(session, family_id)) - {losing}:
        raise last_admin_error()


async def _get_other_member(session: AsyncSession, caller: AuthContext, user_id: uuid.UUID) -> User:
    """Return a member of the caller's family who isn't the caller (404 / 409)."""
    user = await get_in_family(session, caller, user_id)
    if user.id == caller.user_id:
        raise cannot_change_self_error()
    return user


async def update_member(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    user_id: uuid.UUID,
    data: UserUpdate,
    meta: RequestMeta,
) -> User:
    """Change a member's details or role. The route checks ``users.write``.

    A role change signs the member out everywhere, so no cached session keeps the old
    role's permissions.

    Args:
        session: Database session.
        redis: Redis client, to drop the member's cached sessions.
        caller: The authenticated ADMIN.
        user_id: The member to change.
        data: The fields to change (merge patch).
        meta: Where the request came from, for the audit log.

    Returns:
        The updated member.

    Raises:
        NotFoundError: No such member in the caller's family (SEC-02).
        ConflictError: ``CANNOT_CHANGE_SELF`` for the caller's own role;
            ``LAST_ADMIN`` when demoting the family's only active ADMIN.
    """
    user = await get_in_family(session, caller, user_id)
    changes: dict[str, dict[str, str | None]] = {}
    for field, value in data.model_dump(exclude_unset=True).items():
        if getattr(user, field) != value:
            changes[field] = {"from": _audit_value(getattr(user, field)), "to": _audit_value(value)}

    role_changed = "role" in changes
    if role_changed:
        if user.id == caller.user_id:
            raise cannot_change_self_error()
        if user.role == Role.ADMIN and user.is_active:
            await _ensure_admin_remains(session, caller.family_id, user.id)
    if not changes:
        return user

    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(user, field, value)
    audit.record(
        session,
        AuditEventType.MEMBER_UPDATED,
        family_id=caller.family_id,
        actor_id=caller.user_id,
        subject_user_id=user.id,
        meta=meta,
        details=changes,
    )
    if role_changed:
        await auth_service.revoke_all_for_user(session, redis, user.id)  # commits
    else:
        await session.commit()
    return user


async def deactivate_member(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    user_id: uuid.UUID,
    meta: RequestMeta,
) -> User:
    """Stop a member from signing in and sign them out everywhere. Idempotent.

    Their data stays; ``reactivate_member`` undoes this. The route checks ``users.write``.

    Args:
        session: Database session.
        redis: Redis client, to drop the member's cached sessions.
        caller: The authenticated ADMIN.
        user_id: The member to deactivate.
        meta: Where the request came from, for the audit log.

    Returns:
        The member, now inactive.

    Raises:
        NotFoundError: No such member in the caller's family (SEC-02).
        ConflictError: ``CANNOT_CHANGE_SELF`` for the caller; ``LAST_ADMIN`` for the
            family's only active ADMIN.
    """
    user = await _get_other_member(session, caller, user_id)
    if not user.is_active:
        return user
    if user.role == Role.ADMIN:
        await _ensure_admin_remains(session, caller.family_id, user.id)
    user.is_active = False
    audit.record(
        session,
        AuditEventType.MEMBER_DEACTIVATED,
        family_id=caller.family_id,
        actor_id=caller.user_id,
        subject_user_id=user.id,
        meta=meta,
    )
    await auth_service.revoke_all_for_user(session, redis, user.id)  # commits
    return user


async def reactivate_member(
    session: AsyncSession, caller: AuthContext, user_id: uuid.UUID, meta: RequestMeta
) -> User:
    """Let a deactivated member sign in again. Idempotent. The route checks ``users.write``.

    Args:
        session: Database session.
        caller: The authenticated ADMIN.
        user_id: The member to reactivate.
        meta: Where the request came from, for the audit log.

    Returns:
        The member, now active.

    Raises:
        NotFoundError: No such member in the caller's family (SEC-02).
    """
    user = await get_in_family(session, caller, user_id)
    if user.is_active:
        return user
    user.is_active = True
    audit.record(
        session,
        AuditEventType.MEMBER_REACTIVATED,
        family_id=caller.family_id,
        actor_id=caller.user_id,
        subject_user_id=user.id,
        meta=meta,
    )
    await session.commit()
    return user


async def reset_member_password(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    user_id: uuid.UUID,
    data: ResetPasswordIn,
    meta: RequestMeta,
) -> None:
    """Set a temporary password for a member. The route checks ``users.write``.

    The member is signed out everywhere, any sign-in lock-out is lifted, and they must
    choose their own password at their next sign-in.

    Args:
        session: Database session.
        redis: Redis client, for the session cache and lock-outs.
        caller: The authenticated ADMIN.
        user_id: The member whose password to reset.
        data: The temporary password.
        meta: Where the request came from, for the audit log.

    Raises:
        NotFoundError: No such member in the caller's family (SEC-02).
        ConflictError: ``CANNOT_CHANGE_SELF`` for the caller.
    """
    user = await _get_other_member(session, caller, user_id)
    user.password_hash = await security.hash_password(data.new_password)
    user.must_change_password = True
    audit.record(
        session,
        AuditEventType.PASSWORD_RESET,
        family_id=caller.family_id,
        actor_id=caller.user_id,
        subject_user_id=user.id,
        meta=meta,
        details={"via": "api"},
    )
    await auth_service.revoke_all_for_user(session, redis, user.id)  # commits
    try:
        await auth_service.clear_login_limits(redis, user.username)
    except ServiceUnavailableError:
        # The reset is already committed; a lock-out left in place expires on its own.
        logger.warning("Redis unreachable; sign-in lock-outs not lifted after a reset")


async def list_member_sessions(
    session: AsyncSession, caller: AuthContext, user_id: uuid.UUID, params: PageParams
) -> Page[SessionOut]:
    """List a member's active sessions. The route checks ``sessions.manage``.

    Args:
        session: Database session.
        caller: The authenticated ADMIN.
        user_id: The member.
        params: Pagination parameters.

    Returns:
        One page of the member's sessions, oldest first.

    Raises:
        NotFoundError: No such member in the caller's family (SEC-02).
    """
    user = await get_in_family(session, caller, user_id)
    return await auth_service.list_sessions(session, caller, params, user_id=user.id)


async def revoke_member_session(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    meta: RequestMeta,
) -> None:
    """Sign a member out of one device. The route checks ``sessions.manage``.

    Args:
        session: Database session.
        redis: Redis client.
        caller: The authenticated ADMIN.
        user_id: The member.
        session_id: The session to end.
        meta: Where the request came from, for the audit log.

    Raises:
        NotFoundError: No such member in the caller's family (SEC-02), or not an
            active session of theirs.
    """
    user = await get_in_family(session, caller, user_id)
    await auth_service.revoke_session_of(
        session,
        redis,
        caller,
        user_id=user.id,
        family_id=user.family_id,
        session_id=session_id,
        meta=meta,
    )


async def revoke_member_sessions(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    user_id: uuid.UUID,
    meta: RequestMeta,
) -> None:
    """Sign a member out everywhere. Idempotent. The route checks ``sessions.manage``.

    Args:
        session: Database session.
        redis: Redis client.
        caller: The authenticated ADMIN.
        user_id: The member.
        meta: Where the request came from, for the audit log.

    Raises:
        NotFoundError: No such member in the caller's family (SEC-02).
    """
    user = await get_in_family(session, caller, user_id)
    await auth_service.revoke_all_of(
        session, redis, caller, user_id=user.id, family_id=user.family_id, meta=meta
    )


async def update_profile(session: AsyncSession, caller: AuthContext, data: ProfileUpdate) -> User:
    """Change the caller's own display name, calendar colour or birth date.

    Not an audit event: these details aren't security-relevant.

    Args:
        session: Database session.
        caller: The authenticated caller.
        data: The fields to change (merge patch).

    Returns:
        The updated user.
    """
    user = await get_me(session, caller)
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(user, field, value)
    await session.commit()
    return user


async def set_avatar(
    session: AsyncSession,
    object_store: ObjectStore,
    caller: AuthContext,
    user_id: uuid.UUID,
    *,
    data: bytes,
    filename: str | None,
    meta: RequestMeta,
) -> User:
    """Store a new profile picture for a member and delete the old one.

    The route decides who may do this: members for themselves, ADMINs for anyone in the
    family. The picture is re-encoded to a 512 px WebP without metadata and is visible to
    the whole family.

    Args:
        session: Database session.
        object_store: The object store client.
        caller: The authenticated caller.
        user_id: Whose picture to set.
        data: The uploaded image.
        filename: The client's file name.
        meta: Where the request came from, for the audit log.

    Returns:
        The member, with the new ``avatar_file_id``.

    Raises:
        NotFoundError: No such member in the caller's family (SEC-02).
        ContentTooLargeError: The image is too big.
        UnsupportedMediaTypeError: Not a JPEG, PNG, WebP or GIF, or damaged.
        ServiceUnavailableError: The object store is unreachable.
    """
    user = await get_in_family(session, caller, user_id)
    new = await files_service.store(
        session,
        object_store,
        caller,
        data=data,
        filename=filename,
        purpose=FilePurpose.AVATAR,
        visibility=Visibility.FAMILY,
    )
    return await _replace_avatar(session, object_store, caller, user, new.id, meta)


async def remove_avatar(
    session: AsyncSession,
    object_store: ObjectStore,
    caller: AuthContext,
    user_id: uuid.UUID,
    meta: RequestMeta,
) -> None:
    """Remove a member's profile picture. Idempotent.

    Args:
        session: Database session.
        object_store: The object store client.
        caller: The authenticated caller.
        user_id: Whose picture to remove.
        meta: Where the request came from, for the audit log.

    Raises:
        NotFoundError: No such member in the caller's family (SEC-02).
    """
    user = await get_in_family(session, caller, user_id)
    if user.avatar_file_id is not None:
        await _replace_avatar(session, object_store, caller, user, None, meta)


async def _replace_avatar(
    session: AsyncSession,
    object_store: ObjectStore,
    caller: AuthContext,
    user: User,
    new_file_id: uuid.UUID | None,
    meta: RequestMeta,
) -> User:
    # Locked and re-read, so two uploads at once can't both replace the same old file and
    # leave one of the new ones unreferenced.
    await session.refresh(user, with_for_update=True)
    old_file_id = user.avatar_file_id
    user.avatar_file_id = new_file_id
    audit.record(
        session,
        AuditEventType.AVATAR_CHANGED,
        family_id=user.family_id,
        actor_id=caller.user_id,
        subject_user_id=user.id,
        meta=meta,
        details={"removed": True} if new_file_id is None else None,
    )
    await session.commit()
    if old_file_id is not None:
        old = await files_service.get_by_id(session, old_file_id)
        if old is not None:
            await files_service.delete(session, object_store, old)
    return user
