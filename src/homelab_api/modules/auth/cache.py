"""Session cache in Redis, shared by every API replica.

``session:<token hash>`` holds the ``AuthContext`` JSON, so most requests are
authorized without touching Postgres.

Revocation must win every race with a request that is caching the same session. A
request may read the session as active from Postgres just before it is revoked, and
write it to the cache just after. So revocation (after committing to Postgres) writes
a ``revoked:<token hash>`` marker and deletes the entry in one transaction, and
``put`` is an atomic check-and-set that refuses to cache a session with a marker. The
marker outlives any cache entry written before it, so no stale copy can come back.

The cache is an optimisation only: if Redis fails, reads return a miss and the caller
uses Postgres. If Redis is unreachable *during* a revocation, an entry cached before
the outage may stay usable for up to ``SESSION_CACHE_SECONDS``; this is logged.
"""

import logging
import uuid

from pydantic import ValidationError

from homelab_api.core.config import get_settings
from homelab_api.core.redis import Redis, RedisError, key
from homelab_api.modules.auth.schemas import AuthContext

logger = logging.getLogger(__name__)

# Sliding expiry is written to Postgres at most once per session per this many seconds.
TOUCH_INTERVAL_SECONDS = 60

# KEYS[1] = session entry, KEYS[2] = revoked marker; ARGV = value, TTL seconds.
_PUT_UNLESS_REVOKED = """
if redis.call('EXISTS', KEYS[2]) == 1 then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
return 1
"""


def _marker_ttl() -> int:
    # Longer than any entry written before the marker can live.
    return get_settings().session_cache_seconds + 60


async def get(redis: Redis, token_hash: str) -> AuthContext | None:
    """Read a cached session.

    Args:
        redis: The Redis client.
        token_hash: SHA-256 of the bearer token.

    Returns:
        The cached context, or None on a miss or if Redis is unreachable.
    """
    try:
        raw = await redis.get(key("session", token_hash))
    except (RedisError, OSError):
        logger.warning("Redis unreachable; reading session from Postgres")
        return None
    if raw is None:
        return None
    try:
        return AuthContext.model_validate_json(raw)
    except ValidationError:
        # Written by an older version with a different shape: treat as a miss.
        return None


async def put(redis: Redis, token_hash: str, ctx: AuthContext) -> bool:
    """Cache a session, unless it has been revoked meanwhile.

    Args:
        redis: The Redis client.
        token_hash: SHA-256 of the bearer token.
        ctx: What to cache.

    Returns:
        True if cached; False if the session is marked revoked or Redis is unreachable.
    """
    try:
        stored = await redis.eval(
            _PUT_UNLESS_REVOKED,
            2,
            key("session", token_hash),
            key("revoked", token_hash),
            ctx.model_dump_json(),
            get_settings().session_cache_seconds,
        )
    except (RedisError, OSError):
        logger.warning("Redis unreachable; session not cached")
        return False
    return bool(stored)


async def revoke(redis: Redis, token_hashes: list[str]) -> None:
    """Drop revoked sessions from the cache and stop them being cached again.

    Call after the revocation is committed to Postgres.

    Args:
        redis: The Redis client.
        token_hashes: SHA-256 hashes of the revoked tokens.
    """
    if not token_hashes:
        return
    ttl = _marker_ttl()
    try:
        async with redis.pipeline(transaction=True) as pipe:
            for h in token_hashes:
                pipe.set(key("revoked", h), "1", ex=ttl)
                pipe.delete(key("session", h))
            await pipe.execute()
    except (RedisError, OSError):
        logger.error(
            "Redis unreachable; %d revoked session(s) may stay cached for up to %ds",
            len(token_hashes),
            get_settings().session_cache_seconds,
        )


async def claim_touch(redis: Redis, session_id: uuid.UUID) -> bool:
    """Decide whether this request should write the session's sliding expiry.

    Only the first request per session per ``TOUCH_INTERVAL_SECONDS``, across all
    replicas, gets True, so busy sessions don't cause a database write per request.

    Args:
        redis: The Redis client.
        session_id: The session being used.

    Returns:
        True if this request should update ``last_used_at`` and ``expires_at``.
        False if another request already did recently, or Redis is unreachable (the
        Postgres fallback path decides on its own then).
    """
    try:
        return bool(
            await redis.set(key("touch", session_id), "1", nx=True, ex=TOUCH_INTERVAL_SECONDS)
        )
    except (RedisError, OSError):
        return False
