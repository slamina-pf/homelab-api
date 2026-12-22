"""Storing, reading and deleting files (CODE-02, CODE-03).

Other modules keep files through this service, never the object store directly
(CODE-04): an avatar upload, a scanned document or a receipt photo each call ``store``
with their purpose and keep the returned file's ID.

What is checked before anything is stored:

- Size: at most ``MAX_UPLOAD_BYTES`` (413).
- Type: sniffed from the bytes, never trusted from the client, and checked against the
  purpose's allowlist (415).
- Avatars are re-encoded: rotated upright, shrunk to 512 px, saved as WebP. That also
  strips EXIF metadata such as the GPS position of a phone photo.

Ordering keeps the database and the store consistent: the object is written first and
the row second (a failed row deletes the object); deleting removes the row first and the
object second (a failed object delete is logged and leaves an unreferenced object, never
a row without its bytes).
"""

import hashlib
import io
import logging
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import filetype
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool
from uuid_utils.compat import uuid7

from homelab_api.core.config import get_settings
from homelab_api.core.errors import (
    ContentTooLargeError,
    NotFoundError,
    ServiceUnavailableError,
    UnsupportedMediaTypeError,
)
from homelab_api.core.visibility import Visibility
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.files.clients import ObjectStore, ObjectStoreError
from homelab_api.modules.files.models import File, FilePurpose
from homelab_api.modules.sharing import service as sharing

logger = logging.getLogger(__name__)

_IMAGES = frozenset({"image/jpeg", "image/png", "image/webp", "image/heic", "image/gif"})
_DOCUMENTS = _IMAGES | {"application/pdf"}

ALLOWED_TYPES: dict[FilePurpose, frozenset[str]] = {
    FilePurpose.AVATAR: frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"}),
    FilePurpose.DOCUMENT: _DOCUMENTS,
    FilePurpose.RECEIPT: _DOCUMENTS,
    FilePurpose.ATTACHMENT: _DOCUMENTS,
}

AVATAR_SIZE = 512
# Refuse images that would decompress into huge bitmaps (decompression bombs) early.
Image.MAX_IMAGE_PIXELS = 40_000_000


def file_not_found_error() -> NotFoundError:
    """Return the 404 for a file that doesn't exist or the caller may not see (SEC-02)."""
    return NotFoundError("File not found.")


def storage_unavailable_error() -> ServiceUnavailableError:
    """Return the 503 for an unreachable object store."""
    return ServiceUnavailableError("File storage is unreachable. Try again later.")


def too_large_error() -> ContentTooLargeError:
    """Return the 413 for an upload over ``MAX_UPLOAD_BYTES``."""
    limit_mib = get_settings().max_upload_bytes / (1024 * 1024)
    return ContentTooLargeError(f"The file is larger than {limit_mib:g} MiB.")


def unsupported_type_error() -> UnsupportedMediaTypeError:
    """Return the 415 for content that isn't an accepted type for this upload."""
    return UnsupportedMediaTypeError(
        "This kind of file isn't accepted here.", code="UNSUPPORTED_FILE_TYPE"
    )


def invalid_image_error() -> UnsupportedMediaTypeError:
    """Return the 415 for an image that can't be decoded."""
    return UnsupportedMediaTypeError(
        "The image is damaged or too large to process.", code="INVALID_IMAGE"
    )


# Every error ``store`` can raise, for ``problem_responses`` on upload routes (DOC-07).
STORE_ERRORS = (
    too_large_error(),
    unsupported_type_error(),
    invalid_image_error(),
    storage_unavailable_error(),
)


@dataclass(frozen=True)
class Download:
    """An open file: its metadata and its bytes, streamed from the store."""

    file: File
    chunks: AsyncIterator[bytes]


def _clean_name(filename: str | None) -> str | None:
    if not filename:
        return None
    # Keep only the last path part and drop control characters (header injection).
    name = re.sub(r"[\x00-\x1f\x7f]", "", filename.replace("\\", "/").rsplit("/", 1)[-1])
    return name.strip()[:255] or None


def _avatar_webp(data: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image)
            image = image.convert("RGBA" if image.mode in {"RGBA", "LA", "P"} else "RGB")
            image.thumbnail((AVATAR_SIZE, AVATAR_SIZE))
            out = io.BytesIO()
            # A fresh image carries no EXIF/XMP unless passed explicitly.
            image.save(out, format="WEBP", quality=85)
            return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise invalid_image_error() from exc


