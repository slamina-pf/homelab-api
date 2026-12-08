from collections.abc import AsyncIterator

import pytest
from sqlalchemy import MetaData, String
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from homelab_api.core.config import get_settings
from homelab_api.core.models import IdMixin, TimestampMixin


# Separate metadata: this table must never reach Alembic autogenerate.
class _TestBase(DeclarativeBase):
    metadata = MetaData()


class Note(IdMixin, TimestampMixin, _TestBase):
    __tablename__ = "_test_models_notes"
    text: Mapped[str] = mapped_column(String(50))


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Needs PostgreSQL running (docker compose up -d db)."""
    engine = create_async_engine(get_settings().database_url)
    async with engine.begin() as conn:
        await conn.run_sync(_TestBase.metadata.drop_all)
        await conn.run_sync(_TestBase.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        yield s
    async with engine.begin() as conn:
        await conn.run_sync(_TestBase.metadata.drop_all)
    await engine.dispose()


async def test_timestamps_readable_after_insert_and_update(session: AsyncSession) -> None:
    """Regression: updated_at after an UPDATE used to raise MissingGreenlet."""
    note = Note(text="buy milk")
    session.add(note)
    await session.commit()
    assert note.id.version == 7
    created = note.created_at
    assert created.tzinfo is not None

    note.text = "buy milk and eggs"
    await session.commit()

    assert note.updated_at >= created
    assert note.created_at == created
