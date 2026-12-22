"""Sign-in, token checks and session revocation (CODE-02, CODE-03).

Postgres is the source of truth for sessions; Redis caches them (``auth/cache.py``)
and holds the sign-in rate limits. See the module docstrings there for failure modes.
"""

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.config import get_settings
from homelab_api.core.errors import (
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
    UnauthorizedError,
)
from homelab_api.core.pagination import Page, PageParams, paginate
from homelab_api.core.ratelimit import FailureLimit
from homelab_api.core.redis import Redis, RedisError, key
from homelab_api.core.request_meta import RequestMeta
from homelab_api.modules.audit import service as audit
from homelab_api.modules.audit.models import AuditEventType
from homelab_api.modules.auth import cache, security
from homelab_api.modules.auth.models import UserSession
from homelab_api.modules.auth.schemas import AuthContext, SessionOut, TokenOut
from homelab_api.modules.users import service as users_service

logger = logging.getLogger(__name__)

# Sign-in rate limits (SEC-06). Every attempt is reserved before the password is checked,
# so parallel requests can't slip past a limit.
#
# Trade-off between guessing and lock-out: a strict limit keyed on the username alone
# would let anyone who knows a username lock that person out. So the strict limit is per
# (username, IP); a stranger's failures don't block the owner on their own device. A much
# looser per-username limit still caps guesses spread over many IPs, and the per-IP limit
# stops one client trying a few passwords against every account.
_WINDOW = 15 * 60
LOGIN_USER_IP_LIMIT = FailureLimit("login-user-ip", limit=5, window_seconds=_WINDOW)
LOGIN_USER_LIMIT = FailureLimit("login-user", limit=30, window_seconds=_WINDOW)
LOGIN_IP_LIMIT = FailureLimit("login-ip", limit=20, window_seconds=_WINDOW)

# Revoked and expired sessions are kept this long (visible to nobody) before cleanup.
_CLEANUP_AFTER = timedelta(days=30)


def _now() -> datetime:
    return datetime.now(UTC)


def _next_expiry(created_at: datetime, now: datetime) -> datetime:
    settings = get_settings()
    return min(
        now + timedelta(days=settings.session_ttl_days),
        created_at + timedelta(days=settings.session_max_age_days),
    )


def missing_token_error() -> UnauthorizedError:
    """Return the 401 for a request without a bearer token."""
    return UnauthorizedError("Missing bearer token.", code="INVALID_TOKEN")


def invalid_token_error() -> UnauthorizedError:
    """Return the 401 for an unknown or revoked token, or a deactivated user."""
    return UnauthorizedError("The access token is invalid or revoked.", code="INVALID_TOKEN")


def password_change_required_error() -> ForbiddenError:
    """Return the 403 for a user who must set a new password before anything else."""
    return ForbiddenError(
        "Set a new password before doing anything else.", code="PASSWORD_CHANGE_REQUIRED"
    )


def session_expired_error() -> UnauthorizedError:
    """Return the 401 for a session that timed out."""
    return UnauthorizedError("The session has expired. Sign in again.", code="SESSION_EXPIRED")


