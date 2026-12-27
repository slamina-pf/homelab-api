"""The one event system every module uses: save, publish, deliver.

1. A service calls ``emit`` next to its change and ``commit_and_publish`` instead of
   ``session.commit()``. The event row commits with the change, or not at all.
2. After the commit the event goes to Redis Pub/Sub, on its family's channel, which every
   API replica can hear. If that fails the change stays saved, and ``relay_pending``
   publishes the event later.
3. ``open_stream`` forwards to each connected browser the events its user may receive.

Messages say *what to load again*, never the data itself: the client asks the normal
endpoints, so permissions are checked in one place and the order of events doesn't
matter. An event can arrive twice, so consumers must tolerate repeats.

Something that must happen together with a change (closing a purchase records an
expense) is a direct call to the other module's service (CODE-04), not an event.
"""

import asyncio
import logging
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
from pydantic import ValidationError
from redis.asyncio.client import PubSub
from sqlalchemy import delete, inspect, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import SessionLocal
from homelab_api.core.errors import ServiceUnavailableError, TooManyRequestsError
from homelab_api.core.redis import Redis, RedisError, get_pubsub_redis, get_redis, key
from homelab_api.modules.auth.permissions import ALL_PERMISSIONS, has_permission
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.events.models import Event
from homelab_api.modules.events.schemas import EventMessage, EventOut
from homelab_api.modules.users.schemas import Role

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 20.0
# Streams end after this long and the browser reconnects, which checks the session, role
# and account again. It bounds how long a revoked session keeps receiving events.
STREAM_MAX_SECONDS = 300.0
# Per member and replica: plenty for every tab and device, but a client stuck in a
# reconnect loop can't use up the connections everyone shares (SEC-06).
MAX_STREAMS_PER_USER = 20
SUBSCRIBE_TIMEOUT_SECONDS = 2.0
RELAY_INTERVAL_SECONDS = 5.0
RELAY_BATCH = 100
# Younger events are still being published by the request that saved them.
RELAY_MIN_AGE = timedelta(seconds=5)

_PENDING = "homelab_pending_events"
_open_streams: Counter[uuid.UUID] = Counter()


def events_unavailable_error() -> ServiceUnavailableError:
    """Return the 503 for opening a stream while Redis is down."""
    return ServiceUnavailableError("Live updates are unavailable. Try again later.")


def too_many_streams_error() -> TooManyRequestsError:
    """Return the 429 for a member with too many streams open."""
    return TooManyRequestsError(60, "Too many live-update connections open.")


def _channel(family_id: uuid.UUID) -> str:
    return key("events", family_id)


def emit(
    session: AsyncSession,
    caller: AuthContext,
    type: str,
    *,
    resource_type: str,
    resource_id: uuid.UUID,
    permission: str,
    audience: Sequence[uuid.UUID] | None,
    payload: dict[str, Any] | None = None,
) -> None:
    """Add an event to the session; save it with ``commit_and_publish``.

    Args:
        session: The session holding the change being announced.
        caller: Who made the change.
        type: ``<resource>.<action>`` in the past tense, e.g. ``shopping_item.checked``.
        resource_type: Table name of the resource clients should load again.
        resource_id: That resource's ID.
        permission: What a member needs to receive it, e.g. ``shopping.read``.
        audience: Who may receive it, from ``sharing.service.audience_of(...)``; None for
            every member except GUESTs.
        payload: Facts for background consumers. Never sent to browsers; never secrets.

    Raises:
        ValueError: ``permission`` isn't in ``auth/permissions.py``; a typo would
            otherwise silently deliver the event to nobody.
    """
    if permission not in ALL_PERMISSIONS:
        raise ValueError(f"Unknown permission {permission!r}; add it to auth/permissions.py")
    event = Event(
        family_id=caller.family_id,
        actor_id=caller.user_id,
        type=type,
        resource_type=resource_type,
        resource_id=resource_id,
        permission=permission,
        audience=None if audience is None else list(audience),
        payload=payload or {},
    )
    session.add(event)
    session.info.setdefault(_PENDING, []).append(event)


async def commit_and_publish(session: AsyncSession, redis: Redis) -> None:
    """Commit the change with its events, then announce them.

    Only the commit can fail the request: once it succeeds the change is saved, and an
    event that couldn't be published is left for ``relay_pending``.

    Args:
        session: The session holding the change and its emitted events.
        redis: The Redis client.
    """
    emitted: list[Event] = session.info.pop(_PENDING, [])
    await session.commit()
    # Events from an earlier transaction that was rolled back were never saved.
    events = [event for event in emitted if inspect(event).persistent]
    if not events:
        return
    try:
        await _publish(redis, events)
        # Its own session: a failure here must not expire the caller's loaded rows.
        async with SessionLocal() as own:
            await _mark_published(own, events)
            await own.commit()
    except (RedisError, OSError, SQLAlchemyError):
        logger.warning("Could not publish %d event(s); the relay will retry", len(events))


async def _publish(redis: Redis, events: Sequence[Event]) -> None:
    async with redis.pipeline(transaction=False) as pipe:
        for event in events:
            message = EventMessage.model_validate(event)
            pipe.publish(_channel(event.family_id), message.model_dump_json())
        await pipe.execute()


