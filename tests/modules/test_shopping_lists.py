"""Shopping lists: who sees and changes them, their items, and the events they emit."""

import asyncio
import uuid
from dataclasses import dataclass

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.modules.events import service as events_service
from homelab_api.modules.events.models import Event
from homelab_api.modules.sharing.models import Share
from homelab_api.modules.shopping_lists.models import ShoppingItem
from homelab_api.modules.users.models import Role, User
from tests.conftest import Account, MakeUser, bearer, login

URL = "/api/v1/shopping-lists"


@dataclass
class Member:
    account: Account
    headers: dict[str, str]

    @property
    def id(self) -> str:
        return str(self.account.user.id)


@pytest.fixture
async def people(client: AsyncClient, make_user: MakeUser) -> dict[str, Member]:
    """An owner, their family, and an ADMIN of another family."""
    owner = await make_user(Role.ADULT)
    family = owner.user.family_id
    accounts = {
        "owner": owner,
        "adult": await make_user(Role.ADULT, family=family),
        "child": await make_user(Role.CHILD, family=family),
        "guest": await make_user(Role.GUEST, family=family),
        "stranger": await make_user(Role.ADMIN),
    }
    return {name: Member(a, bearer(await login(client, a))) for name, a in accounts.items()}


async def new_list(client: AsyncClient, member: Member, **body) -> dict:
    response = await client.post(URL, json={"name": "Súper", **body}, headers=member.headers)
    assert response.status_code == 201, response.text
    return response.json()


async def new_item(client: AsyncClient, member: Member, list_id: str, **body) -> dict:
    response = await client.post(
        f"{URL}/{list_id}/items", json={"name": "Leche", **body}, headers=member.headers
    )
    assert response.status_code == 201, response.text
    return response.json()


async def shared_list(client: AsyncClient, people: dict[str, Member]) -> dict:
    """The owner's list, shared with the child only."""
    return await new_list(
        client, people["owner"], visibility="SHARED", shared_with=[people["child"].id]
    )


async def events_of(db: AsyncSession, list_id: str) -> list[Event]:
    result = await db.scalars(
        select(Event).where(Event.resource_id == uuid.UUID(list_id)).order_by(Event.id)
    )
    return list(result.all())


# --- Lists -------------------------------------------------------------------------


async def test_create_and_get_a_list(client: AsyncClient, people: dict[str, Member]) -> None:
    owner = people["owner"]
    response = await client.post(URL, json={"name": "  Súper "}, headers=owner.headers)
    created = response.json()

    assert response.status_code == 201
    assert response.headers["location"] == f"{URL}/{created['id']}"
    assert created["name"] == "Súper"
    assert created["owner_id"] == owner.id
    assert created["visibility"] == "FAMILY"
    assert (created["shared_with"], created["open_items"], created["checked_items"]) == ([], 0, 0)
    fetched = await client.get(f"{URL}/{created['id']}", headers=owner.headers)
    assert fetched.json() == created


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": "   "},
        {"name": "x" * 81},
        {"name": "a\x00b"},
        {"name": "A", "visibility": "PUBLIC"},
        {"name": "A", "owner_id": str(uuid.uuid4())},
        {"name": "A", "shared_with": [str(uuid.uuid4())]},
    ],
)
async def test_invalid_list_is_422(
    client: AsyncClient, people: dict[str, Member], body: dict
) -> None:
    response = await client.post(URL, json=body, headers=people["owner"].headers)
    assert response.status_code == 422


VISIBLE = {
    "FAMILY": {"owner", "adult", "child"},
    "PRIVATE": {"owner"},
    "SHARED": {"owner", "child"},
}


