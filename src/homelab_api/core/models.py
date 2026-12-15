"""Column mixins every table uses (DB-01).

Example::

    class ShoppingList(IdMixin, TimestampMixin, Base):
        __tablename__ = "shopping_lists"
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column
from uuid_utils.compat import uuid7


class IdMixin:
    """UUIDv7 primary key: time-ordered, so it doubles as the pagination key."""

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid7)


class TimestampMixin:
    """``created_at`` and ``updated_at`` as timezone-aware timestamps, set by PostgreSQL.

    ``eager_defaults`` makes SQLAlchemy read the database-generated values back with
    ``RETURNING`` on every INSERT and UPDATE. Without it, reading ``updated_at`` after an
    update triggers a lazy load, which fails with ``MissingGreenlet`` under asyncio.
    """

    __mapper_args__ = {"eager_defaults": True}

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