async def login(
    session: AsyncSession,
    redis: Redis,
    *,
    username: str,
    password: str,
    meta: RequestMeta,
) -> TokenOut:
    """Check credentials and open a new session.

    Args:
        session: Database session.
        redis: Redis client, for rate limits and the session cache.
        username: Normalised username.
        password: Plain-text password.
        meta: Caller's IP (for the per-IP rate limit and the audit log) and user agent
            (stored to tell devices apart).

    Returns:
        The new session's token. The token is not stored and can't be shown again.

    Raises:
        TooManyRequestsError: Too many failed sign-ins for this username from this IP,
            for this username overall, or from this IP.
        UnauthorizedError: ``INVALID_CREDENTIALS``; the same error for an unknown
            username, a wrong password or a deactivated user, so none can be told apart.
        ServiceUnavailableError: Redis is down, so the rate limit can't be enforced.
    """
    client_ip = meta.ip or "unknown"
    limits = [
        (LOGIN_IP_LIMIT, client_ip),
        (LOGIN_USER_IP_LIMIT, f"{username}|{client_ip}"),
        (LOGIN_USER_LIMIT, username),
    ]
    acquired: list[tuple[FailureLimit, str]] = []
    try:
        for limit, subject in limits:
            await limit.acquire(redis, subject)
            acquired.append((limit, subject))
    except TooManyRequestsError:
        # Refused before any password check: don't charge the limits that let it through.
        for limit, subject in acquired:
            await limit.release(redis, subject)
        await _record_rate_limited(session, redis, username, client_ip, meta)
        raise

    user = await users_service.get_by_username(session, username)
    password_ok = await security.verify_password(user.password_hash if user else None, password)
    if user is None or not password_ok or not user.is_active:
        if user is not None:
            # Bounded by the rate limits above, so failures can't flood the log.
            audit.record(
                session,
                AuditEventType.LOGIN_FAILED,
                family_id=user.family_id,
                actor_id=None,
                subject_user_id=user.id,
                meta=meta,
                details={"reason": "WRONG_PASSWORD" if not password_ok else "DEACTIVATED"},
            )
            await session.commit()
        else:
            logger.info("Sign-in failed for an unknown username")
        raise UnauthorizedError("Wrong username or password.", code="INVALID_CREDENTIALS")
    await LOGIN_IP_LIMIT.release(redis, client_ip)
    await LOGIN_USER_IP_LIMIT.reset(redis, f"{username}|{client_ip}")
    await LOGIN_USER_LIMIT.release(redis, username)

    now = _now()
    await session.execute(
        delete(UserSession).where(
            UserSession.user_id == user.id,
            or_(
                UserSession.revoked_at < now - _CLEANUP_AFTER,
                UserSession.expires_at < now - _CLEANUP_AFTER,
            ),
        )
    )
    token = security.new_token()
    token_hash = security.hash_token(token)
    user_session = UserSession(
        user_id=user.id,
        token_hash=token_hash,
        expires_at=_next_expiry(now, now),
        last_used_at=now,
        user_agent=meta.user_agent,
    )
    session.add(user_session)
    await session.flush()
    audit.record(
        session,
        AuditEventType.LOGIN_SUCCEEDED,
        family_id=user.family_id,
        actor_id=user.id,
        subject_user_id=user.id,
        meta=meta,
        details={"session_id": str(user_session.id)},
    )
    await session.commit()

    await cache.put(
        redis,
        token_hash,
        AuthContext(
            session_id=user_session.id,
            user_id=user.id,
            family_id=user.family_id,
            role=user.role,
            session_created_at=user_session.created_at,
            expires_at=user_session.expires_at,
            must_change_password=user.must_change_password,
        ),
    )
    return TokenOut(
        access_token=token,
        expires_at=user_session.expires_at,
        session_id=user_session.id,
        must_change_password=user.must_change_password,
    )


async def _record_rate_limited(
    session: AsyncSession, redis: Redis, username: str, client_ip: str, meta: RequestMeta
) -> None:
    """Log a refused sign-in once per username, IP and window, if the user exists.

    Refused attempts keep coming while a limit holds; recording each one would let a
    client grow the log without bound, so only the first per window is kept.
    """
    try:
        first = await redis.set(
            key("audit-rate-limited", username, client_ip), "1", ex=_WINDOW, nx=True
        )
    except (RedisError, OSError):
        return
    if not first:
        return
    user = await users_service.get_by_username(session, username)
    if user is None:
        return
    audit.record(
        session,
        AuditEventType.LOGIN_RATE_LIMITED,
        family_id=user.family_id,
        actor_id=None,
        subject_user_id=user.id,
        meta=meta,
    )
    await session.commit()


