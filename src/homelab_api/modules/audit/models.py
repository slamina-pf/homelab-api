"""Security events: who signed in, who changed what about which member."""

import enum
import uuid
from typing import Any

from sqlalchemy import Enum, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from homelab_api.core.db import Base
from homelab_api.core.models import IdMixin, TimestampMixin


class AuditEventType(enum.StrEnum):
    """What happened. New values may be added at any time (VER-01)."""

    LOGIN_SUCCEEDED = "LOGIN_SUCCEEDED"
    LOGIN_FAILED = "LOGIN_FAILED"
    LOGIN_RATE_LIMITED = "LOGIN_RATE_LIMITED"
    SIGNED_OUT = "SIGNED_OUT"
    SESSION_REVOKED = "SESSION_REVOKED"
    ALL_SESSIONS_REVOKED = "ALL_SESSIONS_REVOKED"
    PASSWORD_CHANGED = "PASSWORD_CHANGED"
    PASSWORD_RESET = "PASSWORD_RESET"
    MEMBER_CREATED = "MEMBER_CREATED"
    MEMBER_UPDATED = "MEMBER_UPDATED"
    MEMBER_DEACTIVATED = "MEMBER_DEACTIVATED"
    MEMBER_REACTIVATED = "MEMBER_REACTIVATED"
    AVATAR_CHANGED = "AVATAR_CHANGED"


class AuditEvent(IdMixin, TimestampMixin, Base):
    """One security event in a family. Written once, never updated.

    Rows are kept for ``audit_retention_days`` and then removed by
    ``homelab-api prune-audit``.
    """

    __tablename__ = "audit_events"
    # Lists are per family, newest first: the composite index serves both the filter
    # and the ordering (and covers family_id as a foreign key, DB-04).
    __table_args__ = (Index("ix_audit_events_family_id_id", "family_id", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"))
    # Null when the CLI did it (create-admin, set-password).
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    subject_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # Text without a CHECK constraint: adding an event type needs no migration.
    type: Mapped[AuditEventType] = mapped_column(
        Enum(AuditEventType, native_enum=False, create_constraint=False, length=40)
    )
    ip: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(String(255))
    # Never secrets: only IDs, roles, counts and reason codes.
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
