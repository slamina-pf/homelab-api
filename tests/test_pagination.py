from collections.abc import AsyncIterator

import pytest
from sqlalchemy import MetaData, String, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from uuid_utils.compat import uuid7

from homelab_api.core.config import get_settings
from homelab_api.core.errors import BadRequestError
from homelab_api.core.models import IdMixin
from homelab_api.core.pagination import PageParams, decode_cursor, encode_cursor, paginate


# Separate metadata: this table must never reach Alembic autogenerate.
class _TestBase(DeclarativeBase):
    metadata = MetaData()


class Thing(IdMixin, _TestBase):
    __tablename__ = "_test_pagination_things"
    name: Mapped[str] = mapped_column(String(20))


def test_cursor_round_trip() -> None:
    value = uuid7()
    assert decode_cursor(encode_cursor(value)) == value


@pytest.mark.parametrize("cursor", ["not-a-cursor!", "abc", ""])
def test_invalid_cursor_is_bad_request(cursor: str) -> None:
    with pytest.raises(BadRequestError):
        decode_cursor(cursor)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Needs PostgreSQL running (docker compose up -d db)."""
    engine = create_async_engine(get_settings().database_url)
    async with engine.begin() as conn:
        # Drop first in case an earlier crashed run left the table behind.
        await conn.run_sync(_TestBase.metadata.drop_all)
        await conn.run_sync(_TestBase.metadata.create_all)
    async with async_sessionmaker(engine)() as s:
        s.add_all(Thing(name=f"thing {i}") for i in range(5))
        await s.commit()
        yield s
    async with engine.begin() as conn:
        await conn.run_sync(_TestBase.metadata.drop_all)
    await engine.dispose()


async def test_paginate_walks_all_rows_in_order(session: AsyncSession) -> None:
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        page = await paginate(session, select(Thing), Thing.id, PageParams(limit=2, cursor=cursor))
        seen += [t.name for t in page.items]
        pages += 1
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    assert pages == 3
    assert seen == [f"thing {i}" for i in range(5)]