@pytest.mark.parametrize("visibility", list(VISIBLE))
async def test_who_sees_and_fills_a_list(
    client: AsyncClient, people: dict[str, Member], visibility: str
) -> None:
    shares = {"shared_with": [people["child"].id]} if visibility == "SHARED" else {}
    created = await new_list(client, people["owner"], visibility=visibility, **shares)
    url = f"{URL}/{created['id']}"
    item = await new_item(client, people["owner"], created["id"])

    for name, member in people.items():
        h = member.headers
        sees = name in VISIBLE[visibility]
        refused = 403 if name == "guest" else 404
        listed = await client.get(URL, headers=h)
        if name == "guest":
            assert listed.status_code == 403
        else:
            assert (created["id"] in [row["id"] for row in listed.json()["items"]]) is sees

        calls = [
            (await client.get(url, headers=h), 200),
            (await client.get(f"{url}/items", headers=h), 200),
            (await client.get(f"{url}/items/{item['id']}", headers=h), 200),
            (await client.post(f"{url}/items", json={"name": "Pan"}, headers=h), 201),
            (
                await client.patch(f"{url}/items/{item['id']}", json={"checked": False}, headers=h),
                200,
            ),
            (await client.post(f"{url}:clear-checked", headers=h), 204),
        ]
        for response, success in calls:
            expected = success if sees else refused
            assert response.status_code == expected, f"{name}: {response.request.url}"
        if sees:
            extra = await new_item(client, member, created["id"])
            removed = await client.delete(f"{url}/items/{extra['id']}", headers=h)
            assert removed.status_code == 204
        else:
            removed = await client.delete(f"{url}/items/{item['id']}", headers=h)
            assert removed.status_code == refused


@pytest.mark.parametrize(
    ("visibility", "who", "expected"),
    [
        ("FAMILY", "owner", 200),
        ("FAMILY", "child", 200),
        ("SHARED", "owner", 200),
        ("SHARED", "child", 403),
        ("SHARED", "adult", 404),
        ("PRIVATE", "adult", 404),
        ("FAMILY", "guest", 403),
        ("FAMILY", "stranger", 404),
    ],
)
async def test_who_renames_and_deletes_a_list(
    client: AsyncClient, people: dict[str, Member], visibility: str, who: str, expected: int
) -> None:
    shares = {"shared_with": [people["child"].id]} if visibility == "SHARED" else {}
    created = await new_list(client, people["owner"], visibility=visibility, **shares)
    url, headers = f"{URL}/{created['id']}", people[who].headers

    renamed = await client.patch(url, json={"name": "Mercado"}, headers=headers)
    deleted = await client.delete(url, headers=headers)

    assert renamed.status_code == expected
    assert deleted.status_code == (204 if expected == 200 else expected)
    if who == "child" and visibility == "SHARED":
        assert renamed.json()["code"] == deleted.json()["code"] == "NOT_OWNER"
    after = await client.get(url, headers=people["owner"].headers)
    assert after.status_code == (404 if expected == 200 else 200)


@pytest.mark.parametrize("body", [{"visibility": "PRIVATE"}, {"shared_with": []}])
async def test_only_the_owner_decides_who_sees_a_list(
    client: AsyncClient, people: dict[str, Member], body: dict
) -> None:
    created = await new_list(client, people["owner"])
    response = await client.patch(
        f"{URL}/{created['id']}", json=body, headers=people["adult"].headers
    )
    assert response.status_code == 403
    assert response.json()["code"] == "NOT_OWNER"


async def test_sharing_and_unsharing(
    client: AsyncClient, people: dict[str, Member], db: AsyncSession
) -> None:
    owner, child, adult = people["owner"], people["child"], people["adult"]
    created = await shared_list(client, people)
    url = f"{URL}/{created['id']}"
    assert created["shared_with"] == [child.id]

    swapped = await client.patch(url, json={"shared_with": [adult.id]}, headers=owner.headers)
    assert swapped.json()["shared_with"] == [adult.id]
    assert swapped.json()["updated_at"] > created["updated_at"]
    assert (await client.get(url, headers=child.headers)).status_code == 404

    private = await client.patch(url, json={"visibility": "PRIVATE"}, headers=owner.headers)
    assert private.json()["shared_with"] == []
    assert (await client.get(url, headers=adult.headers)).status_code == 404
    shares = await db.scalars(select(Share).where(Share.resource_id == uuid.UUID(created["id"])))
    assert shares.all() == []


