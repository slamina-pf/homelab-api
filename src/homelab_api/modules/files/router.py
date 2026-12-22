"""Downloading stored files. Uploads go through the module that owns the file."""

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import get_session
from homelab_api.core.errors import problem_responses
from homelab_api.modules.auth.deps import AUTH_ERRORS, CurrentUser
from homelab_api.modules.files import service
from homelab_api.modules.files.clients import ObjectStore, get_object_store

router = APIRouter(prefix="/files", tags=["files"])

DbSession = Annotated[AsyncSession, Depends(get_session)]
Store = Annotated[ObjectStore, Depends(get_object_store)]

_INLINE = {"image/jpeg", "image/png", "image/webp", "image/gif", "application/pdf"}


def _disposition(content_type: str, name: str | None) -> str:
    kind = "inline" if content_type in _INLINE else "attachment"
    if not name:
        return kind
    ascii_name = name.encode("ascii", "replace").decode().replace('"', "")
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


@router.get(
    "/{file_id}/content",
    summary="Download a file",
    status_code=status.HTTP_200_OK,
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "The file's bytes, with its real `Content-Type`.",
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        },
        **problem_responses(
            *AUTH_ERRORS, service.file_not_found_error(), service.storage_unavailable_error()
        ),
    },
)
async def download_file(
    file_id: uuid.UUID, caller: CurrentUser, session: DbSession, object_store: Store
) -> StreamingResponse:
    """Stream a file the caller may see.

    Avatars are visible to the whole family; other files follow their visibility
    (owner, family or shared with the caller). Anything else returns `404`. Files never
    change, so responses may be cached privately for a year; `ETag` is the SHA-256.
    """
    download = await service.open_download(session, object_store, caller, file_id)
    row = download.file
    return StreamingResponse(
        download.chunks,
        media_type=row.content_type,
        headers={
            "Content-Length": str(row.size_bytes),
            "Content-Disposition": _disposition(row.content_type, row.original_name),
            "ETag": f'"{row.sha256}"',
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )
