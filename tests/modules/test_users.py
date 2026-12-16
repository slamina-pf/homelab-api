"""Users: profile, adding family members (ADMIN only), changing the password."""

import uuid

from httpx import AsyncClient

from homelab_api.modules.users.models import Role
from tests.conftest import PASSWORD, MakeUser, bearer, login

USERS = "/api/v1/users"
ME = "/api/v1/users/me"
CHANGE_PASSWORD = "/api/v1/users/me:change-password"


def _new_member(**overrides: object) -> dict:
    return {
        "username": f"n-{uuid.uuid4().hex[:10]}",
        "display_name": "Sofía",
        "password": "a brand new password",
        "role": "CHILD",
    } | overrides


# --- GET /users/me -------------------------------------------------------------------


async def test_get_me(client: AsyncClient, make_user: MakeUser) -> None:
    account = await make_user(Role.ADULT)
    response = await client.get(ME, headers=bearer(await login(client, account)))

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(account.user.id)
    assert body["role"] == "ADULT"
    assert body["family_id"] == str(account.user.family_id)
    assert "password_hash" not in body


async def test_get_me_needs_auth(client: AsyncClient) -> None:
    assert (await client.get(ME)).status_code == 401


# --- GET /users ----------------------------------------------------------------------


async def test_list_users_shows_only_my_family_oldest_first(
    client: AsyncClient, make_user: MakeUser
) -> None:
    me = await make_user(Role.CHILD)
    family = me.user.family_id
    adult = await make_user(Role.ADULT, family=family)
    gone = await make_user(Role.GUEST, family=family, is_active=False)
    stranger = await make_user(Role.ADMIN)

    response = await client.get(USERS, headers=bearer(await login(client, me)))

    assert response.status_code == 200
    body = response.json()
    ids = [u["id"] for u in body["items"]]
    assert ids == [str(me.user.id), str(adult.user.id), str(gone.user.id)]
    assert str(stranger.user.id) not in ids
    assert body["items"][2]["is_active"] is False
    assert all("password_hash" not in u for u in body["items"])
    assert body["next_cursor"] is None


async def test_list_users_pages_with_cursor(client: AsyncClient, make_user: MakeUser) -> None:
    me = await make_user(Role.ADULT)
    others = [await make_user(Role.CHILD, family=me.user.family_id) for _ in range(2)]
    token = await login(client, me)

    first = await client.get(USERS, params={"limit": 2}, headers=bearer(token))
    assert first.status_code == 200
    assert [u["id"] for u in first.json()["items"]] == [str(me.user.id), str(others[0].user.id)]
    cursor = first.json()["next_cursor"]
    assert cursor

    second = await client.get(USERS, params={"limit": 2, "cursor": cursor}, headers=bearer(token))
    assert second.status_code == 200
    assert [u["id"] for u in second.json()["items"]] == [str(others[1].user.id)]
    assert second.json()["next_cursor"] is None


