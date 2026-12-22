"""Families and their members."""

import enum
import uuid

from sqlalchemy import Boolean, Enum, ForeignKey, String, false, true
from sqlalchemy.orm import Mapped, mapped_column

from homelab_api.core.db import Base
from homelab_api.core.models import IdMixin, TimestampMixin


class Role(enum.StrEnum):
    """What a family member may do; mapped to permissions in ``auth/permissions.py``."""

    ADMIN = "ADMIN"
    ADULT = "ADULT"
    CHILD = "CHILD"
    GUEST = "GUEST"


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
