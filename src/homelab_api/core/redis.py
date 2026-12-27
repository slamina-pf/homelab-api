"""Shared Redis client: session cache, rate limits and cross-pod coordination.

Redis holds no data that only lives there: Postgres is the source of truth, so
losing Redis costs speed and rate limiting, never sessions. Timeouts are short
(SEC-07) so a slow Redis can't stall requests; callers decide whether to fall back
(session lookups) or fail closed (login rate limiting).
"""

from functools import lru_cache

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from homelab_api.core.config import get_settings

__all__ = ["Redis", "RedisError", "get_pubsub_redis", "get_redis", "key", "ping"]


@lru_cache
def _client() -> Redis:
    return Redis.from_url(
        get_settings().redis_url,
        decode_responses=True,
        socket_timeout=1.0,
        socket_connect_timeout=1.0,
        health_check_interval=30,
    )


@lru_cache
def _pubsub_client() -> Redis:
    # Apart from the shared client: a subscription waits for messages far longer than
    # that client's 1 s timeout. No retries, because a silent reconnect would hide that
    # messages were missed.
    return Redis.from_url(
        get_settings().redis_url,
        decode_responses=True,
        socket_timeout=None,
        socket_connect_timeout=1.0,
        socket_keepalive=True,
        # One connection per open stream; the default of 100 is too few for a replica.
        max_connections=1000,
        retry=Retry(NoBackoff(), 0),
    )


def get_pubsub_redis() -> Redis:
    """Return the client for Pub/Sub subscriptions; use ``get_redis`` for the rest."""
    return _pubsub_client()


def get_redis() -> Redis:
    """FastAPI dependency returning the process-wide Redis client.

    The client holds a connection pool, so one instance is shared by all requests.

    Returns:
        The Redis client.
    """
    return _client()


def key(*parts: object) -> str:
    """Build a namespaced Redis key, e.g. ``key("session", h)`` → ``homelab:session:<h>``.

    Args:
        *parts: Key segments, joined with ``:``.

    Returns:
        The key with the configured prefix.
    """
    return get_settings().redis_key_prefix + ":".join(str(p) for p in parts)


async def ping(redis: Redis) -> bool:
    """Check that Redis answers.

    Args:
        redis: The Redis client.

    Returns:
        True if Redis replied to PING. Never raises.
    """
    try:
        return bool(await redis.ping())
    except (RedisError, OSError):
        return False


async def close() -> None:
    """Close the clients' connections (called on app shutdown)."""
    for client in (_client, _pubsub_client):
        if client.cache_info().currsize:
            await client().aclose()
            client.cache_clear()