async def _load_from_db(
    session: AsyncSession, token_hash: str, now: datetime
) -> tuple[AuthContext, datetime]:
    user_session = await session.scalar(
        select(UserSession).where(UserSession.token_hash == token_hash)
    )
    if user_session is None or user_session.revoked_at is not None:
        raise invalid_token_error()
    if user_session.expires_at <= now:
        raise session_expired_error()
    user = await users_service.get_by_id(session, user_session.user_id)
    if user is None or not user.is_active:
        raise invalid_token_error()
    ctx = AuthContext(
        session_id=user_session.id,
        user_id=user.id,
        family_id=user.family_id,
        role=user.role,
        session_created_at=user_session.created_at,
        expires_at=user_session.expires_at,
        must_change_password=user.must_change_password,
    )
    return ctx, user_session.last_used_at


async def _slide_expiry(
    session: AsyncSession, redis: Redis, token_hash: str, ctx: AuthContext, now: datetime
) -> AuthContext:
    new_expiry = _next_expiry(ctx.session_created_at, now)
    # The WHERE on revoked_at keeps a concurrent logout from being undone.
    result = await session.execute(
        update(UserSession)
        .where(UserSession.id == ctx.session_id, UserSession.revoked_at.is_(None))
        .values(last_used_at=now, expires_at=new_expiry)
    )
    await session.commit()
    if result.rowcount == 0:  # type: ignore[attr-defined]
        # Revoked in Postgres but still cached (e.g. revoked while Redis was down):
        # drop the entry so other requests stop accepting it too.
        await cache.revoke(redis, [token_hash])
        raise invalid_token_error()
    ctx = ctx.model_copy(update={"expires_at": new_expiry})
    await cache.put(redis, token_hash, ctx)
    return ctx


async def authenticate_token(session: AsyncSession, redis: Redis, token: str) -> AuthContext:
    """Resolve a bearer token to the calling user. Used by the ``current_user`` dependency.

    Reads Redis first and Postgres on a miss (or if Redis is down). Extends the
    session's expiry at most once per minute per session, across all replicas.

    Args:
        session: Database session.
        redis: Redis client.
        token: The bearer token from the ``Authorization`` header.

    Returns:
        The caller's context.

    Raises:
        UnauthorizedError: ``INVALID_TOKEN`` for unknown or revoked tokens and
            deactivated users; ``SESSION_EXPIRED`` when the session timed out.
    """
    token_hash = security.hash_token(token)
    now = _now()

    ctx = await cache.get(redis, token_hash)
    if ctx is not None and ctx.expires_at > now:
        if await cache.claim_touch(redis, ctx.session_id):
            ctx = await _slide_expiry(session, redis, token_hash, ctx, now)
        return ctx

    ctx, last_used_at = await _load_from_db(session, token_hash, now)
    if now - last_used_at >= timedelta(seconds=cache.TOUCH_INTERVAL_SECONDS):
        await cache.claim_touch(redis, ctx.session_id)
        return await _slide_expiry(session, redis, token_hash, ctx, now)
    await cache.put(redis, token_hash, ctx)
    return ctx


def _active(user_id: uuid.UUID, now: datetime) -> list:
    return [
        UserSession.user_id == user_id,
        UserSession.revoked_at.is_(None),
        UserSession.expires_at > now,
    ]


async def list_sessions(
    session: AsyncSession,
    caller: AuthContext,
    params: PageParams,
    *,
    user_id: uuid.UUID | None = None,
) -> Page[SessionOut]:
    """List a user's active sessions, oldest first.

    Args:
        session: Database session.
        caller: The authenticated caller.
        params: Pagination parameters.
        user_id: Whose sessions; defaults to the caller. The users service checks that
            another user is in the caller's family before passing their ID (SEC-02).

    Returns:
        One page of sessions; the one making this request is flagged ``current``.
    """
    stmt = select(UserSession).where(*_active(user_id or caller.user_id, _now()))
    page = await paginate(session, stmt, UserSession.id, params)
    items = [
        SessionOut.model_validate(s).model_copy(update={"current": s.id == caller.session_id})
        for s in page.items
    ]
    return Page[SessionOut](items=items, next_cursor=page.next_cursor)


