"""Attempt-counting rate limits stored in Redis, shared by every API replica (SEC-06).

Each attempt is *reserved* before the expensive or sensitive work runs: ``acquire``
increments the counter and refuses once it passes ``limit``, in one atomic Redis
transaction. Checking first and counting afterwards would let a burst of parallel
requests all pass the check before any of them is counted.

A window opens at the first attempt and lasts ``window_seconds`` (fixed window).
After the work, the caller decides what the attempt was worth:

- failure: do nothing; the reservation stays counted.
- success: ``release`` gives the reservation back, or ``reset`` forgets the subject.

Usage::

    limit = FailureLimit("login-user", limit=5, window_seconds=900)
    await limit.acquire(redis, username)     # may raise TooManyRequestsError
    if not password_ok:
        raise UnauthorizedError(...)         # counted as a failure
    await limit.reset(redis, username)

If Redis is unreachable every method raises ``ServiceUnavailableError``: without a
working limiter, passwords could be guessed without limit, so we fail closed.
"""

from dataclasses import dataclass

from homelab_api.core.errors import ApiError, ServiceUnavailableError, TooManyRequestsError
from homelab_api.core.redis import Redis, RedisError, key

TOO_MANY_DETAIL = "Too many failed attempts. Try again later."
UNAVAILABLE_DETAIL = "This action is temporarily unavailable. Try again shortly."

# Decrement only a live, positive counter, atomically. A plain DECR on a missing key
# would create one at -1 with no expiry, granting extra attempts forever.
_RELEASE_SCRIPT = """
local n = tonumber(redis.call('GET', KEYS[1]) or '0')
if n > 0 then return redis.call('DECR', KEYS[1]) end
return 0
"""


@dataclass(frozen=True)
class FailureLimit:
    """A named limit: at most ``limit`` counted attempts per subject in ``window_seconds``.

    Attributes:
        scope: Name used in the Redis key, e.g. ``login-user``.
        limit: Attempts allowed in one window.
        window_seconds: Window length, counted from the first attempt.
    """

    scope: str
    limit: int
    window_seconds: int

    def documented_errors(self) -> tuple[ApiError, ...]:
        """Return the errors this limit raises, for ``problem_responses`` (DOC-07).

        Returns:
            The 429 for a used-up limit and the 503 for an unreachable Redis.
        """
        return (
            TooManyRequestsError(self.window_seconds, detail=TOO_MANY_DETAIL),
            ServiceUnavailableError(UNAVAILABLE_DETAIL),
        )

    def key(self, subject: str) -> str:
        """Return the Redis key holding ``subject``'s counter.

        Args:
            subject: Who is limited.

        Returns:
            The namespaced key.
        """
        return key("rl", self.scope, subject)

    async def acquire(self, redis: Redis, subject: str) -> None:
        """Count one attempt, or refuse it if the subject has none left.

        Args:
            redis: The Redis client.
            subject: Who is limited, e.g. a username or client IP.

        Raises:
            TooManyRequestsError: The limit is reached; carries ``Retry-After``.
            ServiceUnavailableError: Redis is unreachable.
        """
        k = self.key(subject)
        try:
            async with redis.pipeline(transaction=True) as pipe:
                # NX: only the first attempt sets the expiry, so the window is fixed.
                count, _, ttl = (
                    await pipe.incr(k).expire(k, self.window_seconds, nx=True).ttl(k).execute()
                )
        except (RedisError, OSError) as exc:
            raise ServiceUnavailableError(UNAVAILABLE_DETAIL) from exc
        if count > self.limit:
            retry_after = ttl if ttl and ttl > 0 else self.window_seconds
            raise TooManyRequestsError(retry_after, detail=TOO_MANY_DETAIL)

    async def release(self, redis: Redis, subject: str) -> None:
        """Give back one reserved attempt (it succeeded, so it isn't a failure).

        Args:
            redis: The Redis client.
            subject: Whose attempt to give back.

        Raises:
            ServiceUnavailableError: Redis is unreachable.
        """
        try:
            await redis.eval(_RELEASE_SCRIPT, 1, self.key(subject))
        except (RedisError, OSError) as exc:
            raise ServiceUnavailableError(UNAVAILABLE_DETAIL) from exc

    async def reset(self, redis: Redis, subject: str) -> None:
        """Forget all of the subject's counted attempts.

        Args:
            redis: The Redis client.
            subject: Whose counter to clear.

        Raises:
            ServiceUnavailableError: Redis is unreachable.
        """
        try:
            await redis.delete(self.key(subject))
        except (RedisError, OSError) as exc:
            raise ServiceUnavailableError(UNAVAILABLE_DETAIL) from exc
