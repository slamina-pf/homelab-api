"""Profiles: calendar colour, birth date and avatar, for myself and as an ADMIN."""

import asyncio
import io
import uuid
from collections.abc import AsyncIterator
from datetime import date, timedelta

import pytest
from httpx import AsyncClient, Response
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.config import get_settings
from homelab_api.main import app
from homelab_api.modules.audit.models import AuditEvent
from homelab_api.modules.files.clients import ObjectStore, get_object_store
from homelab_api.modules.files.models import File
from homelab_api.modules.users.models import CALENDAR_PALETTE, Role
from tests.conftest import Account, BrokenObjectStore, MakeUser, bearer, login

USERS = "/api/v1/users"
ME = f"{USERS}/me"
AVATAR = f"{ME}/avatar"


def picture(size: tuple[int, int] = (800, 600)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (30, 90, 200)).save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
async def store(client: AsyncClient) -> AsyncIterator[ObjectStore]:
    """The real object store, shared with the app; removes what the test left behind."""
    keys: list[str] = []

    class Tracking(ObjectStore):
        async def put(self, key: str, data: bytes, content_type: str) -> None:
            keys.append(key)
            await super().put(key, data, content_type)

    s = Tracking()
    app.dependency_overrides[get_object_store] = lambda: s
    yield s
    for key in keys:
        await s.delete(key)
    await s.close()


async def upload(
    client: AsyncClient, token: dict, url: str = AVATAR, data: bytes | None = None
) -> Response:
    content = picture() if data is None else data
    return await client.put(
        url, files={"file": ("me.png", content, "image/png")}, headers=bearer(token)
    )


async def avatar_events(db: AsyncSession, subject: Account) -> list[AuditEvent]:
    stmt = select(AuditEvent).where(
        AuditEvent.subject_user_id == subject.user.id, AuditEvent.type == "AVATAR_CHANGED"
    )
    return list((await db.scalars(stmt.order_by(AuditEvent.id))).all())


async def family_files(db: AsyncSession, account: Account) -> list[File]:
    stmt = select(File).where(File.family_id == account.user.family_id)
    return list((await db.scalars(stmt)).all())


# --- PATCH /users/me --------------------------------------------------------------------


@pytest.mark.parametrize("role", list(Role))
async def test_every_role_changes_own_profile(
    client: AsyncClient, make_user: MakeUser, role: Role
) -> None:
    token = await login(client, await make_user(role))

    response = await client.patch(
        ME,
        json={"display_name": "Sofi", "calendar_color": "#c2185b", "birth_date": "2015-04-23"},
        headers=bearer(token),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["display_name"] == "Sofi"
    assert body["calendar_color"] == "#C2185B"
    assert body["birth_date"] == "2015-04-23"
    assert body == (await client.get(ME, headers=bearer(token))).json()


async def test_profile_patch_keeps_what_is_not_sent_and_null_clears_birth_date(
    client: AsyncClient, make_user: MakeUser
) -> None:
    token = await login(client, await make_user())
    await client.patch(ME, json={"birth_date": "2015-04-23"}, headers=bearer(token))

    kept = await client.patch(ME, json={"display_name": "Ana"}, headers=bearer(token))
    assert kept.json()["birth_date"] == "2015-04-23"
    cleared = await client.patch(ME, json={"birth_date": None}, headers=bearer(token))
    assert cleared.status_code == 200
    assert cleared.json()["birth_date"] is None
    assert cleared.json()["display_name"] == "Ana"


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"display_name": None}, "display_name"),
        ({"display_name": ""}, "display_name"),
        ({"calendar_color": None}, "calendar_color"),
        ({"calendar_color": "red"}, "calendar_color"),
        ({"calendar_color": "#12345"}, "calendar_color"),
        ({"birth_date": "1899-12-31"}, "birth_date"),
        ({"birth_date": (date.today() + timedelta(days=2)).isoformat()}, "birth_date"),
        ({"role": "ADMIN"}, "role"),
        ({"username": "other"}, "username"),
        ({"avatar_file_id": str(uuid.uuid4())}, "avatar_file_id"),
    ],
)
async def test_profile_validation(
    client: AsyncClient, make_user: MakeUser, body: dict, field: str
) -> None:
    token = await login(client, await make_user())
    response = await client.patch(ME, json=body, headers=bearer(token))
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == [field]