async def test_list_users_invalid_cursor_is_400(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    response = await client.get(USERS, params={"cursor": "not-a-cursor"}, headers=bearer(token))

    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_CURSOR"


async def test_list_users_validation_error(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    response = await client.get(USERS, params={"limit": 0}, headers=bearer(token))

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "query.limit"


async def test_list_users_needs_auth(client: AsyncClient) -> None:
    assert (await client.get(USERS)).status_code == 401


# --- POST /users ---------------------------------------------------------------------


async def test_admin_creates_member_in_own_family(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)
    token = await login(client, admin)
    data = _new_member(username="Sofia-" + uuid.uuid4().hex[:6].upper())

    response = await client.post(USERS, json=data, headers=bearer(token))

    assert response.status_code == 201
    body = response.json()
    assert body["username"] == data["username"].lower()
    assert body["family_id"] == str(admin.user.family_id)
    assert body["role"] == "CHILD"
    assert response.headers["Location"] == f"{USERS}/{body['id']}"
    fetched = await client.get(response.headers["Location"], headers=bearer(token))
    assert fetched.status_code == 200

    # The new member can sign in with the password the ADMIN set.
    signin = await client.post(
        "/api/v1/sessions", json={"username": body["username"], "password": data["password"]}
    )
    assert signin.status_code == 201


async def test_non_admin_roles_cannot_create_users(
    client: AsyncClient, make_user: MakeUser
) -> None:
    for role in (Role.ADULT, Role.CHILD, Role.GUEST):
        token = await login(client, await make_user(role))
        response = await client.post(USERS, json=_new_member(), headers=bearer(token))
        assert response.status_code == 403, role
        assert response.json()["code"] == "FORBIDDEN"


async def test_create_user_requires_auth(client: AsyncClient) -> None:
    assert (await client.post(USERS, json=_new_member())).status_code == 401


async def test_create_user_validation(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user(Role.ADMIN))
    response = await client.post(
        USERS,
        json=_new_member(
            username="no spaces!",
            password="short",
            role="OWNER",
            family_id=str(uuid.uuid4()),
        ),
        headers=bearer(token),
    )

    assert response.status_code == 422
    fields = {e["field"] for e in response.json()["errors"]}
    assert {"username", "password", "role", "family_id"} <= fields


async def test_duplicate_username_is_409(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)
    someone_else = await make_user()  # another family: usernames are global
    token = await login(client, admin)

    response = await client.post(
        USERS, json=_new_member(username=someone_else.username), headers=bearer(token)
    )

    assert response.status_code == 409
    assert response.json()["code"] == "USERNAME_TAKEN"


# --- GET /users/{user_id} ------------------------------------------------------------


async def test_get_family_member(client: AsyncClient, make_user: MakeUser) -> None:
    me = await make_user(Role.CHILD)
    sibling = await make_user(family=me.user.family_id)
    response = await client.get(
        f"{USERS}/{sibling.user.id}", headers=bearer(await login(client, me))
    )
    assert response.status_code == 200
    assert response.json()["username"] == sibling.username


async def test_user_of_other_family_is_404(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)
    stranger = await make_user()
    token = await login(client, admin)

    for user_id in (stranger.user.id, uuid.uuid4()):
        response = await client.get(f"{USERS}/{user_id}", headers=bearer(token))
        assert response.status_code == 404
        assert response.json()["code"] == "NOT_FOUND"


async def test_get_user_validation_error(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    response = await client.get(f"{USERS}/not-a-uuid", headers=bearer(token))
    assert response.status_code == 422


# --- POST /users/me:change-password --------------------------------------------------


async def test_change_password_signs_out_other_devices(
    client: AsyncClient, make_user: MakeUser
) -> None:
    account = await make_user()
    phone = await login(client, account)
    laptop = await login(client, account)
    await client.get(ME, headers=bearer(phone))  # make sure the phone's session is cached

    response = await client.post(
        CHANGE_PASSWORD,
        json={"current_password": PASSWORD, "new_password": "a brand new password"},
        headers=bearer(laptop),
    )

    assert response.status_code == 204
    assert (await client.get(ME, headers=bearer(phone))).status_code == 401
    assert (await client.get(ME, headers=bearer(laptop))).status_code == 200
    old = await client.post(
        "/api/v1/sessions", json={"username": account.username, "password": PASSWORD}
    )
    assert old.status_code == 401
    new = await client.post(
        "/api/v1/sessions",
        json={"username": account.username, "password": "a brand new password"},
    )
    assert new.status_code == 201


async def test_change_password_wrong_current(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    response = await client.post(
        CHANGE_PASSWORD,
        json={"current_password": "not my password", "new_password": "a brand new password"},
        headers=bearer(token),
    )
    assert response.status_code == 400
    assert response.json()["code"] == "WRONG_PASSWORD"


async def test_change_password_rate_limited(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    body = {"current_password": "not my password", "new_password": "a brand new password"}
    for _ in range(5):
        r = await client.post(CHANGE_PASSWORD, json=body, headers=bearer(token))
        assert r.status_code == 400
    response = await client.post(CHANGE_PASSWORD, json=body, headers=bearer(token))
    assert response.status_code == 429
    assert "Retry-After" in response.headers


async def test_change_password_validation(client: AsyncClient, make_user: MakeUser) -> None:
    token = await login(client, await make_user())
    response = await client.post(
        CHANGE_PASSWORD, json={"new_password": "short"}, headers=bearer(token)
    )
    assert response.status_code == 422
    fields = {e["field"] for e in response.json()["errors"]}
    assert fields == {"current_password", "new_password"}


async def test_change_password_needs_auth(client: AsyncClient) -> None:
    response = await client.post(
        CHANGE_PASSWORD, json={"current_password": "x", "new_password": "a brand new password"}
    )
    assert response.status_code == 401


async def test_cli_password_reset_lifts_login_lockout(
    client: AsyncClient, make_user: MakeUser, db, redis
) -> None:
    """Finding 6: after an admin resets a locked-out user's password, they can sign in."""
    from homelab_api.modules.users import service as users_service

    account = await make_user()
    body = {"username": account.username, "password": "nope-nope"}
    for _ in range(5):
        await client.post("/api/v1/sessions", json=body)
    assert (await client.post("/api/v1/sessions", json=body)).status_code == 429

    await users_service.set_password(
        db, redis, username=account.username, password="reset by the admin"
    )

    response = await client.post(
        "/api/v1/sessions",
        json={"username": account.username, "password": "reset by the admin"},
    )
    assert response.status_code == 201