async def _mark_published(session: AsyncSession, events: Sequence[Event]) -> None:
    await session.execute(
        update(Event)
        .where(Event.id.in_([event.id for event in events]))
        .values(published_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )


async def relay_pending(session: AsyncSession, redis: Redis) -> int:
    """Publish saved events that never reached Redis, oldest first.

    Safe to run on every replica at once: each locks the rows it takes and skips the
    ones another replica holds.

    Args:
        session: Database session.
        redis: The Redis client.

    Returns:
        How many events were published (at most ``RELAY_BATCH``).

    Raises:
        RedisError: Redis is still down; the events stay pending.
    """
    result = await session.scalars(
        select(Event)
        .where(Event.published_at.is_(None), Event.created_at < datetime.now(UTC) - RELAY_MIN_AGE)
        .order_by(Event.id)
        .limit(RELAY_BATCH)
        .with_for_update(skip_locked=True)
    )
    events = list(result.all())
    if events:
        await _publish(redis, events)
        await _mark_published(session, events)
    await session.commit()
    return len(events)


async def run_relay() -> None:
    """Call ``relay_pending`` forever; the app runs it as a background task."""
    failing = False
    while True:
        await asyncio.sleep(RELAY_INTERVAL_SECONDS)
        try:
            async with SessionLocal() as session:
                published = await relay_pending(session, get_redis())
        except Exception as exc:
            # Must outlive any outage. Logged once per outage, not every few seconds.
            if not failing:
                logger.warning("Event relay failing (%s); will keep trying", type(exc).__name__)
            failing = True
            continue
        failing = False
        if published:
            logger.info("Relayed %d pending event(s)", published)


async def prune(session: AsyncSession, *, older_than_days: int) -> int:
    """Delete events older than the retention period, in every family.

    Args:
        session: Database session.
        older_than_days: Events created before this many days ago are deleted.

    Returns:
        How many events were deleted.
    """
    cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
    result = await session.execute(delete(Event).where(Event.created_at < cutoff))
    await session.commit()
    return result.rowcount  # type: ignore[attr-defined]


def may_receive(caller: AuthContext, message: EventMessage) -> bool:
    """Check whether an event may be sent to a member.

    Args:
        caller: The member with an open stream.
        message: The event.

    Returns:
        True if it's from their family, their role has its permission and they're in its
        audience.
    """
    if message.family_id != caller.family_id or not has_permission(caller.role, message.permission):
        return False
    if message.audience is None:
        return caller.role != Role.GUEST
    return caller.user_id in message.audience


async def _subscribe(pubsub: PubSub, family_id: uuid.UUID) -> None:
    # The client has no read timeout, so a Redis that accepts connections but doesn't
    # answer would block here forever (SEC-07). TimeoutError is an OSError.
    async with asyncio.timeout(SUBSCRIBE_TIMEOUT_SECONDS):
        await pubsub.subscribe(_channel(family_id))
        # Redis confirms the subscription; from then on no event can be missed.
        while await pubsub.get_message(timeout=SUBSCRIBE_TIMEOUT_SECONDS) is None:
            pass


def _sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


async def _stream(caller: AuthContext) -> AsyncIterator[str]:
    if _open_streams[caller.user_id] >= MAX_STREAMS_PER_USER:
        raise too_many_streams_error()
    _open_streams[caller.user_id] += 1
    pubsub = get_pubsub_redis().pubsub()
    try:
        try:
            await _subscribe(pubsub, caller.family_id)
        except (RedisError, OSError) as exc:
            raise events_unavailable_error() from exc
        yield "retry: 2000\n" + _sse("ready", "{}")

        ends_at = time.monotonic() + STREAM_MAX_SECONDS
        while (left := ends_at - time.monotonic()) > 0:
            try:
                raw = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=min(HEARTBEAT_SECONDS, left)
                )
            except (RedisError, OSError):
                # End instead of resubscribing quietly: the browser reconnects and loads
                # everything again on ``ready``, covering what was missed.
                logger.warning("Redis connection lost; ending an event stream")
                return
            if raw is None:
                yield ": ping\n\n"  # keeps proxies from closing an idle connection
                continue
            try:
                message = EventMessage.model_validate_json(raw["data"])
            except ValidationError:
                logger.warning("Ignored an event message with an unknown shape")
                continue
            if may_receive(caller, message):
                yield _sse("change", EventOut(**message.model_dump()).model_dump_json())
    finally:
        _open_streams[caller.user_id] -= 1
        if not _open_streams[caller.user_id]:
            del _open_streams[caller.user_id]
        # Runs while the request is being cancelled when the browser leaves; without the
        # shield, closing would be cancelled too and leak the Redis connection.
        with anyio.CancelScope(shield=True):
            await pubsub.aclose()  # type: ignore[no-untyped-call]


async def open_stream(session: AsyncSession, caller: AuthContext) -> AsyncIterator[str]:
    """Start sending a member their family's events, as Server-Sent Events text.

    Args:
        session: The request's database session; returned to the pool right away, since a
            stream lasts minutes and doesn't need it.
        caller: The authenticated caller.

    Returns:
        The stream, already subscribed: ``ready`` first, then ``change`` messages.

    Raises:
        ServiceUnavailableError: Redis is unreachable.
        TooManyRequestsError: The member already has ``MAX_STREAMS_PER_USER`` open.
    """
    await session.close()
    stream = _stream(caller)
    # Run up to ``ready`` now, while a failure can still be a proper 503 response.
    ready = await anext(stream)

    async def chunks() -> AsyncIterator[str]:
        try:
            yield ready
            async for chunk in stream:
                yield chunk
        finally:
            with anyio.CancelScope(shield=True):
                await stream.aclose()  # type: ignore[attr-defined]

    return chunks()
