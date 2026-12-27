"""Shares: which members may see a ``SHARED`` row they don't own."""

import uuid

from sqlalchemy import ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from homelab_api.core.db import Base
from homelab_api.core.models import IdMixin, TimestampMixin


class Share(IdMixin, TimestampMixin, Base):
    """One member's access to one row of any family-owned table.

    It lets them read the row; some modules also let them change what's inside it
    (``sharing.service.can_contribute``).

    ``resource_type`` is the shared table's name and ``resource_id`` its row. There is
    no foreign key to the row (it can be in any table), so modules call
    ``sharing.service.delete_shares`` when they delete one.
    """

    __tablename__ = "shares"
    # The unique constraint's index also serves lookups by (resource_type, resource_id).
    __table_args__ = (UniqueConstraint("resource_type", "resource_id", "user_id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    resource_type: Mapped[str] = mapped_column(String(63))
    resource_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
