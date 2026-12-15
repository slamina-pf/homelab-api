"""Sessions: sign in, token checks, sliding expiry, cache, revocation, rate limits."""

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.redis import Redis, key
from homelab_api.main import app
from homelab_api.modules.auth import security
from homelab_api.modules.auth import service as auth_service
from homelab_api.modules.auth.models import UserSession
from homelab_api.modules.users.models import Role
from tests.conftest import BrokenRedis, MakeUser, bearer, documented_errors, login

SESSIONS = "/api/v1/sessions"
ME = "/api/v1/users/me"


async def _session_row(db: AsyncSession, session_id: str) -> UserSession:
    db.expire_all()
    row = await db.scalar(select(UserSession).where(UserSession.id == uuid.UUID(session_id)))
    assert row is not None
    return row


# --- sign in -------------------------------------------------------------------------


async def test_login_returns_token_and_location(client: AsyncClient, make_user: MakeUser) -> None:
    account = await make_user()
    response = await client.post(
        SESSIONS,
        json={"username": account.username.upper(), "password": account.password},
        headers={"User-Agent": "pytest-phone"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["token_type"] == "Bearer"
    assert len(body["access_token"]) >= 43
    assert response.headers["Location"] == f"{SESSIONS}/{body['session_id']}"
    me = await client.get(ME, headers=bearer(body))
    assert me.status_code == 200
    assert me.json()["username"] == account.username


async def test_login_stores_only_token_hash(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    token = await login(client, await make_user())
    row = await _session_row(db, token["session_id"])
    assert row.token_hash == security.hash_token(token["access_token"])
    assert token["access_token"] not in row.token_hash


async def test_login_validation_error(client: AsyncClient) -> None:
    response = await client.post(SESSIONS, json={"username": "x", "extra": 1})

    assert response.status_code == 422
    fields = {e["field"] for e in response.json()["errors"]}
    assert {"username", "password", "extra"} <= fields


async def test_login_wrong_password_unknown_user_and_inactive_look_the_same(
    client: AsyncClient, make_user: MakeUser
) -> None:
    active = await make_user()
    inactive = await make_user(is_active=False)
    attempts = [
        {"username": active.username, "password": "wrong password"},
        {"username": "nobody-here", "password": "whatever123"},
        {"username": inactive.username, "password": inactive.password},
    ]
    for body in attempts:
        response = await client.post(SESSIONS, json=body)
        assert response.status_code == 401
        assert response.json()["code"] == "INVALID_CREDENTIALS"
        assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_login_rate_limited_per_username(client: AsyncClient, make_user: MakeUser) -> None:
    account = await make_user()
    for _ in range(5):
        r = await client.post(
            SESSIONS, json={"username": account.username, "password": "nope-nope"}
        )
        assert r.status_code == 401

    # Even the right password is refused while the window is open.
    response = await client.post(
        SESSIONS, json={"username": account.username, "password": account.password}
    )
    assert response.status_code == 429
    assert response.json()["code"] == "TOO_MANY_REQUESTS"
    assert 0 < int(response.headers["Retry-After"]) <= 900


async def test_login_rate_limited_per_ip(client: AsyncClient) -> None:
    for i in range(20):
        r = await client.post(SESSIONS, json={"username": f"ghost-{i}", "password": "nope-nope"})
        assert r.status_code == 401
    response = await client.post(SESSIONS, json={"username": "ghost-x", "password": "nope-nope"})
    assert response.status_code == 429


async def test_successful_login_resets_username_failures(
    client: AsyncClient, make_user: MakeUser
) -> None:
    account = await make_user()
    for _ in range(4):
        await client.post(SESSIONS, json={"username": account.username, "password": "nope-nope"})
    await login(client, account)
    for _ in range(4):
        r = await client.post(
            SESSIONS, json={"username": account.username, "password": "nope-nope"}
        )
        assert r.status_code == 401


async def test_login_fails_closed_when_redis_is_down(
    client: AsyncClient, make_user: MakeUser, redis_down: None
) -> None:
    account = await make_user()
    response = await client.post(
        SESSIONS, json={"username": account.username, "password": account.password}
    )
    assert response.status_code == 503
    assert response.json()["code"] == "SERVICE_UNAVAILABLE"


async def test_login_errors_look_like_their_docs(client: AsyncClient, make_user: MakeUser) -> None:
    """DOC-07: each sign-in error is the one /docs shows, field for field.

    The test client already checks status, code and detail; this also compares
    ``type``, ``title`` and ``instance``.
    """

    def same(response: Response) -> bool:
        real = {k: v for k, v in response.json().items() if k not in ("request_id", "errors")}
        shown = documented_errors(app, "POST", SESSIONS, response.status_code)
        return any(
            real == {k: v for k, v in e.items() if k not in ("request_id", "errors")} for e in shown
        )

    account = await make_user()
    wrong = {"username": account.username, "password": "wrong password"}

    unauthorized = await client.post(SESSIONS, json=wrong)
    assert unauthorized.status_code == 401
    assert same(unauthorized)

    invalid = await client.post(SESSIONS, json={})
    assert invalid.status_code == 422
    assert same(invalid)
    [example] = documented_errors(app, "POST", SESSIONS, 422)
    assert invalid.json()["errors"] == example["errors"]

    for _ in range(5):
        await client.post(SESSIONS, json=wrong)
    limited = await client.post(SESSIONS, json=wrong)
    assert limited.status_code == 429
    assert same(limited)


# --- token checks --------------------------------------------------------------------


async def test_missing_or_unknown_token_is_401(client: AsyncClient) -> None:
    for headers in ({}, {"Authorization": "Bearer not-a-real-token"}, {"Authorization": "Basic x"}):
        response = await client.get(ME, headers=headers)
        assert response.status_code == 401
        assert response.json()["code"] == "INVALID_TOKEN"


async def test_expired_session_is_401_session_expired(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, redis: Redis
) -> None:
    token = await login(client, await make_user())
    await db.execute(
        update(UserSession)
        .where(UserSession.id == uuid.UUID(token["session_id"]))
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await db.commit()
    # Drop the cached copy so the request reads the session from Postgres.
    await redis.delete(key("session", security.hash_token(token["access_token"])))

    response = await client.get(ME, headers=bearer(token))
    assert response.status_code == 401
    assert response.json()["code"] == "SESSION_EXPIRED"


async def test_deactivated_user_is_rejected_after_cache_is_dropped(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, redis: Redis
) -> None:
    account = await make_user()
    token = await login(client, account)
    account.user.is_active = False
    await db.commit()
    await auth_service.revoke_all_for_user(db, redis, account.user.id)

    response = await client.get(ME, headers=bearer(token))
    assert response.status_code == 401


# --- cache and Redis outages ---------------------------------------------------------


class _NoDb:
    """A database session that fails on any use."""

    def __getattr__(self, name: str):
        raise AssertionError(f"Postgres was used ({name})")


async def test_cache_hit_skips_postgres(
    client: AsyncClient, make_user: MakeUser, redis: Redis
) -> None:
    token = await login(client, await make_user())
    # Pretend another request already wrote the sliding expiry this minute.
    await redis.set(key("touch", token["session_id"]), "1", ex=60)

    ctx = await auth_service.authenticate_token(_NoDb(), redis, token["access_token"])  # type: ignore[arg-type]
    assert str(ctx.session_id) == token["session_id"]


async def test_auth_falls_back_to_postgres_when_redis_is_down(
    client: AsyncClient, make_user: MakeUser
) -> None:
    from homelab_api.core.redis import get_redis

    token = await login(client, await make_user())
    app.dependency_overrides[get_redis] = BrokenRedis

    response = await client.get(ME, headers=bearer(token))
    assert response.status_code == 200


# --- sliding expiry ------------------------------------------------------------------


async def _age_session(
    db: AsyncSession, redis: Redis, token: dict, *, created_ago: timedelta, used_ago: timedelta
) -> None:
    now = datetime.now(UTC)
    await db.execute(
        update(UserSession)
        .where(UserSession.id == uuid.UUID(token["session_id"]))
        .values(created_at=now - created_ago, last_used_at=now - used_ago)
    )
    await db.commit()
    await redis.delete(
        key("session", security.hash_token(token["access_token"])),
        key("touch", token["session_id"]),
    )


async def test_use_extends_expiry(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, redis: Redis
) -> None:
    token = await login(client, await make_user())
    await _age_session(db, redis, token, created_ago=timedelta(days=10), used_ago=timedelta(days=2))

    await client.get(ME, headers=bearer(token))

    row = await _session_row(db, token["session_id"])
    assert row.expires_at > datetime.now(UTC) + timedelta(days=29)
    assert datetime.now(UTC) - row.last_used_at < timedelta(seconds=10)


async def test_expiry_never_passes_max_age(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, redis: Redis
) -> None:
    token = await login(client, await make_user())
    await _age_session(
        db, redis, token, created_ago=timedelta(days=89), used_ago=timedelta(hours=1)
    )

    await client.get(ME, headers=bearer(token))

    row = await _session_row(db, token["session_id"])
    assert row.expires_at == row.created_at + timedelta(days=90)


async def test_expiry_written_at_most_once_a_minute(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    token = await login(client, await make_user())
    await client.get(ME, headers=bearer(token))  # claims this minute's touch
    old = datetime.now(UTC) - timedelta(hours=1)
    await db.execute(
        update(UserSession)
        .where(UserSession.id == uuid.UUID(token["session_id"]))
        .values(last_used_at=old)
    )
    await db.commit()

    await client.get(ME, headers=bearer(token))

    row = await _session_row(db, token["session_id"])
    assert row.last_used_at == old


# --- list, get, revoke ---------------------------------------------------------------


async def test_list_sessions_shows_only_mine_with_current_flag(
    client: AsyncClient, make_user: MakeUser
) -> None:
    me = await make_user()
    sibling = await make_user(family=me.user.family_id)
    first = await login(client, me)
    second = await login(client, me)
    await login(client, sibling)

    response = await client.get(SESSIONS, headers=bearer(second))

    assert response.status_code == 200
    items = response.json()["items"]
    assert [i["id"] for i in items] == [first["session_id"], second["session_id"]]
    assert [i["current"] for i in items] == [False, True]
    assert response.json()["next_cursor"] is None


async def test_list_sessions_validation_error(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    response = await client.get(SESSIONS, params={"limit": 0}, headers=bearer(token))
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "query.limit"


async def test_get_session(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    response = await client.get(f"{SESSIONS}/{token['session_id']}", headers=bearer(token))
    assert response.status_code == 200
    assert response.json()["current"] is True


async def test_other_users_session_is_404(client: AsyncClient, make_user: MakeUser) -> None:
    me = await make_user()
    same_family = await make_user(Role.ADMIN, family=me.user.family_id)
    other_family = await make_user(Role.ADMIN)
    mine = await login(client, me)

    for intruder in (same_family, other_family):
        token = await login(client, intruder)
        url = f"{SESSIONS}/{mine['session_id']}"
        assert (await client.get(url, headers=bearer(token))).status_code == 404
        response = await client.delete(url, headers=bearer(token))
        assert response.status_code == 404
        assert response.json()["code"] == "NOT_FOUND"

    assert (await client.get(ME, headers=bearer(mine))).status_code == 200


async def test_unknown_session_is_404(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    response = await client.delete(f"{SESSIONS}/{uuid.uuid4()}", headers=bearer(token))
    assert response.status_code == 404


async def test_session_id_validation_error(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    response = await client.delete(f"{SESSIONS}/not-a-uuid", headers=bearer(token))
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "path.session_id"


async def test_logout_revokes_token_immediately_even_when_cached(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    token = await login(client, await make_user())
    assert (await client.get(ME, headers=bearer(token))).status_code == 200  # cached now

    response = await client.delete(f"{SESSIONS}/current", headers=bearer(token))

    assert response.status_code == 204
    assert (await client.get(ME, headers=bearer(token))).status_code == 401
    assert (await _session_row(db, token["session_id"])).revoked_at is not None


async def test_revoke_other_device(client: AsyncClient, make_user: MakeUser) -> None:
    account = await make_user()
    phone = await login(client, account)
    laptop = await login(client, account)

    response = await client.delete(f"{SESSIONS}/{phone['session_id']}", headers=bearer(laptop))

    assert response.status_code == 204
    assert (await client.get(ME, headers=bearer(phone))).status_code == 401
    assert (await client.get(ME, headers=bearer(laptop))).status_code == 200
    # Already revoked: it no longer exists for the caller.
    again = await client.delete(f"{SESSIONS}/{phone['session_id']}", headers=bearer(laptop))
    assert again.status_code == 404


# --- review fixes: one regression test (or more) per finding --------------------------


async def test_revoked_session_is_not_recached_by_a_racing_request(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, redis: Redis
) -> None:
    """Finding 1: a request that read the session just before logout must not cache it
    again just after."""
    token = await login(client, await make_user())
    token_hash = security.hash_token(token["access_token"])
    # The racing request: it has already loaded the (still active) session from Postgres…
    ctx = await auth_service.authenticate_token(db, redis, token["access_token"])

    # …then the logout commits and clears the cache…
    assert (await client.delete(f"{SESSIONS}/current", headers=bearer(token))).status_code == 204

    # …and only then does the racing request try to cache what it read.
    from homelab_api.modules.auth import cache

    assert await cache.put(redis, token_hash, ctx) is False
    assert await redis.get(key("session", token_hash)) is None
    assert (await client.get(ME, headers=bearer(token))).status_code == 401


async def test_stale_cache_entry_is_dropped_when_postgres_says_revoked(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, redis: Redis
) -> None:
    """Finding 1: a session revoked in Postgres but still cached (e.g. revoked while
    Redis was down) stops working on every request, not just the one that noticed."""
    token = await login(client, await make_user())
    await db.execute(
        update(UserSession)
        .where(UserSession.id == uuid.UUID(token["session_id"]))
        .values(revoked_at=datetime.now(UTC))
    )
    await db.commit()
    await redis.delete(key("touch", token["session_id"]))

    first = await client.get(ME, headers=bearer(token))  # claims the touch, sees revoked
    second = await client.get(ME, headers=bearer(token))  # plain cache hit before the fix

    assert first.status_code == 401
    assert second.status_code == 401


async def test_parallel_wrong_passwords_get_only_five_guesses(
    client: AsyncClient, make_user: MakeUser
) -> None:
    """Finding 2: a parallel burst must not slip past the limit."""
    import asyncio

    account = await make_user()
    body = {"username": account.username, "password": "nope-nope"}
    responses = await asyncio.gather(*(client.post(SESSIONS, json=body) for _ in range(15)))

    codes = sorted(r.status_code for r in responses)
    assert codes.count(401) == 5
    assert codes.count(429) == 10


async def test_forwarded_client_ip_is_used_only_from_trusted_proxies(
    make_user: MakeUser, redis: Redis, monkeypatch
) -> None:
    """Finding 3: behind a trusted proxy the limits key on the real client IP; anyone
    else can't pick their IP by sending X-Forwarded-For."""
    from homelab_api.core.config import get_settings
    from homelab_api.main import create_app
    from tests.conftest import client_from

    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "172.29.53.1")
    get_settings.cache_clear()
    try:
        proxied_app = create_app()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    account = await make_user()
    body = {"username": account.username, "password": "nope-nope"}
    spoof = {"X-Forwarded-For": "100.64.0.99"}
    async with client_from("172.29.53.1", proxied_app) as via_proxy:
        await via_proxy.post(SESSIONS, json=body, headers={"X-Forwarded-For": "100.64.0.7"})
    async with client_from("10.9.9.9", proxied_app) as direct:
        await direct.post(SESSIONS, json=body, headers=spoof)

    from homelab_api.modules.auth.service import LOGIN_IP_LIMIT

    assert await redis.get(LOGIN_IP_LIMIT.key("100.64.0.7")) == "1"
    assert await redis.get(LOGIN_IP_LIMIT.key("10.9.9.9")) == "1"
    assert await redis.get(LOGIN_IP_LIMIT.key("100.64.0.99")) is None
    assert await redis.get(LOGIN_IP_LIMIT.key("172.29.53.1")) is None


async def test_stranger_cannot_lock_owner_out_from_another_ip(make_user: MakeUser) -> None:
    """Finding 4: failures from one IP don't block the owner signing in elsewhere."""
    from tests.conftest import client_from

    account = await make_user()
    async with client_from("203.0.113.5") as attacker:
        for _ in range(5):
            r = await attacker.post(
                SESSIONS, json={"username": account.username, "password": "nope-nope"}
            )
            assert r.status_code == 401
        blocked = await attacker.post(
            SESSIONS, json={"username": account.username, "password": account.password}
        )
        assert blocked.status_code == 429

    async with client_from("192.168.1.20") as owner:
        response = await owner.post(
            SESSIONS, json={"username": account.username, "password": account.password}
        )
    assert response.status_code == 201


async def test_guesses_spread_over_many_ips_are_still_capped(
    make_user: MakeUser, monkeypatch
) -> None:
    """Finding 4: the looser per-username limit caps distributed guessing."""
    from homelab_api.core.ratelimit import FailureLimit
    from tests.conftest import client_from

    monkeypatch.setattr(
        auth_service, "LOGIN_USER_LIMIT", FailureLimit("login-user", limit=3, window_seconds=60)
    )
    account = await make_user()
    body = {"username": account.username, "password": "nope-nope"}
    codes = []
    for i in range(4):
        async with client_from(f"198.51.100.{i + 1}") as c:
            codes.append((await c.post(SESSIONS, json=body)).status_code)
    assert codes == [401, 401, 401, 429]


async def test_refused_attempt_does_not_use_up_the_ip_limit(
    client: AsyncClient, make_user: MakeUser, redis: Redis
) -> None:
    """A 429 for one locked user must not eat into the IP's budget for other users."""
    from homelab_api.modules.auth.service import LOGIN_IP_LIMIT

    account = await make_user()
    body = {"username": account.username, "password": "nope-nope"}
    for _ in range(5):
        await client.post(SESSIONS, json=body)
    for _ in range(5):
        assert (await client.post(SESSIONS, json=body)).status_code == 429

    assert await redis.get(LOGIN_IP_LIMIT.key("127.0.0.1")) == "5"
