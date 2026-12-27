"""Events: what changed in a family, for live screens and (later) background work."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ARRAY, DateTime, ForeignKey, Index, String, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from homelab_api.core.db import Base
from homelab_api.core.models import IdMixin, TimestampMixin


class Event(IdMixin, TimestampMixin, Base):
    """One change to one resource, saved in the same transaction as the change.

    ``published_at`` is null until Redis has the event; the relay publishes the ones a
    crash or a Redis outage left behind. Rows are kept for ``event_retention_days`` and
    then removed by ``homelab-api prune-events``.
    """

    __tablename__ = "events"
    __table_args__ = (
        # The relay's work queue: almost always empty, so scanning it costs nothing.
        Index("ix_events_unpublished", "id", postgresql_where=text("published_at IS NULL")),
        Index("ix_events_created_at", "created_at"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # Null when the server did it on its own (scheduled work).
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # Free text, not an enum: each module names its own events.
    type: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str] = mapped_column(String(63))
    # No foreign key: the row can be in any table, and may just have been deleted.
    resource_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    permission: Mapped[str] = mapped_column(String(64))
    # Null means every member except GUESTs, like Visibility.FAMILY.
    audience: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(Uuid))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
