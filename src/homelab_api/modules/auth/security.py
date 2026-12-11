"""Password hashing and session token generation.

Passwords use Argon2id (OWASP's first choice for password storage). Hashing is
deliberately slow and CPU-bound, so the async helpers run it in a worker thread
instead of blocking the event loop (CODE-05).

Session tokens are 256 random bits. Because they are random rather than chosen by a
person, a plain SHA-256 is enough to store them safely; no slow hash or pepper needed.
"""

import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from starlette.concurrency import run_in_threadpool

_hasher = PasswordHasher()
# Verified when the username doesn't exist, so a missing user takes as long as a wrong
# password and response timing doesn't reveal which usernames exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


async def hash_password(password: str) -> str:
    """Hash a password with Argon2id.

    Args:
        password: The plain-text password.

    Returns:
        The encoded hash, including its salt and parameters.
    """
    return await run_in_threadpool(_hasher.hash, password)


async def verify_password(password_hash: str | None, password: str) -> bool:
    """Check a password against its hash, in constant time.

    Args:
        password_hash: The stored hash, or None if the user doesn't exist (a dummy hash
            is verified instead, so timing is the same either way).
        password: The plain-text password to check.

    Returns:
        True only if ``password_hash`` is given and matches.
    """

    def _verify() -> bool:
        try:
            return _hasher.verify(password_hash or _DUMMY_HASH, password)
        except (VerificationError, InvalidHashError):
            return False

    matches = await run_in_threadpool(_verify)
    return matches and password_hash is not None


def new_token() -> str:
    """Generate a session token to hand to the client.

    Returns:
        A URL-safe string with 256 bits of randomness.
    """
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Hash a session token for storage and lookup.

    Args:
        token: The token the client sent.

    Returns:
        Hex SHA-256 of the token (64 characters).
    """
    return hashlib.sha256(token.encode()).hexdigest()