async def get_session(
    session: AsyncSession, caller: AuthContext, session_id: uuid.UUID
) -> SessionOut:
    """Return one of the caller's active sessions.

    Args:
        session: Database session.
        caller: The authenticated caller.
        session_id: The session to fetch.

    Returns:
        The session.

    Raises:
        NotFoundError: Not an active session of the caller (SEC-02: other users'
            sessions look exactly like missing ones).
    """
    user_session = await session.scalar(
        select(UserSession).where(UserSession.id == session_id, *_active(caller.user_id, _now()))
    )
    if user_session is None:
        raise NotFoundError("Session not found.")
    out = SessionOut.model_validate(user_session)
    return out.model_copy(update={"current": user_session.id == caller.session_id})


async def _revoke(
    session: AsyncSession,
    redis: Redis,
    *conditions: object,
    before_commit: Callable[[int], None] | None = None,
) -> int:
    """Revoke the matching active sessions; ``before_commit(count)`` can add audit rows."""
    result = await session.execute(
        update(UserSession)
        .where(UserSession.revoked_at.is_(None), *conditions)  # type: ignore[arg-type]
        .values(revoked_at=_now())
        .returning(UserSession.token_hash)
    )
    hashes = list(result.scalars().all())
    if before_commit is not None:
        before_commit(len(hashes))
    await session.commit()
    await cache.revoke(redis, hashes)
    return len(hashes)


async def revoke_session(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    session_id: uuid.UUID,
    meta: RequestMeta,
) -> None:
    """Sign the caller out of one of their sessions (any device, including this one).

    Args:
        session: Database session.
        redis: Redis client, to drop the cached session.
        caller: The authenticated caller.
        session_id: The session to end.
        meta: Where the request came from, for the audit log.

    Raises:
        NotFoundError: Not an active session of the caller (SEC-02).
    """

    def audit_revoked(count: int) -> None:
        if count:
            audit.record(
                session,
                AuditEventType.SESSION_REVOKED,
                family_id=caller.family_id,
                actor_id=caller.user_id,
                subject_user_id=caller.user_id,
                meta=meta,
                details={"session_id": str(session_id)},
            )

    revoked = await _revoke(
        session,
        redis,
        UserSession.id == session_id,
        UserSession.user_id == caller.user_id,
        UserSession.expires_at > _now(),
        before_commit=audit_revoked,
    )
    if not revoked:
        raise NotFoundError("Session not found.")


async def logout(
    session: AsyncSession, redis: Redis, caller: AuthContext, meta: RequestMeta
) -> None:
    """End the session making the request.

    Args:
        session: Database session.
        redis: Redis client, to drop the cached session.
        caller: The authenticated caller.
        meta: Where the request came from, for the audit log.
    """
    audit.record(
        session,
        AuditEventType.SIGNED_OUT,
        family_id=caller.family_id,
        actor_id=caller.user_id,
        subject_user_id=caller.user_id,
        meta=meta,
        details={"session_id": str(caller.session_id)},
    )
    await _revoke(session, redis, UserSession.id == caller.session_id)


async def revoke_other_sessions(session: AsyncSession, redis: Redis, caller: AuthContext) -> int:
    """End every session of the caller except the current one (after a password change).

    Args:
        session: Database session.
        redis: Redis client, to drop the cached sessions.
        caller: The authenticated caller.

    Returns:
        How many sessions were ended.
    """
    return await _revoke(
        session,
        redis,
        UserSession.user_id == caller.user_id,
        UserSession.id != caller.session_id,
    )


