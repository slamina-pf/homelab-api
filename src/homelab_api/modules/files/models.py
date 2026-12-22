"""Stored files: one row per object in the object store."""

import enum

from sqlalchemy import BigInteger, Enum, String
from sqlalchemy.orm import Mapped, mapped_column

from homelab_api.core.db import Base
from homelab_api.core.models import IdMixin, TimestampMixin
from homelab_api.core.visibility import FamilyOwnedMixin


class FilePurpose(enum.StrEnum):
    """What a file is for; decides which types are accepted and who may see it."""

    AVATAR = "AVATAR"
    DOCUMENT = "DOCUMENT"
    RECEIPT = "RECEIPT"
    ATTACHMENT = "ATTACHMENT"


class File(IdMixin, TimestampMixin, FamilyOwnedMixin, Base):
    """A file's metadata. The bytes live in the object store under ``storage_key``.

    Files never change: a new version is a new row, so the ID can be cached forever.
    """

    __tablename__ = "files"

    purpose: Mapped[FilePurpose] = mapped_column(
        Enum(FilePurpose, native_enum=False, create_constraint=True, length=16, name="purpose")
    )
    content_type: Mapped[str] = mapped_column(String(127))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    original_name: Mapped[str | None] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(255), unique=True)
