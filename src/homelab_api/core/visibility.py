"""Who may see a family-owned row: the columns every such table carries (SEC-02).

Example::

    class Note(IdMixin, TimestampMixin, FamilyOwnedMixin, Base):
        __tablename__ = "notes"

Queries filter with ``sharing.service.visible_to(Note, caller)``; never hand-write the
family/owner/share conditions in a module.
"""

import enum
import uuid

from sqlalchemy import Enum, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column


class Visibility(enum.StrEnum):
    """Who sees a row besides its owner (who always does)."""

    FAMILY = "FAMILY"
    """Every member of the family except GUESTs."""
    PRIVATE = "PRIVATE"
    """Only the owner."""
    SHARED = "SHARED"
    """The owner and the members it's shared with (GUESTs included)."""


class FamilyOwnedMixin:
    """``family_id``, ``owner_id`` and ``visibility`` for rows that belong to someone."""

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    visibility: Mapped[Visibility] = mapped_column(
        Enum(Visibility, native_enum=False, create_constraint=True, length=16, name="visibility"),
        default=Visibility.FAMILY,
    )
