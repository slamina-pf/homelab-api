"""The shared visibility rule (SEC-02): who sees and changes family-owned rows."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import Column, MetaData, String, Table, Uuid, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from homelab_api.core.db import engine
from homelab_api.core.errors import BadRequestError, ForbiddenError
from homelab_api.core.models import IdMixin, TimestampMixin
from homelab_api.core.visibility import FamilyOwnedMixin, Visibility
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.sharing import service as sharing
from homelab_api.modules.users.models import Role
from tests.conftest import Account, MakeUser


# Separate metadata, so this table never reaches Alembic autogenerate. The stubs only
# let the foreign keys resolve; they are never created or dropped.
class _TestBase(DeclarativeBase):
    metadata = MetaData()


Table("families", _TestBase.metadata, Column("id", Uuid, primary_key=True))
Table("users", _TestBase.metadata, Column("id", Uuid, primary_key=True))


class Note(IdMixin, TimestampMixin, FamilyOwnedMixin, _TestBase):
    __tablename__ = "_test_visibility_notes"
    title: Mapped[str] = mapped_column(String(50))


@pytest.fixture(scope="module", autouse=True)
async def _notes_table() -> AsyncIterator[None]:
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Note.__table__.drop(c, checkfirst=True))
        await conn.run_sync(lambda c: Note.__table__.create(c))
    yield
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Note.__table__.drop(c))
    await engine.dispose()


def ctx(account: Account) -> AuthContext:
    now = datetime.now(UTC)
    return AuthContext(
        session_id=uuid.uuid4(),
        user_id=account.user.id,
        family_id=account.user.family_id,
        role=account.user.role,
        session_created_at=now,
        expires_at=now,
    )


@pytest.fixture
async def world(make_user: MakeUser, db: AsyncSession) -> dict:
    owner = await make_user(Role.ADULT)
    family = owner.user.family_id
    people = {
        "owner": owner,
        "adult": await make_user(Role.ADULT, family=family),
        "child": await make_user(Role.CHILD, family=family),
        "guest": await make_user(Role.GUEST, family=family),
        "guest_shared": await make_user(Role.GUEST, family=family),
        "adult_shared": await make_user(Role.ADULT, family=family),
        "stranger": await make_user(Role.ADMIN),
    }
    notes = {
        v: Note(family_id=family, owner_id=owner.user.id, visibility=v, title=v.value)
        for v in Visibility
    }
    db.add_all(notes.values())
    await db.flush()
    await sharing.set_shares(
        db,
        ctx(owner),
        notes[Visibility.SHARED],
        [people["guest_shared"].user.id, people["adult_shared"].user.id],
    )
    await db.commit()
    yield {"people": people, "notes": notes}
    await db.rollback()
    async with engine.begin() as conn:
        await conn.execute(Note.__table__.delete().where(Note.family_id == family))


VISIBLE = {
    "owner": {"FAMILY", "PRIVATE", "SHARED"},
    "adult": {"FAMILY"},
    "child": {"FAMILY"},
    "guest": set(),
    "guest_shared": {"SHARED"},
    "adult_shared": {"FAMILY", "SHARED"},
    "stranger": set(),
}


@pytest.mark.parametrize("who", sorted(VISIBLE))
async def test_visible_to(world: dict, db: AsyncSession, who: str) -> None:
    caller = ctx(world["people"][who])
    titles = await db.scalars(select(Note.title).where(sharing.visible_to(Note, caller)))
    assert set(titles.all()) == VISIBLE[who]


@pytest.mark.parametrize(
    ("who", "visibility", "permission", "allowed"),
    [
        ("owner", Visibility.PRIVATE, "shopping.write", True),
        ("owner", Visibility.SHARED, "finances.write", True),
        ("adult", Visibility.FAMILY, "shopping.write", True),
        ("child", Visibility.FAMILY, "shopping.write", True),
        ("child", Visibility.FAMILY, "finances.write", False),
        ("guest", Visibility.FAMILY, "calendar.write", False),
        ("adult_shared", Visibility.SHARED, "shopping.write", False),
        ("adult", Visibility.PRIVATE, "shopping.write", False),
        ("stranger", Visibility.FAMILY, "shopping.write", False),
    ],
)
async def test_can_modify(
    world: dict, who: str, visibility: Visibility, permission: str, allowed: bool
) -> None:
    row = world["notes"][visibility]
    assert sharing.can_modify(row, ctx(world["people"][who]), permission) is allowed


async def test_set_shares_replaces_the_list_and_skips_the_owner(
    world: dict, db: AsyncSession
) -> None:
    owner, child = world["people"]["owner"], world["people"]["child"]
    row = world["notes"][Visibility.SHARED]

    await sharing.set_shares(db, ctx(owner), row, [child.user.id, owner.user.id, child.user.id])
    await db.commit()

    assert await sharing.shared_user_ids(db, row) == [child.user.id]


async def test_only_the_owner_sets_shares(world: dict, db: AsyncSession) -> None:
    row = world["notes"][Visibility.SHARED]
    with pytest.raises(ForbiddenError) as err:
        await sharing.set_shares(db, ctx(world["people"]["adult"]), row, [])
    assert err.value.code == "NOT_OWNER"


@pytest.mark.parametrize("target", ["stranger", "unknown", "inactive"])
async def test_shares_only_go_to_active_family_members(
    world: dict, db: AsyncSession, make_user: MakeUser, target: str
) -> None:
    owner = world["people"]["owner"]
    if target == "stranger":
        user_id = world["people"]["stranger"].user.id
    elif target == "unknown":
        user_id = uuid.uuid4()
    else:
        user_id = (
            await make_user(Role.CHILD, family=owner.user.family_id, is_active=False)
        ).user.id
    row = world["notes"][Visibility.SHARED]

    with pytest.raises(BadRequestError) as err:
        await sharing.set_shares(db, ctx(owner), row, [user_id])
    assert err.value.code == "INVALID_SHARE_TARGET"
    await db.rollback()  # expires the loaded rows
    await db.refresh(row)
    assert len(await sharing.shared_user_ids(db, row)) == 2


@pytest.mark.parametrize(
    ("who", "visibility", "allowed"),
    [
        ("owner", Visibility.PRIVATE, True),
        ("adult_shared", Visibility.SHARED, True),
        ("child", Visibility.FAMILY, True),
        ("guest_shared", Visibility.SHARED, False),
        ("stranger", Visibility.FAMILY, False),
    ],
)
async def test_can_contribute(world: dict, who: str, visibility: Visibility, allowed: bool) -> None:
    row = world["notes"][visibility]
    caller = ctx(world["people"][who])
    assert sharing.can_contribute(row, caller, "shopping.write") is allowed


async def test_audience_matches_who_sees_the_row(world: dict, db: AsyncSession) -> None:
    people, notes = world["people"], world["notes"]
    owner = people["owner"].user.id
    shared = {people["guest_shared"].user.id, people["adult_shared"].user.id}

    assert await sharing.audience_of(db, notes[Visibility.FAMILY]) is None
    assert await sharing.audience_of(db, notes[Visibility.PRIVATE]) == [owner]
    assert set(await sharing.audience_of(db, notes[Visibility.SHARED]) or []) == {owner, *shared}


def test_merge_audiences_keeps_everyone_from_both() -> None:
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    assert sharing.merge_audiences([a, b], [a, c]) == [a, b, c]
    assert sharing.merge_audiences(None, [a]) is None
    assert sharing.merge_audiences([a], None) is None


async def test_delete_shares(world: dict, db: AsyncSession) -> None:
    row = world["notes"][Visibility.SHARED]
    await sharing.delete_shares(db, row)
    await db.commit()
    assert await sharing.shared_user_ids(db, row) == []
