"""Shopping lists and their items."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import get_session
from homelab_api.core.errors import problem_responses
from homelab_api.core.pagination import PAGINATION_ERRORS, Page, PageQuery
from homelab_api.core.redis import Redis, get_redis
from homelab_api.modules.auth.deps import AUTH_ERRORS, forbidden_error, require_permission
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.sharing.service import invalid_share_error, not_owner_error
from homelab_api.modules.shopping_lists import service
from homelab_api.modules.shopping_lists.schemas import (
    ShoppingItemCreate,
    ShoppingItemOut,
    ShoppingItemUpdate,
    ShoppingListCreate,
    ShoppingListOut,
    ShoppingListUpdate,
)

router = APIRouter(prefix="/shopping-lists", tags=["shopping-lists"])

DbSession = Annotated[AsyncSession, Depends(get_session)]
RedisClient = Annotated[Redis, Depends(get_redis)]
Reader = Annotated[AuthContext, Depends(require_permission(service.READ))]
Writer = Annotated[AuthContext, Depends(require_permission(service.WRITE))]

_ACCESS_ERRORS = (*AUTH_ERRORS, forbidden_error())
_LIST_ERRORS = (*_ACCESS_ERRORS, service.list_not_found_error())
_ITEM_ERRORS = (*_LIST_ERRORS, service.item_not_found_error())


@router.get(
    "",
    summary="List shopping lists",
    status_code=status.HTTP_200_OK,
    response_model=Page[ShoppingListOut],
    responses=problem_responses(*PAGINATION_ERRORS, *_ACCESS_ERRORS),
)
async def list_shopping_lists(
    caller: Reader, page: PageQuery, session: DbSession
) -> Page[ShoppingListOut]:
    """List the shopping lists the caller sees, oldest first.

    Every role except GUEST (`shopping.read`): the family's lists, their own private
    ones and the ones shared with them.
    """
    return await service.list_lists(session, caller, page)


@router.post(
    "",
    summary="Create a shopping list",
    status_code=status.HTTP_201_CREATED,
    response_model=ShoppingListOut,
    responses=problem_responses(invalid_share_error(), *_ACCESS_ERRORS),
)
async def create_shopping_list(
    body: ShoppingListCreate,
    request: Request,
    response: Response,
    caller: Writer,
    session: DbSession,
    redis: RedisClient,
) -> ShoppingListOut:
    """Create a list owned by the caller; the whole family sees it unless told otherwise.

    Every role except GUEST (`shopping.write`). `shared_with` is only for `SHARED` lists.
    """
    created = await service.create_list(session, redis, caller, body)
    response.headers["Location"] = request.url_for("get_shopping_list", list_id=created.id).path
    return created


@router.get(
    "/{list_id}",
    summary="Get a shopping list",
    status_code=status.HTTP_200_OK,
    response_model=ShoppingListOut,
    responses=problem_responses(*_LIST_ERRORS),
)
async def get_shopping_list(
    list_id: uuid.UUID, caller: Reader, session: DbSession
) -> ShoppingListOut:
    """Return a list the caller sees, with how many items are open and checked.

    Every role except GUEST (`shopping.read`). Its items are at
    `GET /shopping-lists/{list_id}/items`.
    """
    return await service.get_list(session, caller, list_id)


@router.patch(
    "/{list_id}",
    summary="Change a shopping list",
    status_code=status.HTTP_200_OK,
    response_model=ShoppingListOut,
    responses=problem_responses(
        invalid_share_error(),
        *_LIST_ERRORS,
        service.not_list_owner_error(),
        not_owner_error(),
        service.list_not_shared_error(),
    ),
)
async def update_shopping_list(
    list_id: uuid.UUID,
    body: ShoppingListUpdate,
    caller: Writer,
    session: DbSession,
    redis: RedisClient,
) -> ShoppingListOut:
    """Rename a list or change who sees it (JSON Merge Patch).

    Every role except GUEST (`shopping.write`). Anyone who sees a `FAMILY` list can rename
    it; other lists, and who sees any list, are the owner's to change (`403 NOT_OWNER`).
    `shared_with` replaces the whole selection.
    """
    return await service.update_list(session, redis, caller, list_id, body)


@router.delete(
    "/{list_id}",
    summary="Delete a shopping list",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*_LIST_ERRORS, service.not_list_owner_error()),
)
async def delete_shopping_list(
    list_id: uuid.UUID, caller: Writer, session: DbSession, redis: RedisClient
) -> None:
    """Delete a list and every item on it. This can't be undone.

    Every role except GUEST (`shopping.write`). Anyone who sees a `FAMILY` list can delete
    it; other lists, only their owner (`403 NOT_OWNER`).
    """
    await service.delete_list(session, redis, caller, list_id)


@router.post(
    "/{list_id}:clear-checked",
    summary="Remove the checked items",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*_LIST_ERRORS),
)
async def clear_checked_items(
    list_id: uuid.UUID, caller: Writer, session: DbSession, redis: RedisClient
) -> None:
    """Remove every checked item from the list, whoever checked it.

    Everyone who sees the list (`shopping.write`). Repeating it changes nothing.
    """
    await service.clear_checked(session, redis, caller, list_id)


@router.get(
    "/{list_id}/items",
    summary="List a shopping list's items",
    status_code=status.HTTP_200_OK,
    response_model=Page[ShoppingItemOut],
    responses=problem_responses(*PAGINATION_ERRORS, *_LIST_ERRORS),
)
async def list_shopping_items(
    list_id: uuid.UUID, caller: Reader, page: PageQuery, session: DbSession
) -> Page[ShoppingItemOut]:
    """List the items in the order they were added, checked ones included.

    Everyone who sees the list (`shopping.read`).
    """
    return await service.list_items(session, caller, list_id, page)


@router.post(
    "/{list_id}/items",
    summary="Add an item to a shopping list",
    status_code=status.HTTP_201_CREATED,
    response_model=ShoppingItemOut,
    responses=problem_responses(*_LIST_ERRORS),
)
async def add_shopping_item(
    list_id: uuid.UUID,
    body: ShoppingItemCreate,
    request: Request,
    response: Response,
    caller: Writer,
    session: DbSession,
    redis: RedisClient,
) -> ShoppingItemOut:
    """Add something to buy. Only `name` is required.

    Everyone who sees the list (`shopping.write`), including members it's shared with.
    """
    item = await service.add_item(session, redis, caller, list_id, body)
    response.headers["Location"] = request.url_for(
        "get_shopping_item", list_id=list_id, item_id=item.id
    ).path
    return ShoppingItemOut.model_validate(item)


@router.get(
    "/{list_id}/items/{item_id}",
    summary="Get a shopping item",
    status_code=status.HTTP_200_OK,
    response_model=ShoppingItemOut,
    responses=problem_responses(*_ITEM_ERRORS),
)
async def get_shopping_item(
    list_id: uuid.UUID, item_id: uuid.UUID, caller: Reader, session: DbSession
) -> ShoppingItemOut:
    """Return one item. Everyone who sees the list (`shopping.read`)."""
    return ShoppingItemOut.model_validate(await service.get_item(session, caller, list_id, item_id))


@router.patch(
    "/{list_id}/items/{item_id}",
    summary="Change or check off a shopping item",
    status_code=status.HTTP_200_OK,
    response_model=ShoppingItemOut,
    responses=problem_responses(*_ITEM_ERRORS),
)
async def update_shopping_item(
    list_id: uuid.UUID,
    item_id: uuid.UUID,
    body: ShoppingItemUpdate,
    caller: Writer,
    session: DbSession,
    redis: RedisClient,
) -> ShoppingItemOut:
    """Change an item, or check it off with `checked` (JSON Merge Patch).

    Everyone who sees the list (`shopping.write`). Checking an item that is already
    checked keeps who did it first and when.
    """
    item = await service.update_item(session, redis, caller, list_id, item_id, body)
    return ShoppingItemOut.model_validate(item)


@router.delete(
    "/{list_id}/items/{item_id}",
    summary="Remove a shopping item",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*_ITEM_ERRORS),
)
async def delete_shopping_item(
    list_id: uuid.UUID,
    item_id: uuid.UUID,
    caller: Writer,
    session: DbSession,
    redis: RedisClient,
) -> None:
    """Remove an item from the list. Everyone who sees the list (`shopping.write`)."""
    await service.delete_item(session, redis, caller, list_id, item_id)
