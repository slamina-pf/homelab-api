"""Security log: what gets recorded, and who can read it (GET /audit-events)."""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.modules.audit import service as audit_service
from homelab_api.modules.audit.models import AuditEvent
from homelab_api.modules.users import service as users_service
from homelab_api.modules.users.models import Role
from tests.conftest import Account, MakeUser, bearer, login

EVENTS = "/api/v1/audit-events"
SESSIONS = "/api/v1/sessions"


async def _events(client: AsyncClient, admin: Account, **params: object) -> list[dict]:
    token = await login(client, admin)
    response = await client.get(EVENTS, params=params, headers=bearer(token))
    assert response.status_code == 200, response.text
    # Leave out the admin's own sign-in that this helper just made.
    return [
        e
        for e in response.json()["items"]
        if not (e["type"] == "LOGIN_SUCCEEDED" and e["subject_user_id"] == str(admin.user.id))
    ]


def _types(events: list[dict]) -> list[str]:
    return [e["type"] for e in events]


async def test_sign_in_and_sign_out_are_recorded_newest_first(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id)
    token = await login(client, kid, headers={"User-Agent": "KidPhone/1.0"})
    await client.delete(f"{SESSIONS}/current", headers=bearer(token))

    events = await _events(client, admin, subject_user_id=str(kid.user.id))

    assert _types(events) == ["SIGNED_OUT", "LOGIN_SUCCEEDED"]
    signed_in = events[1]
    assert signed_in["actor_id"] == str(kid.user.id)
    assert signed_in["ip"] == "127.0.0.1"
    assert signed_in["user_agent"] == "KidPhone/1.0"
    assert signed_in["details"] == {"session_id": token["session_id"]}


async def test_failed_sign_ins_are_recorded_with_a_reason(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id)
    gone = await make_user(Role.CHILD, family=admin.user.family_id, is_active=False)

    await client.post(SESSIONS, json={"username": kid.username, "password": "wrong password"})
    await client.post(SESSIONS, json={"username": gone.username, "password": gone.password})
    await client.post(SESSIONS, json={"username": "nobody-here", "password": "whatever1"})

    events = await _events(client, admin, type="LOGIN_FAILED")

    by_subject = {e["subject_user_id"]: e for e in events}
    assert set(by_subject) == {str(kid.user.id), str(gone.user.id)}
    assert by_subject[str(kid.user.id)]["details"] == {"reason": "WRONG_PASSWORD"}
    assert by_subject[str(gone.user.id)]["details"] == {"reason": "DEACTIVATED"}
    assert all(e["actor_id"] is None for e in events)


async def test_rate_limited_sign_in_is_recorded_once_per_window(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id)
    body = {"username": kid.username, "password": "wrong password"}
    for _ in range(5):
        await client.post(SESSIONS, json=body)
    for _ in range(3):
        assert (await client.post(SESSIONS, json=body)).status_code == 429

    events = await _events(client, admin, type="LOGIN_RATE_LIMITED")

    assert len(events) == 1
    assert events[0]["subject_user_id"] == str(kid.user.id)


