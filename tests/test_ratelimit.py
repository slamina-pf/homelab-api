import asyncio

import pytest

from homelab_api.core.errors import ServiceUnavailableError, TooManyRequestsError
from homelab_api.core.ratelimit import FailureLimit
from homelab_api.core.redis import Redis
from tests.conftest import BrokenRedis

LIMIT = FailureLimit("test", limit=3, window_seconds=60)


async def test_allows_until_limit_then_refuses(redis: Redis) -> None:
    for _ in range(3):
        await LIMIT.acquire(redis, "alice")

    with pytest.raises(TooManyRequestsError) as exc:
        await LIMIT.acquire(redis, "alice")
    assert 0 < int(exc.value.headers["Retry-After"]) <= 60


async def test_parallel_burst_gets_exactly_the_limit(redis: Redis) -> None:
    """Regression: check-then-count let a parallel burst through unlimited."""
    results = await asyncio.gather(
        *(LIMIT.acquire(redis, "burst") for _ in range(20)), return_exceptions=True
    )
    allowed = [r for r in results if r is None]
    refused = [r for r in results if isinstance(r, TooManyRequestsError)]
    assert len(allowed) == 3
    assert len(refused) == 17


async def test_release_gives_an_attempt_back(redis: Redis) -> None:
    for _ in range(3):
        await LIMIT.acquire(redis, "erin")
    await LIMIT.release(redis, "erin")
    await LIMIT.acquire(redis, "erin")
    with pytest.raises(TooManyRequestsError):
        await LIMIT.acquire(redis, "erin")


async def test_release_never_goes_below_zero(redis: Redis) -> None:
    await LIMIT.release(redis, "frank")  # nothing to give back
    assert await redis.get(LIMIT.key("frank")) is None
    await LIMIT.acquire(redis, "frank")
    await LIMIT.release(redis, "frank")
    await LIMIT.release(redis, "frank")
    assert int(await redis.get(LIMIT.key("frank"))) == 0


async def test_subjects_are_independent_and_reset_clears(redis: Redis) -> None:
    for _ in range(3):
        await LIMIT.acquire(redis, "alice")
    await LIMIT.acquire(redis, "bob")

    await LIMIT.reset(redis, "alice")
    await LIMIT.acquire(redis, "alice")


async def test_window_is_fixed_from_first_attempt(redis: Redis) -> None:
    await LIMIT.acquire(redis, "carol")
    k = LIMIT.key("carol")
    await redis.expire(k, 10)
    await LIMIT.acquire(redis, "carol")
    assert await redis.ttl(k) <= 10


async def test_fails_closed_when_redis_is_down() -> None:
    broken = BrokenRedis()
    for call in (LIMIT.acquire, LIMIT.release, LIMIT.reset):
        with pytest.raises(ServiceUnavailableError):
            await call(broken, "dave")  # type: ignore[arg-type]