async def test_sharing_errors(client: AsyncClient, people: dict[str, Member]) -> None:
    owner = people["owner"]
    url = f"{URL}/{(await new_list(client, owner))['id']}"
    child = [people["child"].id]

    conflict = await client.patch(url, json={"shared_with": child}, headers=owner.headers)
    assert (conflict.status_code, conflict.json()["code"]) == (409, "LIST_NOT_SHARED")
    mismatch = await client.patch(
        url, json={"visibility": "PRIVATE", "shared_with": child}, headers=owner.headers
    )
    assert mismatch.status_code == 422
    null = await client.patch(url, json={"name": None}, headers=owner.headers)
    assert null.status_code == 422

    stranger = {"visibility": "SHARED", "shared_with": [people["stranger"].id]}
    for response in (
        await client.patch(url, json=stranger, headers=owner.headers),
        await client.post(URL, json={"name": "A", **stranger}, headers=owner.headers),
    ):
        assert (response.status_code, response.json()["code"]) == (400, "INVALID_SHARE_TARGET")
    assert (await client.get(url, headers=owner.headers)).json()["visibility"] == "FAMILY"


async def test_shares_can_be_resent_after_a_member_is_deactivated(
    client: AsyncClient, people: dict[str, Member], db: AsyncSession
) -> None:
    created = await shared_list(client, people)
    child = await db.get(User, uuid.UUID(people["child"].id))
    assert child is not None
    child.is_active = False
    await db.commit()

    both = [people["child"].id, people["adult"].id]
    response = await client.patch(
        f"{URL}/{created['id']}", json={"shared_with": both}, headers=people["owner"].headers
    )
    assert response.status_code == 200
    assert response.json()["shared_with"] == both


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ({"visibility": "SHARED", "shared_with": ["child"]}, {"shared_with": ["adult"]}, 404),
        ({}, {"visibility": "SHARED", "shared_with": ["child"]}, 201),
    ],
    ids=["removed", "kept"],
)
async def test_adding_an_item_while_the_owner_changes_who_sees_the_list(
    client: AsyncClient,
    people: dict[str, Member],
    monkeypatch: pytest.MonkeyPatch,
    before: dict,
    after: dict,
    expected: int,
) -> None:
    def with_ids(body: dict) -> dict:
        if "shared_with" not in body:
            return body
        return {**body, "shared_with": [people[name].id for name in body["shared_with"]]}

    owner, child = people["owner"], people["child"]
    url = f"{URL}/{(await new_list(client, owner, **with_ids(before)))['id']}"
    real, about_to_commit, resume = (
        events_service.commit_and_publish,
        asyncio.Event(),
        asyncio.Event(),
    )

    async def paused(session, redis) -> None:
        if not about_to_commit.is_set():  # only the owner's request, which comes first
            about_to_commit.set()
            await resume.wait()
        await real(session, redis)

    monkeypatch.setattr(events_service, "commit_and_publish", paused)
    async with asyncio.timeout(10):
        change = asyncio.create_task(client.patch(url, json=with_ids(after), headers=owner.headers))
        await about_to_commit.wait()
        add = asyncio.create_task(
            client.post(f"{url}/items", json={"name": "Pan"}, headers=child.headers)
        )
        await asyncio.sleep(0.3)
        assert not add.done()  # waiting for the owner's change
        resume.set()
        assert (await change).status_code == 200
        assert (await add).status_code == expected


async def test_guest_cannot_create_and_unknown_ids_are_404(
    client: AsyncClient, people: dict[str, Member]
) -> None:
    refused = await client.post(URL, json={"name": "A"}, headers=people["guest"].headers)
    assert refused.status_code == 403

    h = people["owner"].headers
    assert (await client.get(f"{URL}/{uuid.uuid4()}", headers=h)).status_code == 404
    assert (await client.get(f"{URL}/nope", headers=h)).status_code == 422


