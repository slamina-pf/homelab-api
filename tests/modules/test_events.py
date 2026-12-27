"""The event system: saved with the change, published, delivered to the right people."""

import asyncio
import json
import socket
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
import uvicorn
from httpx import AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import engine
from homelab_api.core.redis import Redis, get_pubsub_redis, key
from homelab_api.main import app
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.events import service as events
from homelab_api.modules.events.models import Event
from homelab_api.modules.events.schemas import EventMessage
from homelab_api.modules.users.models import Role
from tests.conftest import Account, BrokenRedis, MakeUser, bearer, login


def ctx(account: Account) -> AuthContext:
    now = datetime.now(UTC)
    return AuthContext(
        session_id=uuid.uuid4(),
        user_id=account.user.id,
        family_id=account.user.family_id,
        role=account.user.role,
        session_created_at=now,
        expires_at=now,
    )


def emit(session: AsyncSession, caller: AuthContext, **overrides) -> uuid.UUID:
    resource_id = uuid.uuid4()
    values = {
        "resource_type": "shopping_lists",
        "resource_id": resource_id,
        "permission": "shopping.read",
        "audience": None,
        **overrides,
    }
    events.emit(session, caller, "shopping_item.checked", **values)
    return resource_id


async def saved(session: AsyncSession, resource_id: uuid.UUID) -> Event | None:
    return await session.scalar(
        select(Event)
        .where(Event.resource_id == resource_id)
        .execution_options(populate_existing=True)
    )


# --- Saving and publishing ---------------------------------------------------------


async def test_event_is_saved_and_marked_published(
    db: AsyncSession, redis: Redis, make_user: MakeUser
) -> None:
    caller = ctx(await make_user())
    resource_id = emit(db, caller, payload={"name": "Leche"})
    await events.commit_and_publish(db, redis)

    event = await saved(db, resource_id)
    assert event is not None
    assert (event.family_id, event.actor_id) == (caller.family_id, caller.user_id)
    assert event.payload == {"name": "Leche"}
    assert event.published_at is not None


async def test_rolled_back_event_never_exists(
    db: AsyncSession, redis: Redis, make_user: MakeUser
) -> None:
    caller = ctx(await make_user())
    dropped = emit(db, caller)
    await db.flush()
    await db.rollback()

    kept = emit(db, caller)
    await events.commit_and_publish(db, redis)

    assert await saved(db, dropped) is None
    assert await saved(db, kept) is not None


async def test_unknown_permission_is_refused(db: AsyncSession, make_user: MakeUser) -> None:
    with pytest.raises(ValueError, match="Unknown permission"):
        emit(db, ctx(await make_user()), permission="shoping.read")


async def _backdate(db: AsyncSession, resource_id: uuid.UUID, age: timedelta) -> None:
    await db.execute(
        update(Event)
        .where(Event.resource_id == resource_id)
        .values(created_at=datetime.now(UTC) - age)
    )
    await db.commit()


async def test_redis_outage_keeps_the_change_and_the_relay_publishes_it(
    db: AsyncSession, redis: Redis, make_user: MakeUser
) -> None:
    resource_id = emit(db, ctx(await make_user()))
    await events.commit_and_publish(db, BrokenRedis())  # type: ignore[arg-type]
    event = await saved(db, resource_id)
    assert event is not None and event.published_at is None

    # Too recent: the request that saved it could still be publishing it.
    await events.relay_pending(db, redis)
    assert (await saved(db, resource_id)).published_at is None

    await _backdate(db, resource_id, timedelta(minutes=1))
    assert await events.relay_pending(db, redis) >= 1
    assert (await saved(db, resource_id)).published_at is not None


async def test_prune_deletes_only_old_events(
    db: AsyncSession, redis: Redis, make_user: MakeUser
) -> None:
    caller = ctx(await make_user())
    old, recent = emit(db, caller), emit(db, caller)
    await events.commit_and_publish(db, redis)
    await _backdate(db, old, timedelta(days=31))

    assert await events.prune(db, older_than_days=30) >= 1
    assert await saved(db, old) is None
    assert await saved(db, recent) is not None


# --- Who receives what -------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "permission", "audience", "expected"),
    [
        (Role.ADULT, "shopping.read", None, True),
        (Role.CHILD, "shopping.read", None, True),
        (Role.CHILD, "finances.read", None, False),
        (Role.CHILD, "finances.read", "me", False),
        (Role.GUEST, "calendar.read", None, False),
        (Role.GUEST, "calendar.read", "me", True),
        (Role.ADMIN, "shopping.read", "someone else", False),
    ],
)
async def test_may_receive(
    make_user: MakeUser, role: Role, permission: str, audience: str | None, expected: bool
) -> None:
    caller = ctx(await make_user(role))
    members = {None: None, "me": [caller.user_id], "someone else": [uuid.uuid4()]}
    message = EventMessage(
        id=uuid.uuid4(),
        type="thing.changed",
        resource_type="things",
        resource_id=uuid.uuid4(),
        family_id=caller.family_id,
        permission=permission,
        audience=members[audience],
    )
    assert events.may_receive(caller, message) is expected
    other_family = message.model_copy(update={"family_id": uuid.uuid4()})
    assert events.may_receive(caller, other_family) is False


# --- The stream --------------------------------------------------------------------
# Against a real server: httpx's ASGI transport only returns once a response ends.


