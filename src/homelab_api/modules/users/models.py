"""Families and their members."""

import enum
import uuid
from datetime import date

from sqlalchemy import Boolean, Date, Enum, ForeignKey, String, false, true
from sqlalchemy.orm import Mapped, mapped_column

from homelab_api.core.db import Base
from homelab_api.core.models import IdMixin, TimestampMixin


class Role(enum.StrEnum):
    """What a family member may do; mapped to permissions in ``auth/permissions.py``."""

    ADMIN = "ADMIN"
    ADULT = "ADULT"
    CHILD = "CHILD"
    GUEST = "GUEST"


# Calendar colours given to new members in order, so a family's first ten all differ.
# Mid-tone hues that read on both light and dark backgrounds.
CALENDAR_PALETTE = (
    "#4F7CAC",
    "#C2185B",
    "#2E7D32",
    "#EF6C00",
    "#6A1B9A",
    "#00838F",
    "#AD1457",
    "#558B2F",
    "#5D4037",
    "#3949AB",
)


class Family(IdMixin, TimestampMixin, Base):
    """A household. Every family-owned row elsewhere points here (SEC-02)."""

    __tablename__ = "families"

    name: Mapped[str] = mapped_column(String(100))


class User(IdMixin, TimestampMixin, Base):
    """A family member who can sign in. Created only by the CLI or by an ADMIN."""

    __tablename__ = "users"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    username: Mapped[str] = mapped_column(String(32), unique=True)
    display_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(255))
    # Stored as text with a CHECK constraint, not a PostgreSQL enum type, so adding a
    # role later is a one-line migration instead of ALTER TYPE.
    role: Mapped[Role] = mapped_column(
        Enum(Role, native_enum=False, create_constraint=True, length=16, name="role")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true(), default=True)
    # Set when an ADMIN resets the password; cleared when the user picks their own.
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, server_default=false(), default=False
    )
    # "#RRGGBB", uppercase. Picked from CALENDAR_PALETTE when the member is created.
    calendar_color: Mapped[str] = mapped_column(String(7))
    birth_date: Mapped[date | None] = mapped_column(Date)
    # files.owner_id points back at users; use_alter keeps the table order resolvable.
    avatar_file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("files.id", ondelete="SET NULL", use_alter=True), index=True
    )