async def test_lists_are_paginated_with_their_counts(
    client: AsyncClient, people: dict[str, Member]
) -> None:
    owner = people["owner"]
    first, second = await new_list(client, owner), await shared_list(client, people)
    item = await new_item(client, owner, first["id"])
    await new_item(client, owner, first["id"], name="Pan")
    await client.patch(
        f"{URL}/{first['id']}/items/{item['id']}", json={"checked": True}, headers=owner.headers
    )

    page = (await client.get(URL, params={"limit": 1}, headers=owner.headers)).json()
    assert [(r["id"], r["open_items"], r["checked_items"]) for r in page["items"]] == [
        (first["id"], 1, 1)
    ]
    rest = await client.get(URL, params={"cursor": page["next_cursor"]}, headers=owner.headers)
    assert [(r["id"], r["shared_with"]) for r in rest.json()["items"]] == [
        (second["id"], [people["child"].id])
    ]
    bad = await client.get(URL, params={"cursor": "!"}, headers=owner.headers)
    assert bad.status_code == 400


async def test_deleting_a_list_removes_its_items_and_shares(
    client: AsyncClient, people: dict[str, Member], db: AsyncSession
) -> None:
    created = await shared_list(client, people)
    await new_item(client, people["child"], created["id"])
    list_id = uuid.UUID(created["id"])

    response = await client.delete(f"{URL}/{list_id}", headers=people["owner"].headers)

    assert response.status_code == 204
    items = await db.scalars(select(ShoppingItem).where(ShoppingItem.list_id == list_id))
    shares = await db.scalars(select(Share).where(Share.resource_id == list_id))
    assert (items.all(), shares.all()) == ([], [])


# --- Items -------------------------------------------------------------------------


async def test_add_change_and_clear_item_fields(
    client: AsyncClient, people: dict[str, Member]
) -> None:
    child = people["child"]
    list_id = (await new_list(client, people["owner"]))["id"]
    response = await client.post(
        f"{URL}/{list_id}/items",
        json={"name": " Leche ", "quantity": "2 L", "note": "  ", "category": "DAIRY"},
        headers=child.headers,
    )
    item = response.json()
    url = f"{URL}/{list_id}/items/{item['id']}"

    assert response.headers["location"] == url
    assert (item["name"], item["quantity"], item["note"]) == ("Leche", "2 L", None)
    assert (item["category"], item["checked"], item["added_by_id"]) == ("DAIRY", False, child.id)

    changed = await client.patch(
        url, json={"quantity": None, "category": "OTHER"}, headers=people["owner"].headers
    )
    assert changed.status_code == 200
    assert (changed.json()["quantity"], changed.json()["category"]) == (None, "OTHER")
    assert (changed.json()["name"], changed.json()["added_by_id"]) == ("Leche", child.id)
    assert (await client.get(url, headers=child.headers)).json() == changed.json()


@pytest.mark.parametrize(
    "body",
    [
        {"name": ""},
        {"note": "a\x00b"},
        {"name": None},
        {"checked": None},
        {"category": "TOYS"},
        {"quantity": "x" * 31},
    ],
)
async def test_invalid_item_is_422(
    client: AsyncClient, people: dict[str, Member], body: dict
) -> None:
    owner = people["owner"]
    list_id = (await new_list(client, owner))["id"]
    item = await new_item(client, owner, list_id)
    url = f"{URL}/{list_id}/items"

    patched = await client.patch(f"{url}/{item['id']}", json=body, headers=owner.headers)
    assert patched.status_code == 422
    posted = await client.post(url, json={"name": "A", **body}, headers=owner.headers)
    assert posted.status_code == 422


async def test_checking_twice_keeps_who_did_it_first(
    client: AsyncClient, people: dict[str, Member]
) -> None:
    owner, child = people["owner"], people["child"]
    list_id = (await new_list(client, owner))["id"]
    url = f"{URL}/{list_id}/items/{(await new_item(client, owner, list_id))['id']}"

    first = (await client.patch(url, json={"checked": True}, headers=child.headers)).json()
    second = (await client.patch(url, json={"checked": True}, headers=owner.headers)).json()
    undone = (await client.patch(url, json={"checked": False}, headers=owner.headers)).json()

    assert first["checked"] is True
    assert first["checked_by_id"] == child.id
    assert second == first
    assert (undone["checked"], undone["checked_at"], undone["checked_by_id"]) == (False, None, None)