@pytest.fixture
async def server() -> AsyncIterator[AsyncClient]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, lifespan="off", log_config=None, timeout_graceful_shutdown=1)
        running = uvicorn.Server(config)
        task = asyncio.create_task(running.serve(sockets=[sock]))
        async with asyncio.timeout(5):
            while not running.started:  # noqa: ASYNC110 (uvicorn only offers a flag)
                await asyncio.sleep(0.01)
        try:
            async with AsyncClient(
                base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", timeout=5
            ) as client:
                yield client
        finally:
            running.should_exit = True
            await task


async def messages(response: Response) -> AsyncIterator[tuple[str, dict]]:
    name = ""
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            yield name, json.loads(line.removeprefix("data: "))


@asynccontextmanager
async def stream(server: AsyncClient, account: Account) -> AsyncIterator[AsyncIterator]:
    headers = bearer(await login(server, account))
    async with server.stream("GET", "/api/v1/events", headers=headers) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-store"
        received = messages(response)
        assert await anext(received) == ("ready", {})
        yield received


async def subscribers(redis: Redis, account: Account) -> int:
    channel = key("events", account.user.family_id)
    return dict(await redis.pubsub_numsub(channel))[channel]


async def eventually(check) -> None:
    async with asyncio.timeout(5):
        while not await check():  # noqa: ASYNC110 (Redis and the pool have no signal)
            await asyncio.sleep(0.02)


async def test_stream_delivers_only_what_the_member_may_see(
    server: AsyncClient, db: AsyncSession, redis: Redis, make_user: MakeUser
) -> None:
    owner = await make_user(Role.ADULT)
    child = await make_user(Role.CHILD, family=owner.user.family_id)
    stranger = await make_user(Role.ADMIN)

    async with stream(server, child) as received:
        emit(db, ctx(stranger))
        emit(db, ctx(owner), audience=[owner.user.id])
        emit(db, ctx(owner), permission="finances.read")
        mine = emit(db, ctx(owner), payload={"secret": "no"})
        await events.commit_and_publish(db, redis)

        async with asyncio.timeout(5):
            name, data = await anext(received)

    assert name == "change"
    assert data.pop("id")
    assert data == {
        "type": "shopping_item.checked",
        "resource_type": "shopping_lists",
        "resource_id": str(mine),
    }


async def test_leaving_frees_the_subscription(
    server: AsyncClient, redis: Redis, make_user: MakeUser
) -> None:
    account = await make_user()
    async with stream(server, account):
        assert await subscribers(redis, account) == 1

    async def gone() -> bool:
        return await subscribers(redis, account) == 0

    await eventually(gone)
    pool = get_pubsub_redis().connection_pool
    assert not pool._in_use_connections


async def test_open_streams_hold_no_database_connection(
    server: AsyncClient, make_user: MakeUser
) -> None:
    account = await make_user()
    async with stream(server, account), stream(server, account):

        async def all_returned() -> bool:
            return engine.pool.checkedout() == 0

        await eventually(all_returned)


async def test_stream_ends_when_redis_drops_the_connection(
    server: AsyncClient, redis: Redis, make_user: MakeUser
) -> None:
    account = await make_user()
    async with stream(server, account) as received:
        channel = key("events", account.user.family_id)
        ours = [c for c in get_pubsub_redis().connection_pool._in_use_connections]
        assert len(ours) == 1
        ours[0]._writer.close()
        with pytest.raises(StopAsyncIteration):
            async with asyncio.timeout(5):
                await anext(received)
    assert dict(await redis.pubsub_numsub(channel))[channel] == 0


async def test_stream_ends_after_its_maximum_age(
    server: AsyncClient, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events, "STREAM_MAX_SECONDS", 0.3)
    monkeypatch.setattr(events, "HEARTBEAT_SECONDS", 0.05)
    async with stream(server, await make_user()) as received:
        with pytest.raises(StopAsyncIteration):
            async with asyncio.timeout(5):
                await anext(received)


async def test_stream_needs_a_session(client: AsyncClient) -> None:
    response = await client.get("/api/v1/events")
    assert response.status_code == 401
    assert response.json()["code"] == "INVALID_TOKEN"


async def test_stream_is_503_when_redis_accepts_but_never_answers(
    client: AsyncClient, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def silent(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await asyncio.sleep(30)
        finally:
            writer.close()

    headers = bearer(await login(client, await make_user()))
    frozen = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = frozen.sockets[0].getsockname()[1]
    hung = Redis(host="127.0.0.1", port=port, socket_timeout=None)
    monkeypatch.setattr(events, "get_pubsub_redis", lambda: hung)
    monkeypatch.setattr(events, "SUBSCRIBE_TIMEOUT_SECONDS", 0.2)
    try:
        async with asyncio.timeout(5):
            response = await client.get("/api/v1/events", headers=headers)
    finally:
        frozen.close()
        frozen.close_clients()

    assert response.status_code == 503


async def test_streams_per_member_are_limited(
    server: AsyncClient, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events, "MAX_STREAMS_PER_USER", 1)
    account = await make_user()
    headers = bearer(await login(server, account))
    async with stream(server, account):
        refused = await server.get("/api/v1/events", headers=headers)
        assert refused.status_code == 429
        assert refused.headers["retry-after"] == "60"

    async def slot_is_free() -> bool:
        return account.user.id not in events._open_streams

    await eventually(slot_is_free)
    async with stream(server, account):
        pass


async def test_stream_is_503_without_redis(
    client: AsyncClient, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = bearer(await login(client, await make_user()))
    down = Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2)
    monkeypatch.setattr(events, "get_pubsub_redis", lambda: down)

    response = await client.get("/api/v1/events", headers=headers)

    assert response.status_code == 503
    assert response.json()["code"] == "SERVICE_UNAVAILABLE"
