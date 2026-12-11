"""Sign-in sessions: one row per device a user is signed in on."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from homelab_api.core.db import Base
from homelab_api.core.models import IdMixin, TimestampMixin


class UserSession(IdMixin, TimestampMixin, Base):
    """A bearer token's server-side record.

    Named ``UserSession`` to avoid confusion with SQLAlchemy's ``Session``; the table
    and API resource are ``sessions``.

    Only the SHA-256 of the token is stored, so a database dump can't be used to sign in.
    """

    __tablename__ = "sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_agent: Mapped[str | None] = mapped_column(String(255))