async def revoke_all_for_user(session: AsyncSession, redis: Redis, user_id: uuid.UUID) -> int:
    """End every session of a user (password reset, deactivation, role change).

    Anything already added to ``session`` (e.g. the audit row for the change that
    causes this) is committed together with the revocation.

    Args:
        session: Database session.
        redis: Redis client, to drop the cached sessions.
        user_id: The user to sign out everywhere.

    Returns:
        How many sessions were ended.
    """
    return await _revoke(session, redis, UserSession.user_id == user_id)


async def clear_login_limits(redis: Redis, username: str) -> None:
    """Forget a username's failed sign-ins, e.g. after an admin resets the password.

    Args:
        redis: The Redis client.
        username: Normalised username.

    Raises:
        ServiceUnavailableError: Redis is unreachable.
    """
    await LOGIN_USER_LIMIT.reset(redis, username)
    pattern = LOGIN_USER_IP_LIMIT.key(f"{username}|*")
    try:
        keys = [k async for k in redis.scan_iter(match=pattern)]
        if keys:
            await redis.delete(*keys)
    except (RedisError, OSError) as exc:
        raise ServiceUnavailableError("Redis is unreachable.") from exc


async def revoke_session_of(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    session_id: uuid.UUID,
    meta: RequestMeta,
) -> None:
    """Sign a member out of one device, as an ADMIN (``sessions.manage``).

    Args:
        session: Database session.
        redis: Redis client, to drop the cached session.
        caller: The authenticated ADMIN.
        user_id: The member, already checked to be in the caller's family (SEC-02).
        family_id: The member's family, for the audit log.
        session_id: The session to end.
        meta: Where the request came from, for the audit log.

    Raises:
        NotFoundError: Not an active session of that member.
    """

    def audit_revoked(count: int) -> None:
        if count:
            audit.record(
                session,
                AuditEventType.SESSION_REVOKED,
                family_id=family_id,
                actor_id=caller.user_id,
                subject_user_id=user_id,
                meta=meta,
                details={"session_id": str(session_id)},
            )

    revoked = await _revoke(
        session,
        redis,
        UserSession.id == session_id,
        UserSession.user_id == user_id,
        UserSession.expires_at > _now(),
        before_commit=audit_revoked,
    )
    if not revoked:
        raise NotFoundError("Session not found.")


async def revoke_all_of(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    meta: RequestMeta,
) -> int:
    """Sign a member out everywhere, as an ADMIN (``sessions.manage``). Idempotent.

    Args:
        session: Database session.
        redis: Redis client, to drop the cached sessions.
        caller: The authenticated ADMIN.
        user_id: The member, already checked to be in the caller's family (SEC-02).
        family_id: The member's family, for the audit log.
        meta: Where the request came from, for the audit log.

    Returns:
        How many sessions were ended.
    """

    def audit_revoked(count: int) -> None:
        if count:
            audit.record(
                session,
                AuditEventType.ALL_SESSIONS_REVOKED,
                family_id=family_id,
                actor_id=caller.user_id,
                subject_user_id=user_id,
                meta=meta,
                details={"count": count},
            )

    return await _revoke(
        session, redis, UserSession.user_id == user_id, before_commit=audit_revoked
    )


async def refresh_cached_session(
    session: AsyncSession, redis: Redis, caller: AuthContext, **changes: object
) -> None:
    """Rewrite the caller's cached session after their user row changed.

    Used when the change must not wait for the cache entry to expire, e.g. clearing
    ``must_change_password``. Does nothing if the session was revoked meanwhile.

    Args:
        session: Database session.
        redis: Redis client.
        caller: The caller whose current session to refresh.
        **changes: ``AuthContext`` fields to change.
    """
    token_hash = await session.scalar(
        select(UserSession.token_hash).where(UserSession.id == caller.session_id)
    )
    if token_hash is not None:
        await cache.put(redis, token_hash, caller.model_copy(update=changes))
