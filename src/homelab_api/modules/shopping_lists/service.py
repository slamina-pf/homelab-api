"""Shopping lists: who may change them, their items, and the events they emit.

Lists follow the shared visibility rule. Everyone who sees a list may change its items
(``can_contribute``); renaming or deleting it follows ``can_modify``, and only the owner
decides who sees it.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.errors import ConflictError, ForbiddenError, NotFoundError
from homelab_api.core.pagination import Page, PageParams, paginate
from homelab_api.core.redis import Redis
from homelab_api.core.visibility import Visibility
from homelab_api.modules.auth.deps import forbidden_error
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.events import service as events
from homelab_api.modules.sharing import service as sharing
from homelab_api.modules.shopping_lists.models import ShoppingItem, ShoppingList
from homelab_api.modules.shopping_lists.schemas import (
    ShoppingItemCreate,
    ShoppingItemOut,
    ShoppingItemUpdate,
    ShoppingListCreate,
    ShoppingListOut,
    ShoppingListUpdate,
)

READ = "shopping.read"
WRITE = "shopping.write"


def list_not_found_error() -> NotFoundError:
    """Return the 404 for a list that doesn't exist or the caller can't see."""
    return NotFoundError("Shopping list not found.")


def item_not_found_error() -> NotFoundError:
    """Return the 404 for an item that isn't on the list."""
    return NotFoundError("Shopping item not found.")


def not_list_owner_error() -> ForbiddenError:
    """Return the 403 for renaming or deleting a list that was shared with you."""
    return ForbiddenError("Only the owner can rename or delete this list.", code="NOT_OWNER")


def list_not_shared_error() -> ConflictError:
    """Return the 409 for choosing who sees a list that isn't ``SHARED``."""
    return ConflictError(
        "Set visibility to SHARED to choose who sees this list.", code="LIST_NOT_SHARED"
    )