async def test_clear_checked_only_removes_checked_items_of_that_list(
    client: AsyncClient, people: dict[str, Member]
) -> None:
    owner = people["owner"]
    ids = {}
    for name in ("cleared", "other"):
        list_id = (await new_list(client, owner))["id"]
        done = await new_item(client, owner, list_id, name="done")
        await new_item(client, owner, list_id, name="open")
        await client.patch(
            f"{URL}/{list_id}/items/{done['id']}", json={"checked": True}, headers=owner.headers
        )
        ids[name] = list_id

    for _ in range(2):  # repeating it changes nothing
        response = await client.post(f"{URL}/{ids['cleared']}:clear-checked", headers=owner.headers)
        assert response.status_code == 204

    async def names(list_id: str) -> list[str]:
        page = await client.get(f"{URL}/{list_id}/items", headers=owner.headers)
        return [i["name"] for i in page.json()["items"]]

    assert await names(ids["cleared"]) == ["open"]
    assert await names(ids["other"]) == ["done", "open"]


async def test_item_through_the_wrong_list_is_404(
    client: AsyncClient, people: dict[str, Member]
) -> None:
    owner = people["owner"]
    item = await new_item(client, owner, (await new_list(client, owner))["id"])
    url = f"{URL}/{(await new_list(client, owner))['id']}/items/{item['id']}"

    assert (await client.get(url, headers=owner.headers)).status_code == 404
    patched = await client.patch(url, json={"checked": True}, headers=owner.headers)
    assert patched.status_code == 404
    assert (await client.delete(url, headers=owner.headers)).status_code == 404


# --- Events ------------------------------------------------------------------------


async def test_every_change_emits_its_event(
    client: AsyncClient, people: dict[str, Member], db: AsyncSession
) -> None:
    owner = people["owner"]
    h = owner.headers
    list_id = (await new_list(client, owner))["id"]
    url = f"{URL}/{list_id}"
    item_url = f"{url}/items/{(await new_item(client, owner, list_id))['id']}"
    await client.patch(url, json={"name": "Mercado"}, headers=h)
    await client.patch(item_url, json={"note": "Fría"}, headers=h)
    await client.patch(item_url, json={"note": "Fría"}, headers=h)  # no change, no event
    await client.patch(item_url, json={"checked": True}, headers=h)
    await client.patch(item_url, json={"checked": False}, headers=h)
    await client.delete(item_url, headers=h)
    await client.post(f"{url}:clear-checked", headers=h)  # nothing checked, no event
    item = await new_item(client, owner, list_id)
    await client.patch(f"{url}/items/{item['id']}", json={"checked": True}, headers=h)
    await client.post(f"{url}:clear-checked", headers=h)
    await client.delete(url, headers=h)

    events = await events_of(db, list_id)

    assert [e.type for e in events] == [
        "shopping_list.created",
        "shopping_item.created",
        "shopping_list.updated",
        "shopping_item.updated",
        "shopping_item.checked",
        "shopping_item.unchecked",
        "shopping_item.deleted",
        "shopping_item.created",
        "shopping_item.checked",
        "shopping_list.cleared",
        "shopping_list.deleted",
    ]
    assert {(e.resource_type, e.permission, e.audience) for e in events} == {
        ("shopping_lists", "shopping.read", None)
    }
    assert all(e.published_at for e in events)


async def test_members_who_lose_access_are_told(
    client: AsyncClient, people: dict[str, Member], db: AsyncSession
) -> None:
    owner, child, adult = people["owner"], people["child"], people["adult"]
    list_id = (await shared_list(client, people))["id"]
    url = f"{URL}/{list_id}"
    await client.patch(url, json={"shared_with": [adult.id]}, headers=owner.headers)
    await client.patch(url, json={"visibility": "PRIVATE"}, headers=owner.headers)
    await new_item(client, owner, list_id)
    await client.delete(url, headers=owner.headers)

    audiences = [{str(u) for u in e.audience or []} for e in await events_of(db, list_id)]

    assert audiences == [
        {owner.id, child.id},
        {owner.id, child.id, adult.id},
        {owner.id, adult.id},
        {owner.id},
        {owner.id},
    ]
