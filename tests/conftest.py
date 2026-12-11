"""Shared fixtures. Needs PostgreSQL and Redis: docker compose up -d db redis."""

import os
import uuid

# Must be set before the app reads its settings: every Redis key this run writes gets a
# unique prefix, so tests never touch real data and can clean up after themselves.
os.environ["REDIS_KEY_PREFIX"] = f"homelab-test-{uuid.uuid4().hex[:8]}:"

from collections.abc import AsyncIterator, Awaitable, Callable  # noqa: E402
from dataclasses import dataclass  # noqa: E402

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from redis.exceptions import ConnectionError as RedisConnectionError  # noqa: E402
from sqlalchemy import delete  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from homelab_api.core.config import get_settings  # noqa: E402
from homelab_api.core.db import SessionLocal  # noqa: E402
from homelab_api.core.redis import Redis, get_redis  # noqa: E402
from homelab_api.main import app  # noqa: E402
from homelab_api.modules.auth import security  # noqa: E402
from homelab_api.modules.users.models import Family, Role, User  # noqa: E402

PASSWORD = "correct horse battery"


def client_from(ip: str, asgi_app=app) -> AsyncClient:
    """An HTTP client whose requests come from ``ip`` (the TCP peer address)."""
    return AsyncClient(
        transport=ASGITransport(app=asgi_app, client=(ip, 50000)), base_url="http://test"
    )


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with client_from("127.0.0.1") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
async def db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


@pytest.fixture
def redis() -> Redis:
    return get_redis()


@pytest.fixture(autouse=True)
async def _clean_redis() -> AsyncIterator[None]:
    """Drop this run's Redis keys after every test (rate-limit counters, cache)."""
    yield
    r = get_redis()
    keys = [k async for k in r.scan_iter(match=get_settings().redis_key_prefix + "*")]
    if keys:
        await r.delete(*keys)


@dataclass
class Account:
    user: User
    password: str = PASSWORD

    @property
    def username(self) -> str:
        return self.user.username


MakeUser = Callable[..., Awaitable[Account]]


@pytest.fixture
async def make_user(db: AsyncSession) -> AsyncIterator[MakeUser]:
    """Create users; each call without ``family`` makes a new family. Cleaned up after."""
    families: list[uuid.UUID] = []
    password_hash = await security.hash_password(PASSWORD)

    async def _make(
        role: Role = Role.ADULT, *, family: uuid.UUID | None = None, is_active: bool = True
    ) -> Account:
        if family is None:
            fam = Family(name="Test family")
            db.add(fam)
            await db.flush()
            family = fam.id
            families.append(family)
        user = User(
            family_id=family,
            username=f"t-{uuid.uuid4().hex[:12]}",
            display_name="Test user",
            password_hash=password_hash,
            role=role,
            is_active=is_active,
        )
        db.add(user)
        await db.commit()
        return Account(user)

    yield _make
    if families:
        await db.execute(delete(Family).where(Family.id.in_(families)))
        await db.commit()


async def login(client: AsyncClient, account: Account, headers: dict | None = None) -> dict:
    response = await client.post(
        "/api/v1/sessions",
        json={"username": account.username, "password": account.password},
        headers=headers or {},
    )
    assert response.status_code == 201, response.text
    return response.json()


def bearer(token: dict | str) -> dict[str, str]:
    value = token["access_token"] if isinstance(token, dict) else token
    return {"Authorization": f"Bearer {value}"}


class BrokenRedis:
    """Stands in for a Redis server that is down: every call fails to connect."""

    def _fail(self, *_args, **_kwargs):
        raise RedisConnectionError("redis is down")

    async def _afail(self, *_args, **_kwargs):
        raise RedisConnectionError("redis is down")

    get = set = delete = ping = eval = _afail
    pipeline = _fail


@pytest.fixture
def redis_down() -> None:
    app.dependency_overrides[get_redis] = BrokenRedis