async def test_password_change_member_creation_and_revocation_are_recorded(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin = await make_user(Role.ADMIN)
    admin_token = await login(client, admin)
    created = await client.post(
        "/api/v1/users",
        json={
            "username": "audit-kid",
            "display_name": "Kid",
            "password": "first password",
            "role": "CHILD",
        },
        headers=bearer(admin_token),
    )
    assert created.status_code == 201
    kid_id = created.json()["id"]

    first = (
        await client.post(SESSIONS, json={"username": "audit-kid", "password": "first password"})
    ).json()
    second = (
        await client.post(SESSIONS, json={"username": "audit-kid", "password": "first password"})
    ).json()
    assert (
        await client.delete(f"{SESSIONS}/{first['session_id']}", headers=bearer(second))
    ).status_code == 204
    assert (
        await client.post(
            "/api/v1/users/me:change-password",
            json={"current_password": "first password", "new_password": "second password"},
            headers=bearer(second),
        )
    ).status_code == 204

    events = await _events(client, admin, subject_user_id=kid_id)

    assert _types(events) == [
        "PASSWORD_CHANGED",
        "SESSION_REVOKED",
        "LOGIN_SUCCEEDED",
        "LOGIN_SUCCEEDED",
        "MEMBER_CREATED",
    ]
    assert events[1]["details"] == {"session_id": first["session_id"]}
    member_created = events[-1]
    assert member_created["actor_id"] == str(admin.user.id)
    assert member_created["details"] == {"role": "CHILD", "via": "api"}


async def test_revoking_an_unknown_session_records_nothing(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id)
    token = await login(client, kid)
    missing = "0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f"
    assert (await client.delete(f"{SESSIONS}/{missing}", headers=bearer(token))).status_code == 404

    assert "SESSION_REVOKED" not in _types(await _events(client, admin))


async def test_cli_password_reset_is_recorded_without_an_actor(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, redis
) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id)

    await users_service.set_password(db, redis, username=kid.username, password="from the cli")

    events = await _events(client, admin, type="PASSWORD_RESET")
    assert len(events) == 1
    assert events[0]["actor_id"] is None
    assert events[0]["subject_user_id"] == str(kid.user.id)
    assert events[0]["details"] == {"via": "cli"}


async def test_events_page_newest_first(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id)
    for _ in range(3):
        await login(client, kid)
    token = await login(client, admin)

    first = await client.get(
        EVENTS, params={"limit": 2, "subject_user_id": str(kid.user.id)}, headers=bearer(token)
    )
    assert first.status_code == 200
    cursor = first.json()["next_cursor"]
    assert cursor
    second = await client.get(
        EVENTS,
        params={"limit": 2, "subject_user_id": str(kid.user.id), "cursor": cursor},
        headers=bearer(token),
    )

    ids = [e["id"] for e in first.json()["items"] + second.json()["items"]]
    assert len(ids) == 3
    assert ids == sorted(ids, reverse=True)
    assert second.json()["next_cursor"] is None


async def test_other_familys_events_are_invisible(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)
    stranger = await make_user(Role.ADULT)
    await login(client, stranger)

    events = await _events(client, admin)
    assert all(e["subject_user_id"] != str(stranger.user.id) for e in events)
    filtered = await _events(client, admin, subject_user_id=str(stranger.user.id))
    assert filtered == []


async def test_only_admins_read_the_log(client: AsyncClient, make_user: MakeUser) -> None:
    for role in (Role.ADULT, Role.CHILD, Role.GUEST):
        account = await make_user(role)
        response = await client.get(EVENTS, headers=bearer(await login(client, account)))
        assert response.status_code == 403
        assert response.json()["code"] == "FORBIDDEN"


async def test_log_needs_auth(client: AsyncClient) -> None:
    assert (await client.get(EVENTS)).status_code == 401


async def test_log_validation_errors(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)
    token = await login(client, admin)

    response = await client.get(
        EVENTS, params={"type": "NOT_A_TYPE", "subject_user_id": "x"}, headers=bearer(token)
    )
    assert response.status_code == 422
    fields = {e["field"] for e in response.json()["errors"]}
    assert fields == {"query.type", "query.subject_user_id"}

    bad_cursor = await client.get(EVENTS, params={"cursor": "!!"}, headers=bearer(token))
    assert bad_cursor.status_code == 400


async def test_prune_deletes_only_old_events(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id)
    await login(client, kid)
    await login(client, kid)
    events = await _events(client, admin, subject_user_id=str(kid.user.id))
    old_id = events[-1]["id"]
    await db.execute(
        update(AuditEvent)
        .where(AuditEvent.id == old_id)
        .values(created_at=datetime.now(UTC) - timedelta(days=400))
    )
    await db.commit()

    assert await audit_service.prune(db, older_than_days=365) >= 1

    remaining = [e["id"] for e in await _events(client, admin, subject_user_id=str(kid.user.id))]
    assert old_id not in remaining
    assert events[0]["id"] in remaining
