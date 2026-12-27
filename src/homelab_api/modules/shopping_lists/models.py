"""Shopping lists and the items on them."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from homelab_api.core.db import Base
from homelab_api.core.models import IdMixin, TimestampMixin
from homelab_api.core.visibility import FamilyOwnedMixin


class ItemCategory(enum.StrEnum):
    """Aisle of the store, declared in the order clients show them."""

    PRODUCE = "PRODUCE"
    MEAT = "MEAT"
    DAIRY = "DAIRY"
    BAKERY = "BAKERY"
    PANTRY = "PANTRY"
    FROZEN = "FROZEN"
    DRINKS = "DRINKS"
    CLEANING = "CLEANING"
    PERSONAL_CARE = "PERSONAL_CARE"
    PHARMACY = "PHARMACY"
    HOUSEHOLD = "HOUSEHOLD"
    OTHER = "OTHER"


class ShoppingList(IdMixin, TimestampMixin, FamilyOwnedMixin, Base):
    """A list such as "Súper" or "Farmacia"."""

    __tablename__ = "shopping_lists"

    name: Mapped[str] = mapped_column(String(80))


class ShoppingItem(IdMixin, TimestampMixin, Base):
    """One thing to buy. Who sees it is decided by its list."""

    __tablename__ = "shopping_items"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    list_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("shopping_lists.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    # Free text ("2 L", "1 docena"): quick to type, and nothing calculates with it.
    quantity: Mapped[str | None] = mapped_column(String(30))
    note: Mapped[str | None] = mapped_column(String(200))
    category: Mapped[ItemCategory] = mapped_column(
        Enum(ItemCategory, native_enum=False, length=32), default=ItemCategory.OTHER
    )
    added_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )

    @property
    def checked(self) -> bool:
        """Whether it's already in the cart."""
        return self.checked_at is not None
