"""ADMINs managing members: edit, deactivate, reset password, sign out their devices."""

import asyncio
import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.modules.audit.models import AuditEvent
from homelab_api.modules.users.models import Role, User
from tests.conftest import Account, MakeUser, bearer, login

USERS = "/api/v1/users"
SESSIONS = "/api/v1/sessions"
MISSING = "0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f"


async def _admin_and(make_user: MakeUser, role: Role = Role.CHILD) -> tuple[Account, Account]:
    admin = await make_user(Role.ADMIN)
    return admin, await make_user(role, family=admin.user.family_id)


async def _events(db: AsyncSession, subject: Account, type: str | None = None) -> list[AuditEvent]:
    stmt = select(AuditEvent).where(AuditEvent.subject_user_id == subject.user.id)
    if type:
        stmt = stmt.where(AuditEvent.type == type)
    return list((await db.scalars(stmt.order_by(AuditEvent.id))).all())


async def _works(client: AsyncClient, token: dict) -> int:
    return (await client.get(USERS, headers=bearer(token))).status_code


# --- PATCH /users/{user_id} -------------------------------------------------------------


async def test_admin_renames_member_without_signing_them_out(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin, kid = await _admin_and(make_user)
    kid_token = await login(client, kid)

    response = await client.patch(
        f"{USERS}/{kid.user.id}",
        json={"display_name": "Sofía P."},
        headers=bearer(await login(client, admin)),
    )

    assert response.status_code == 200
    assert response.json()["display_name"] == "Sofía P."
    assert response.json()["role"] == "CHILD"
    assert await _works(client, kid_token) == 200
    [event] = await _events(db, kid, "MEMBER_UPDATED")
    assert event.actor_id == admin.user.id
    assert event.details == {"display_name": {"from": "Test user", "to": "Sofía P."}}


async def test_role_change_signs_member_out_and_applies_at_next_sign_in(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin, kid = await _admin_and(make_user)
    kid_token = await login(client, kid)

    response = await client.patch(
        f"{USERS}/{kid.user.id}", json={"role": "ADULT"}, headers=bearer(await login(client, admin))
    )

    assert response.status_code == 200
    assert response.json()["role"] == "ADULT"
    old = await client.get(USERS, headers=bearer(kid_token))
    assert old.status_code == 401
    me = await client.get(f"{USERS}/me", headers=bearer(await login(client, kid)))
    assert "finances.read" in me.json()["permissions"]
    [event] = await _events(db, kid, "MEMBER_UPDATED")
    assert event.details == {"role": {"from": "CHILD", "to": "ADULT"}}


async def test_patch_without_changes_records_nothing(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin, kid = await _admin_and(make_user)
    token = await login(client, admin)
    for body in ({}, {"role": "CHILD", "display_name": "Test user"}):
        response = await client.patch(f"{USERS}/{kid.user.id}", json=body, headers=bearer(token))
        assert response.status_code == 200
    assert await _events(db, kid, "MEMBER_UPDATED") == []


async def test_admin_cannot_change_own_role_but_can_rename_self(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin, _ = await _admin_and(make_user, Role.ADMIN)
    token = await login(client, admin)

    demote = await client.patch(
        f"{USERS}/{admin.user.id}", json={"role": "ADULT"}, headers=bearer(token)
    )
    assert demote.status_code == 409
    assert demote.json()["code"] == "CANNOT_CHANGE_SELF"

    rename = await client.patch(
        f"{USERS}/{admin.user.id}", json={"display_name": "Mamá"}, headers=bearer(token)
    )
    assert rename.status_code == 200


async def test_admin_demotes_another_admin(client: AsyncClient, make_user: MakeUser) -> None:
    admin, other = await _admin_and(make_user, Role.ADMIN)
    response = await client.patch(
        f"{USERS}/{other.user.id}",
        json={"role": "ADULT"},
        headers=bearer(await login(client, admin)),
    )
    assert response.status_code == 200


async def test_two_admins_demoting_each_other_leave_one_admin(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    a, b = await _admin_and(make_user, Role.ADMIN)
    token_a, token_b = await login(client, a), await login(client, b)

    results = await asyncio.gather(
        client.patch(f"{USERS}/{b.user.id}", json={"role": "ADULT"}, headers=bearer(token_a)),
        client.patch(f"{USERS}/{a.user.id}", json={"role": "ADULT"}, headers=bearer(token_b)),
    )

    statuses = sorted(r.status_code for r in results)
    assert statuses[0] == 200
    assert statuses[1] != 200
    loser = next(r for r in results if r.status_code != 200)
    assert (loser.status_code, loser.json()["code"]) in {
        (409, "LAST_ADMIN"),
        (401, "INVALID_TOKEN"),
    }
    # Columns, not entities: the session's identity map still holds the old roles.
    admins = await db.scalars(
        select(User.id).where(User.family_id == a.user.family_id, User.role == Role.ADMIN)
    )
    assert len(admins.all()) == 1


async def test_patch_validation(client: AsyncClient, make_user: MakeUser) -> None:
    admin, kid = await _admin_and(make_user)
    token = await login(client, admin)
    for body in ({"display_name": None}, {"role": "KING"}, {"display_name": ""}, {"x": 1}):
        response = await client.patch(f"{USERS}/{kid.user.id}", json=body, headers=bearer(token))
        assert response.status_code == 422, body
    bad_id = await client.patch(f"{USERS}/nope", json={}, headers=bearer(token))
    assert bad_id.status_code == 422


async def test_patch_other_family_is_404(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)
    stranger = await make_user(Role.CHILD)
    token = await login(client, admin)
    for target in (stranger.user.id, MISSING):
        response = await client.patch(
            f"{USERS}/{target}", json={"role": "ADULT"}, headers=bearer(token)
        )
        assert response.status_code == 404


async def test_only_admins_manage_members(client: AsyncClient, make_user: MakeUser) -> None:
    adult, kid = await _admin_and(make_user)
    adult = await make_user(Role.ADULT, family=kid.user.family_id)
    token = await login(client, adult)
    calls = [
        client.patch(f"{USERS}/{kid.user.id}", json={"role": "ADULT"}, headers=bearer(token)),
        client.post(f"{USERS}/{kid.user.id}:deactivate", headers=bearer(token)),
        client.post(f"{USERS}/{kid.user.id}:reactivate", headers=bearer(token)),
        client.post(
            f"{USERS}/{kid.user.id}:reset-password",
            json={"new_password": "temporary password"},
            headers=bearer(token),
        ),
        client.get(f"{USERS}/{kid.user.id}/sessions", headers=bearer(token)),
        client.delete(f"{USERS}/{kid.user.id}/sessions", headers=bearer(token)),
        client.delete(f"{USERS}/{kid.user.id}/sessions/{MISSING}", headers=bearer(token)),
    ]
    for response in await asyncio.gather(*calls):
        assert response.status_code == 403, response.request.url
        assert response.json()["code"] == "FORBIDDEN"


async def test_member_management_needs_auth(client: AsyncClient) -> None:
    assert (await client.patch(f"{USERS}/{MISSING}", json={})).status_code == 401
    assert (await client.post(f"{USERS}/{MISSING}:deactivate")).status_code == 401
    assert (await client.get(f"{USERS}/{MISSING}/sessions")).status_code == 401


# --- :deactivate / :reactivate -----------------------------------------------------------


async def test_deactivate_signs_member_out_and_blocks_sign_in(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin, kid = await _admin_and(make_user)
    kid_token = await login(client, kid)
    token = await login(client, admin)

    response = await client.post(f"{USERS}/{kid.user.id}:deactivate", headers=bearer(token))

    assert response.status_code == 200
    assert response.json()["is_active"] is False
    assert await _works(client, kid_token) == 401
    sign_in = await client.post(SESSIONS, json={"username": kid.username, "password": kid.password})
    assert sign_in.status_code == 401
    again = await client.post(f"{USERS}/{kid.user.id}:deactivate", headers=bearer(token))
    assert again.status_code == 200
    assert len(await _events(db, kid, "MEMBER_DEACTIVATED")) == 1


async def test_reactivate_lets_member_sign_in_again(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id, is_active=False)
    token = await login(client, admin)

    for _ in range(2):
        response = await client.post(f"{USERS}/{kid.user.id}:reactivate", headers=bearer(token))
        assert response.status_code == 200
        assert response.json()["is_active"] is True
    await login(client, kid)
    assert len(await _events(db, kid, "MEMBER_REACTIVATED")) == 1


async def test_admin_cannot_deactivate_self(client: AsyncClient, make_user: MakeUser) -> None:
    admin, _ = await _admin_and(make_user, Role.ADMIN)
    response = await client.post(
        f"{USERS}/{admin.user.id}:deactivate", headers=bearer(await login(client, admin))
    )
    assert response.status_code == 409
    assert response.json()["code"] == "CANNOT_CHANGE_SELF"


async def test_two_admins_deactivating_each_other_leave_one_admin(
    client: AsyncClient, make_user: MakeUser
) -> None:
    a, b = await _admin_and(make_user, Role.ADMIN)
    token_a, token_b = await login(client, a), await login(client, b)

    results = await asyncio.gather(
        client.post(f"{USERS}/{b.user.id}:deactivate", headers=bearer(token_a)),
        client.post(f"{USERS}/{a.user.id}:deactivate", headers=bearer(token_b)),
    )

    assert sorted(r.status_code for r in results)[0] == 200
    assert [r.status_code for r in results].count(200) == 1


async def test_deactivate_other_family_is_404(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)
    stranger = await make_user(Role.CHILD)
    token = await login(client, admin)
    for action in ("deactivate", "reactivate"):
        response = await client.post(f"{USERS}/{stranger.user.id}:{action}", headers=bearer(token))
        assert response.status_code == 404
    assert (await client.post(f"{USERS}/nope:deactivate", headers=bearer(token))).status_code == 422


# --- :reset-password and the forced password change --------------------------------------


async def test_reset_forces_a_new_password_before_anything_else(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin, kid = await _admin_and(make_user)
    old_token = await login(client, kid)

    reset = await client.post(
        f"{USERS}/{kid.user.id}:reset-password",
        json={"new_password": "temporary password"},
        headers=bearer(await login(client, admin)),
    )
    assert reset.status_code == 204
    assert await _works(client, old_token) == 401

    signed_in = await client.post(
        SESSIONS, json={"username": kid.username, "password": "temporary password"}
    )
    assert signed_in.status_code == 201
    token = signed_in.json()
    assert token["must_change_password"] is True

    blocked = await client.get(USERS, headers=bearer(token))
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "PASSWORD_CHANGE_REQUIRED"
    me = await client.get(f"{USERS}/me", headers=bearer(token))
    assert me.status_code == 200
    assert me.json()["must_change_password"] is True

    changed = await client.post(
        f"{USERS}/me:change-password",
        json={"current_password": "temporary password", "new_password": "my own password"},
        headers=bearer(token),
    )
    assert changed.status_code == 204
    assert await _works(client, token) == 200
    me = await client.get(f"{USERS}/me", headers=bearer(token))
    assert me.json()["must_change_password"] is False

    [reset_event] = await _events(db, kid, "PASSWORD_RESET")
    assert reset_event.actor_id == admin.user.id
    assert reset_event.details == {"via": "api"}
    [changed_event] = await _events(db, kid, "PASSWORD_CHANGED")
    assert changed_event.details == {"was_required": True}


async def test_pending_password_change_can_still_sign_out(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin, kid = await _admin_and(make_user)
    await client.post(
        f"{USERS}/{kid.user.id}:reset-password",
        json={"new_password": "temporary password"},
        headers=bearer(await login(client, admin)),
    )
    token = (
        await client.post(
            SESSIONS, json={"username": kid.username, "password": "temporary password"}
        )
    ).json()

    assert (await client.delete(f"{SESSIONS}/current", headers=bearer(token))).status_code == 204


async def test_reset_lifts_sign_in_lockout(client: AsyncClient, make_user: MakeUser) -> None:
    admin, kid = await _admin_and(make_user)
    body = {"username": kid.username, "password": "wrong password"}
    for _ in range(5):
        await client.post(SESSIONS, json=body)
    assert (await client.post(SESSIONS, json=body)).status_code == 429

    await client.post(
        f"{USERS}/{kid.user.id}:reset-password",
        json={"new_password": "temporary password"},
        headers=bearer(await login(client, admin)),
    )

    response = await client.post(
        SESSIONS, json={"username": kid.username, "password": "temporary password"}
    )
    assert response.status_code == 201


async def test_admin_cannot_reset_own_password_here(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin = await make_user(Role.ADMIN)
    response = await client.post(
        f"{USERS}/{admin.user.id}:reset-password",
        json={"new_password": "temporary password"},
        headers=bearer(await login(client, admin)),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "CANNOT_CHANGE_SELF"


async def test_reset_validation_and_other_family(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)
    stranger = await make_user(Role.CHILD)
    token = await login(client, admin)

    short = await client.post(
        f"{USERS}/{stranger.user.id}:reset-password",
        json={"new_password": "short"},
        headers=bearer(token),
    )
    assert short.status_code == 422
    other = await client.post(
        f"{USERS}/{stranger.user.id}:reset-password",
        json={"new_password": "temporary password"},
        headers=bearer(token),
    )
    assert other.status_code == 404


async def test_new_member_can_be_made_to_change_password(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin = await make_user(Role.ADMIN)
    username = f"n-{uuid.uuid4().hex[:10]}"
    created = await client.post(
        USERS,
        json={
            "username": username,
            "display_name": "Nuevo",
            "password": "first password",
            "role": "CHILD",
            "must_change_password": True,
        },
        headers=bearer(await login(client, admin)),
    )
    assert created.status_code == 201
    assert created.json()["must_change_password"] is True

    token = await client.post(SESSIONS, json={"username": username, "password": "first password"})
    assert token.json()["must_change_password"] is True


# --- /users/{user_id}/sessions -----------------------------------------------------------


async def test_admin_lists_and_revokes_a_members_device(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin, kid = await _admin_and(make_user)
    phone, tablet = await login(client, kid), await login(client, kid)
    token = await login(client, admin)

    listed = await client.get(f"{USERS}/{kid.user.id}/sessions", headers=bearer(token))
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert [s["id"] for s in items] == [phone["session_id"], tablet["session_id"]]
    assert not any(s["current"] for s in items)

    revoked = await client.delete(
        f"{USERS}/{kid.user.id}/sessions/{phone['session_id']}", headers=bearer(token)
    )
    assert revoked.status_code == 204
    assert await _works(client, phone) == 401
    assert await _works(client, tablet) == 200
    [event] = await _events(db, kid, "SESSION_REVOKED")
    assert event.actor_id == admin.user.id
    assert event.details == {"session_id": phone["session_id"]}

    again = await client.delete(
        f"{USERS}/{kid.user.id}/sessions/{phone['session_id']}", headers=bearer(token)
    )
    assert again.status_code == 404
    assert again.json()["detail"] == "Session not found."


async def test_session_must_belong_to_the_member_in_the_path(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin, kid = await _admin_and(make_user)
    sibling = await make_user(Role.CHILD, family=admin.user.family_id)
    kid_token = await login(client, kid)

    response = await client.delete(
        f"{USERS}/{sibling.user.id}/sessions/{kid_token['session_id']}",
        headers=bearer(await login(client, admin)),
    )

    assert response.status_code == 404
    assert await _works(client, kid_token) == 200


async def test_admin_signs_member_out_everywhere(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin, kid = await _admin_and(make_user)
    tokens = [await login(client, kid), await login(client, kid)]
    token = await login(client, admin)

    for _ in range(2):
        response = await client.delete(f"{USERS}/{kid.user.id}/sessions", headers=bearer(token))
        assert response.status_code == 204
    for t in tokens:
        assert await _works(client, t) == 401
    [event] = await _events(db, kid, "ALL_SESSIONS_REVOKED")
    assert event.details == {"count": 2}


async def test_member_sessions_other_family_and_validation(
    client: AsyncClient, make_user: MakeUser
) -> None:
    admin = await make_user(Role.ADMIN)
    stranger = await make_user(Role.CHILD)
    stranger_token = await login(client, stranger)
    token = await login(client, admin)
    base = f"{USERS}/{stranger.user.id}/sessions"

    assert (await client.get(base, headers=bearer(token))).status_code == 404
    assert (await client.delete(base, headers=bearer(token))).status_code == 404
    response = await client.delete(f"{base}/{stranger_token['session_id']}", headers=bearer(token))
    assert response.status_code == 404
    assert response.json()["detail"] == "User not found."
    assert await _works(client, stranger_token) == 200

    own = f"{USERS}/{admin.user.id}/sessions"
    assert (
        await client.get(own, params={"cursor": "!!"}, headers=bearer(token))
    ).status_code == 400
    assert (await client.get(own, params={"limit": 0}, headers=bearer(token))).status_code == 422
    bad = await client.delete(f"{own}/nope", headers=bearer(token))
    assert bad.status_code == 422