async def _get_list(session: AsyncSession, caller: AuthContext, list_id: uuid.UUID) -> ShoppingList:
    row = await session.scalar(
        select(ShoppingList)
        .where(ShoppingList.id == list_id, sharing.visible_to(ShoppingList, caller))
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise list_not_found_error()
    return row


async def _lock_list(
    session: AsyncSession, caller: AuthContext, list_id: uuid.UUID, *, to_fill: bool = False
) -> ShoppingList:
    """Lock a list, then check the caller sees it.

    Two statements on purpose: a single one that waits for the lock would decide with the
    shares from before the wait, letting in a member who was removed meanwhile.

    Args:
        session: Database session.
        caller: The authenticated caller.
        list_id: The list.
        to_fill: Only its items will change: a lock that lets others change items too and
            only holds off changes to the list itself.

    Returns:
        The list as it is now.

    Raises:
        NotFoundError: No such list, or the caller can't see it.
    """
    await session.execute(
        select(ShoppingList.id)
        .where(ShoppingList.id == list_id, ShoppingList.family_id == caller.family_id)
        .with_for_update(read=to_fill)
    )
    return await _get_list(session, caller, list_id)


async def _get_list_to_fill(
    session: AsyncSession, caller: AuthContext, list_id: uuid.UUID
) -> ShoppingList:
    row = await _lock_list(session, caller, list_id, to_fill=True)
    if not sharing.can_contribute(row, caller, WRITE):
        raise forbidden_error()
    return row


async def _get_item(
    session: AsyncSession, row: ShoppingList, item_id: uuid.UUID, *, lock: bool = False
) -> ShoppingItem:
    stmt = select(ShoppingItem).where(ShoppingItem.id == item_id, ShoppingItem.list_id == row.id)
    item = await session.scalar(stmt.with_for_update() if lock else stmt)
    if item is None:
        raise item_not_found_error()
    return item


def _emit(
    session: AsyncSession,
    caller: AuthContext,
    type: str,
    row: ShoppingList,
    audience: list[uuid.UUID] | None,
    item: ShoppingItem | None = None,
) -> None:
    # Item events point at the list too: that's what an open screen loads again.
    events.emit(
        session,
        caller,
        type,
        resource_type=ShoppingList.__tablename__,
        resource_id=row.id,
        permission=READ,
        audience=audience,
        payload={"item_id": str(item.id), "name": item.name} if item else {"name": row.name},
    )


async def _lists_out(session: AsyncSession, rows: Sequence[ShoppingList]) -> list[ShoppingListOut]:
    """Add the item counts and shares, with one query each for the whole page."""
    ids = [row.id for row in rows]
    if not ids:
        return []
    counts = {
        list_id: (total - checked, checked)
        for list_id, total, checked in await session.execute(
            select(ShoppingItem.list_id, func.count(), func.count(ShoppingItem.checked_at))
            .where(ShoppingItem.list_id.in_(ids))
            .group_by(ShoppingItem.list_id)
        )
    }
    shares = await sharing.shared_user_ids_by_row(session, ShoppingList, ids)
    out = []
    for row in rows:
        open_items, checked_items = counts.get(row.id, (0, 0))
        out.append(
            ShoppingListOut(
                id=row.id,
                name=row.name,
                owner_id=row.owner_id,
                visibility=row.visibility,
                shared_with=shares.get(row.id, []),
                open_items=open_items,
                checked_items=checked_items,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
        )
    return out


async def list_lists(
    session: AsyncSession, caller: AuthContext, params: PageParams
) -> Page[ShoppingListOut]:
    """List the shopping lists the caller sees, oldest first.

    Args:
        session: Database session.
        caller: The authenticated caller.
        params: Pagination parameters.

    Returns:
        One page of lists.
    """
    stmt = select(ShoppingList).where(sharing.visible_to(ShoppingList, caller))
    page = await paginate(session, stmt, ShoppingList.id, params)
    return Page[ShoppingListOut](
        items=await _lists_out(session, page.items), next_cursor=page.next_cursor
    )


async def get_list(
    session: AsyncSession, caller: AuthContext, list_id: uuid.UUID
) -> ShoppingListOut:
    """Return one list.

    Args:
        session: Database session.
        caller: The authenticated caller.
        list_id: The list.

    Returns:
        The list with its item counts.

    Raises:
        NotFoundError: No such list, or the caller can't see it.
    """
    row = await _get_list(session, caller, list_id)
    return (await _lists_out(session, [row]))[0]


async def create_list(
    session: AsyncSession, redis: Redis, caller: AuthContext, data: ShoppingListCreate
) -> ShoppingListOut:
    """Create a list owned by the caller.

    Args:
        session: Database session.
        redis: Redis client, to announce the change.
        caller: The authenticated caller.
        data: The new list.

    Returns:
        The created list.

    Raises:
        BadRequestError: ``INVALID_SHARE_TARGET``.
    """
    row = ShoppingList(
        family_id=caller.family_id,
        owner_id=caller.user_id,
        name=data.name,
        visibility=data.visibility,
    )
    session.add(row)
    await session.flush()
    if data.visibility == Visibility.SHARED:
        await sharing.set_shares(session, caller, row, data.shared_with)
    _emit(session, caller, "shopping_list.created", row, await sharing.audience_of(session, row))
    out = (await _lists_out(session, [row]))[0]
    await events.commit_and_publish(session, redis)
    return out


async def update_list(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    list_id: uuid.UUID,
    data: ShoppingListUpdate,
) -> ShoppingListOut:
    """Rename a list or change who sees it.

    Args:
        session: Database session.
        redis: Redis client, to announce the change.
        caller: The authenticated caller.
        list_id: The list.
        data: The fields to change.

    Returns:
        The list after the change.

    Raises:
        NotFoundError: No such list, or the caller can't see it.
        ForbiddenError: ``NOT_OWNER``.
        BadRequestError: ``INVALID_SHARE_TARGET``.
        ConflictError: ``LIST_NOT_SHARED``: ``shared_with`` for a list that isn't
            ``SHARED``.
    """
    changes = data.model_dump(exclude_unset=True)
    row = await _lock_list(session, caller, list_id)
    if not changes:
        return (await _lists_out(session, [row]))[0]
    if not sharing.can_modify(row, caller, WRITE):
        raise not_list_owner_error()
    if ("visibility" in changes or "shared_with" in changes) and row.owner_id != caller.user_id:
        raise sharing.not_owner_error()

    before = await sharing.audience_of(session, row)
    row.name = changes.get("name", row.name)
    row.visibility = changes.get("visibility", row.visibility)
    if row.visibility != Visibility.SHARED:
        if changes.get("shared_with"):
            raise list_not_shared_error()
        await sharing.delete_shares(session, row)
    elif "shared_with" in changes:
        await sharing.set_shares(session, caller, row, changes["shared_with"])
    # Shares are in another table, so changing only them wouldn't touch the list's row.
    row.updated_at = datetime.now(UTC)
    await session.flush()

    after = await sharing.audience_of(session, row)
    _emit(session, caller, "shopping_list.updated", row, sharing.merge_audiences(before, after))
    out = (await _lists_out(session, [row]))[0]
    await events.commit_and_publish(session, redis)
    return out


async def delete_list(
    session: AsyncSession, redis: Redis, caller: AuthContext, list_id: uuid.UUID
) -> None:
    """Delete a list and everything on it.

    Args:
        session: Database session.
        redis: Redis client, to announce the change.
        caller: The authenticated caller.
        list_id: The list.

    Raises:
        NotFoundError: No such list, or the caller can't see it.
        ForbiddenError: ``NOT_OWNER``.
    """
    row = await _lock_list(session, caller, list_id)
    if not sharing.can_modify(row, caller, WRITE):
        raise not_list_owner_error()
    _emit(session, caller, "shopping_list.deleted", row, await sharing.audience_of(session, row))
    await sharing.delete_shares(session, row)
    await session.delete(row)
    await events.commit_and_publish(session, redis)


async def list_items(
    session: AsyncSession, caller: AuthContext, list_id: uuid.UUID, params: PageParams
) -> Page[ShoppingItemOut]:
    """List a list's items in the order they were added.

    Args:
        session: Database session.
        caller: The authenticated caller.
        list_id: The list.
        params: Pagination parameters.

    Returns:
        One page of items.

    Raises:
        NotFoundError: No such list, or the caller can't see it.
    """
    row = await _get_list(session, caller, list_id)
    stmt = select(ShoppingItem).where(ShoppingItem.list_id == row.id)
    page = await paginate(session, stmt, ShoppingItem.id, params)
    return Page[ShoppingItemOut](
        items=[ShoppingItemOut.model_validate(i) for i in page.items],
        next_cursor=page.next_cursor,
    )


async def get_item(
    session: AsyncSession, caller: AuthContext, list_id: uuid.UUID, item_id: uuid.UUID
) -> ShoppingItem:
    """Return one item.

    Args:
        session: Database session.
        caller: The authenticated caller.
        list_id: The list it's on.
        item_id: The item.

    Returns:
        The item.

    Raises:
        NotFoundError: The caller can't see the list, or the item isn't on it.
    """
    return await _get_item(session, await _get_list(session, caller, list_id), item_id)


async def add_item(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    list_id: uuid.UUID,
    data: ShoppingItemCreate,
) -> ShoppingItem:
    """Add an item to a list.

    Args:
        session: Database session.
        redis: Redis client, to announce the change.
        caller: The authenticated caller.
        list_id: The list.
        data: The new item.

    Returns:
        The created item.

    Raises:
        NotFoundError: No such list, or the caller can't see it.
    """
    row = await _get_list_to_fill(session, caller, list_id)
    item = ShoppingItem(
        family_id=row.family_id, list_id=row.id, added_by_id=caller.user_id, **data.model_dump()
    )
    session.add(item)
    await session.flush()
    audience = await sharing.audience_of(session, row)
    _emit(session, caller, "shopping_item.created", row, audience, item)
    await events.commit_and_publish(session, redis)
    return item


async def update_item(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    list_id: uuid.UUID,
    item_id: uuid.UUID,
    data: ShoppingItemUpdate,
) -> ShoppingItem:
    """Change an item, or check it off.

    Checking an item that is already checked keeps who did it first and when.

    Args:
        session: Database session.
        redis: Redis client, to announce the change.
        caller: The authenticated caller.
        list_id: The list it's on.
        item_id: The item.
        data: The fields to change.

    Returns:
        The item after the change.

    Raises:
        NotFoundError: The caller can't see the list, or the item isn't on it.
    """
    changes = data.model_dump(exclude_unset=True)
    checked = changes.pop("checked", None)
    row = await _get_list_to_fill(session, caller, list_id)
    item = await _get_item(session, row, item_id, lock=True)

    types = []
    if any(getattr(item, field) != value for field, value in changes.items()):
        for field, value in changes.items():
            setattr(item, field, value)
        types.append("shopping_item.updated")
    if checked is not None and checked != item.checked:
        item.checked_at = datetime.now(UTC) if checked else None
        item.checked_by_id = caller.user_id if checked else None
        types.append("shopping_item.checked" if checked else "shopping_item.unchecked")

    if types:
        await session.flush()
        audience = await sharing.audience_of(session, row)
        for type in types:
            _emit(session, caller, type, row, audience, item)
        await events.commit_and_publish(session, redis)
    return item


async def delete_item(
    session: AsyncSession,
    redis: Redis,
    caller: AuthContext,
    list_id: uuid.UUID,
    item_id: uuid.UUID,
) -> None:
    """Remove an item from a list.

    Args:
        session: Database session.
        redis: Redis client, to announce the change.
        caller: The authenticated caller.
        list_id: The list it's on.
        item_id: The item.

    Raises:
        NotFoundError: The caller can't see the list, or the item isn't on it.
    """
    row = await _get_list_to_fill(session, caller, list_id)
    item = await _get_item(session, row, item_id, lock=True)
    audience = await sharing.audience_of(session, row)
    _emit(session, caller, "shopping_item.deleted", row, audience, item)
    await session.delete(item)
    await events.commit_and_publish(session, redis)


async def clear_checked(
    session: AsyncSession, redis: Redis, caller: AuthContext, list_id: uuid.UUID
) -> None:
    """Remove every checked item from a list. Repeating it changes nothing.

    Args:
        session: Database session.
        redis: Redis client, to announce the change.
        caller: The authenticated caller.
        list_id: The list.

    Raises:
        NotFoundError: No such list, or the caller can't see it.
    """
    row = await _get_list_to_fill(session, caller, list_id)
    result = await session.execute(
        delete(ShoppingItem).where(
            ShoppingItem.list_id == row.id, ShoppingItem.checked_at.is_not(None)
        )
    )
    if result.rowcount:  # type: ignore[attr-defined]
        audience = await sharing.audience_of(session, row)
        _emit(session, caller, "shopping_list.cleared", row, audience)
    await events.commit_and_publish(session, redis)
