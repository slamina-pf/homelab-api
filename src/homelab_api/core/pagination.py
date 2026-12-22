"""Cursor pagination shared by every list endpoint (PAGE-01 to PAGE-05).

Lists are ordered by primary key. Because IDs are UUIDv7 (time-ordered), that is
creation order. The cursor is the last returned ID, base64-encoded so clients treat
it as opaque.
"""

import base64
import binascii
import uuid
from typing import Annotated, Any

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from homelab_api.core.errors import ApiError, BadRequestError

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class Page[T](BaseModel):
    """One page of a list response."""

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"items": [], "next_cursor": "AZPR4n9Qd3qD2b9rQnYb8A"}]}
    )

    items: list[T]
    next_cursor: str | None = Field(
        default=None, description="Pass as `cursor` to get the next page; null on the last page."
    )


class PageParams(BaseModel):
    """Validated pagination query parameters."""

    limit: int
    cursor: str | None


def page_params(
    limit: Annotated[
        int, Query(ge=1, le=MAX_LIMIT, description="Maximum number of items to return.")
    ] = DEFAULT_LIMIT,
    cursor: Annotated[
        str | None, Query(description="Opaque cursor from a previous page's `next_cursor`.")
    ] = None,
) -> PageParams:
    """FastAPI dependency reading ``limit`` and ``cursor`` from the query string.

    Args:
        limit: Maximum number of items per page.
        cursor: Cursor from the previous page, if any.

    Returns:
        The validated parameters.
    """
    return PageParams(limit=limit, cursor=cursor)


PageQuery = Annotated[PageParams, Depends(page_params)]


def invalid_cursor_error() -> BadRequestError:
    """Return the 400 for a cursor this API didn't produce."""
    return BadRequestError("Invalid pagination cursor.", code="INVALID_CURSOR")


# The errors ``PageQuery`` adds to a list route; document them with
# ``problem_responses(*PAGINATION_ERRORS, ...)`` (DOC-07).
PAGINATION_ERRORS: tuple[ApiError, ...] = (invalid_cursor_error(),)


def encode_cursor(last_id: uuid.UUID) -> str:
    """Turn the last item's ID into an opaque cursor.

    Args:
        last_id: ID of the last item on the current page.

    Returns:
        URL-safe base64 cursor string.
    """
    return base64.urlsafe_b64encode(last_id.bytes).decode().rstrip("=")


def decode_cursor(cursor: str) -> uuid.UUID:
    """Read the ID back out of a cursor.

    Args:
        cursor: A cursor produced by ``encode_cursor``.

    Returns:
        The ID the next page starts after.

    Raises:
        BadRequestError: If the cursor wasn't produced by this API.
    """
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        return uuid.UUID(bytes=raw)
    except (binascii.Error, ValueError) as exc:
        raise invalid_cursor_error() from exc


async def paginate(
    session: AsyncSession,
    stmt: Select[Any],
    id_column: InstrumentedAttribute[uuid.UUID],
    params: PageParams,
    *,
    descending: bool = False,
) -> Page[Any]:
    """Run a select one page at a time, ordered by ``id_column``.

    The statement must already contain the caller's family/visibility filters
    (SEC-02); this function only adds ordering, the cursor condition and the limit.

    Args:
        session: Database session.
        stmt: A ``select(Model)`` statement with filters applied.
        id_column: The model's UUIDv7 primary key column, e.g. ``Event.id``.
        params: Validated pagination parameters.
        descending: Newest first instead of oldest first (e.g. logs).

    Returns:
        A page of ORM objects; convert them with the response schema.
    """
    if params.cursor:
        after = decode_cursor(params.cursor)
        stmt = stmt.where(id_column < after if descending else id_column > after)
    order = id_column.desc() if descending else id_column
    # Fetch one extra row to know whether another page exists.
    rows = list((await session.scalars(stmt.order_by(order).limit(params.limit + 1))).all())
    has_more = len(rows) > params.limit
    items = rows[: params.limit]
    next_cursor = encode_cursor(items[-1].id) if has_more else None
    return Page[Any](items=items, next_cursor=next_cursor)