async def test_profile_needs_auth(client: AsyncClient) -> None:
    assert (await client.patch(ME, json={})).status_code == 401
    assert (await client.put(AVATAR, files={"file": ("a.png", picture())})).status_code == 401
    assert (await client.delete(AVATAR)).status_code == 401


# --- Colours and birth dates managed by an ADMIN ----------------------------------------


async def test_new_members_get_different_colours(client: AsyncClient, make_user: MakeUser) -> None:
    admin = await make_user(Role.ADMIN)  # has the first palette colour
    token = await login(client, admin)
    colors = []
    for _ in range(len(CALENDAR_PALETTE)):
        response = await client.post(
            USERS,
            json={
                "username": f"t-{uuid.uuid4().hex[:12]}",
                "display_name": "Kid",
                "password": "correct horse battery",
                "role": "CHILD",
            },
            headers=bearer(token),
        )
        assert response.status_code == 201
        colors.append(response.json()["calendar_color"])
    # The rest of the palette in order, then it starts over.
    assert colors == [*CALENDAR_PALETTE[1:], CALENDAR_PALETTE[0]]


async def test_admin_changes_member_details_and_it_is_audited(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession
) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id)

    response = await client.patch(
        f"{USERS}/{kid.user.id}",
        json={"calendar_color": "#2E7D32", "birth_date": "2015-04-23"},
        headers=bearer(await login(client, admin)),
    )

    assert response.status_code == 200
    assert response.json()["calendar_color"] == "#2E7D32"
    event = await db.scalar(
        select(AuditEvent).where(
            AuditEvent.subject_user_id == kid.user.id, AuditEvent.type == "MEMBER_UPDATED"
        )
    )
    assert event is not None
    assert event.details == {
        "calendar_color": {"from": "#4F7CAC", "to": "#2E7D32"},
        "birth_date": {"from": None, "to": "2015-04-23"},
    }


# --- Avatars ----------------------------------------------------------------------------


@pytest.mark.parametrize("role", list(Role))
async def test_every_role_sets_own_avatar(
    client: AsyncClient, make_user: MakeUser, store: ObjectStore, role: Role
) -> None:
    me = await make_user(role)
    relative = await make_user(Role.GUEST, family=me.user.family_id)
    stranger = await make_user(Role.ADMIN)

    response = await upload(client, await login(client, me))

    assert response.status_code == 200
    file_id = response.json()["avatar_file_id"]
    url = f"/api/v1/files/{file_id}/content"
    seen = await client.get(url, headers=bearer(await login(client, relative)))
    assert seen.status_code == 200
    assert seen.headers["content-type"] == "image/webp"
    assert Image.open(io.BytesIO(seen.content)).size == (512, 384)
    hidden = await client.get(url, headers=bearer(await login(client, stranger)))
    assert hidden.status_code == 404


async def test_new_avatar_replaces_and_deletes_the_old_one(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: ObjectStore
) -> None:
    me = await make_user()
    token = await login(client, me)
    first = (await upload(client, token)).json()["avatar_file_id"]
    [old] = await family_files(db, me)

    second = (await upload(client, token, data=picture((100, 100)))).json()["avatar_file_id"]

    assert second != first
    assert [str(f.id) for f in await family_files(db, me)] == [second]
    assert not await store.exists(old.storage_key)
    assert len(await avatar_events(db, me)) == 2


async def test_simultaneous_uploads_leave_one_file(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: ObjectStore
) -> None:
    me = await make_user()
    token = await login(client, me)
    await upload(client, token)

    responses = await asyncio.gather(*(upload(client, token) for _ in range(4)))

    assert [r.status_code for r in responses] == [200] * 4
    current = (await client.get(ME, headers=bearer(token))).json()["avatar_file_id"]
    assert [str(f.id) for f in await family_files(db, me)] == [current]


async def test_remove_avatar_is_idempotent(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: ObjectStore
) -> None:
    me = await make_user()
    token = await login(client, me)
    await upload(client, token)
    [row] = await family_files(db, me)

    for _ in range(2):
        assert (await client.delete(AVATAR, headers=bearer(token))).status_code == 204

    assert (await client.get(ME, headers=bearer(token))).json()["avatar_file_id"] is None
    assert await family_files(db, me) == []
    assert not await store.exists(row.storage_key)
    events = await avatar_events(db, me)
    assert [e.details for e in events][1] == {"removed": True}
    assert len(events) == 2


async def test_admin_manages_a_members_avatar(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: ObjectStore
) -> None:
    admin = await make_user(Role.ADMIN)
    kid = await make_user(Role.CHILD, family=admin.user.family_id)
    token = await login(client, admin)
    url = f"{USERS}/{kid.user.id}/avatar"

    response = await upload(client, token, url)

    assert response.status_code == 200
    assert response.json()["id"] == str(kid.user.id)
    assert response.json()["avatar_file_id"] is not None
    assert (await client.get(ME, headers=bearer(token))).json()["avatar_file_id"] is None
    assert (await client.delete(url, headers=bearer(token))).status_code == 204
    assert [e.actor_id for e in await avatar_events(db, kid)] == [admin.user.id] * 2


@pytest.mark.parametrize("role", [Role.ADULT, Role.CHILD, Role.GUEST])
async def test_only_admins_manage_other_avatars(
    client: AsyncClient, make_user: MakeUser, store: ObjectStore, role: Role
) -> None:
    me = await make_user(role)
    other = await make_user(Role.CHILD, family=me.user.family_id)
    token = await login(client, me)
    url = f"{USERS}/{other.user.id}/avatar"
    assert (await upload(client, token, url)).status_code == 403
    assert (await client.delete(url, headers=bearer(token))).status_code == 403


async def test_avatar_of_other_family_is_404(
    client: AsyncClient, make_user: MakeUser, db: AsyncSession, store: ObjectStore
) -> None:
    admin = await make_user(Role.ADMIN)
    stranger = await make_user(Role.CHILD)
    token = await login(client, admin)
    for user_id in (stranger.user.id, uuid.uuid4()):
        url = f"{USERS}/{user_id}/avatar"
        assert (await upload(client, token, url)).status_code == 404
        assert (await client.delete(url, headers=bearer(token))).status_code == 404
    assert await family_files(db, admin) == []


async def test_avatar_refuses_bad_uploads_and_keeps_the_current_one(
    client: AsyncClient,
    make_user: MakeUser,
    store: ObjectStore,
) -> None:
    token = await login(client, await make_user())
    current = (await upload(client, token)).json()["avatar_file_id"]

    assert (await client.put(AVATAR, headers=bearer(token))).status_code == 422
    text = await upload(client, token, data=b"not a picture")
    assert (text.status_code, text.json()["code"]) == (415, "UNSUPPORTED_FILE_TYPE")
    damaged = await upload(client, token, data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    assert (damaged.status_code, damaged.json()["code"]) == (415, "INVALID_IMAGE")
    # Over the real limit: the documented detail names it.
    large = await upload(client, token, data=b"\x00" * (get_settings().max_upload_bytes + 1))
    assert large.status_code == 413
    app.dependency_overrides[get_object_store] = BrokenObjectStore
    assert (await upload(client, token)).status_code == 503

    me = await client.get(ME, headers=bearer(token))
    assert me.json()["avatar_file_id"] == current