async def store(
    session: AsyncSession,
    object_store: ObjectStore,
    caller: AuthContext,
    *,
    data: bytes,
    filename: str | None,
    purpose: FilePurpose,
    visibility: Visibility = Visibility.PRIVATE,
) -> File:
    """Check and store a file owned by the caller, and commit its row.

    Args:
        session: Database session.
        object_store: The object store client.
        caller: The authenticated caller; becomes the owner.
        data: The uploaded bytes.
        filename: The client's file name, kept for downloads (sanitised).
        purpose: What it's for; decides the accepted types.
        visibility: Who besides the owner may see it.

    Returns:
        The stored file.

    Raises:
        ContentTooLargeError: Over ``MAX_UPLOAD_BYTES``.
        UnsupportedMediaTypeError: ``UNSUPPORTED_FILE_TYPE`` or ``INVALID_IMAGE``.
        ServiceUnavailableError: The object store is unreachable.
    """
    if len(data) > get_settings().max_upload_bytes:
        raise too_large_error()
    kind = filetype.guess(data)
    content_type = kind.mime if kind else None
    if content_type not in ALLOWED_TYPES[purpose]:
        raise unsupported_type_error()
    if purpose == FilePurpose.AVATAR:
        data = await run_in_threadpool(_avatar_webp, data)
        content_type = "image/webp"

    file_id = uuid.UUID(str(uuid7()))
    key = f"{caller.family_id}/{file_id}"
    try:
        await object_store.put(key, data, content_type)
    except ObjectStoreError as exc:
        logger.exception("Storing a file failed")
        raise storage_unavailable_error() from exc

    row = File(
        id=file_id,
        family_id=caller.family_id,
        owner_id=caller.user_id,
        visibility=visibility,
        purpose=purpose,
        content_type=content_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        original_name=_clean_name(filename),
        storage_key=key,
    )
    session.add(row)
    try:
        await session.commit()
    except SQLAlchemyError:
        await session.rollback()
        await _delete_object(object_store, key)
        raise
    return row


async def get_visible(session: AsyncSession, caller: AuthContext, file_id: uuid.UUID) -> File:
    """Return a file's metadata if the caller may see it.

    Avatars are visible to the whole family (GUESTs included); every other file follows
    the shared visibility rule.

    Args:
        session: Database session.
        caller: The authenticated caller.
        file_id: The file.

    Returns:
        The file.

    Raises:
        NotFoundError: No such file, or the caller may not see it (SEC-02).
    """
    family_avatar = and_(File.family_id == caller.family_id, File.purpose == FilePurpose.AVATAR)
    row = await session.scalar(
        select(File).where(File.id == file_id, or_(sharing.visible_to(File, caller), family_avatar))
    )
    if row is None:
        raise file_not_found_error()
    return row


async def open_download(
    session: AsyncSession, object_store: ObjectStore, caller: AuthContext, file_id: uuid.UUID
) -> Download:
    """Open a file the caller may see, ready to stream.

    Args:
        session: Database session.
        object_store: The object store client.
        caller: The authenticated caller.
        file_id: The file.

    Returns:
        The file and an iterator over its bytes.

    Raises:
        NotFoundError: No such file, or the caller may not see it (SEC-02).
        ServiceUnavailableError: The object store is unreachable.
    """
    row = await get_visible(session, caller, file_id)
    try:
        chunks = await object_store.open(row.storage_key)
    except ObjectStoreError as exc:
        logger.exception("Reading file %s failed", row.id)
        raise storage_unavailable_error() from exc
    return Download(file=row, chunks=chunks)


async def get_by_id(session: AsyncSession, file_id: uuid.UUID) -> File | None:
    """Find a file without any visibility check. For other services, not routes.

    Args:
        session: Database session.
        file_id: The file.

    Returns:
        The file, or None.
    """
    return await session.get(File, file_id)


async def delete(session: AsyncSession, object_store: ObjectStore, row: File) -> None:
    """Delete a file's row (with its shares) and then its object. Commits.

    The caller decides who may delete; this only does it.

    Args:
        session: Database session.
        object_store: The object store client.
        row: The file to delete.
    """
    key = row.storage_key
    await sharing.delete_shares(session, row)
    await session.delete(row)
    await session.commit()
    await _delete_object(object_store, key)


async def _delete_object(object_store: ObjectStore, key: str) -> None:
    try:
        await object_store.delete(key)
    except ObjectStoreError:
        logger.exception("Object %s could not be deleted; it is now unreferenced", key)


async def storage_reachable(object_store: ObjectStore) -> bool:
    """Check the object store for the health endpoint.

    Args:
        object_store: The object store client.

    Returns:
        True if the bucket is reachable.
    """
    return await object_store.ping()
