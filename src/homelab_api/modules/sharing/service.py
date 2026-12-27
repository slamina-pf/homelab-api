"""The one visibility rule for family-owned rows (SEC-02), and managing shares.

Every module that stores ``FamilyOwnedMixin`` rows filters reads with ``visible_to``
and checks writes with ``can_modify``, so private and shared items behave the same in
every module:

- The owner always sees and may change their row.
- ``FAMILY`` rows: every member except GUESTs sees them; changing them also needs the
  module's write permission (e.g. ``shopping.write``).
- ``PRIVATE`` rows: only the owner.
- ``SHARED`` rows: the owner and the members in ``shares``, who may only read the row
  itself. A module can let them change what's *inside* it (a shopping list's items) by
  checking ``can_contribute`` instead.
- Nothing is ever visible outside the caller's family.

A row the caller can't see must answer 404, never 403 (SEC-02).
"""

import uuid
from collections.abc import Sequence
from typing import Any, Protocol

from sqlalchemy import ColumnElement, and_, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.errors import BadRequestError, ForbiddenError
from homelab_api.core.visibility import Visibility
from homelab_api.modules.auth.permissions import has_permission
from homelab_api.modules.auth.schemas import AuthContext
from homelab_api.modules.sharing.models import Share
from homelab_api.modules.users import service as users_service
from homelab_api.modules.users.models import Role


class FamilyOwned(Protocol):
    """A loaded row of a ``FamilyOwnedMixin`` model."""

    id: uuid.UUID
    family_id: uuid.UUID
    owner_id: uuid.UUID
    visibility: Visibility
    __tablename__: str


def not_owner_error() -> ForbiddenError:
    """Return the 403 for changing who sees a row you don't own."""
    return ForbiddenError("Only the owner can change who it's shared with.", code="NOT_OWNER")


def invalid_share_error() -> BadRequestError:
    """Return the 400 for sharing with someone who isn't an active member of the family."""
    return BadRequestError(
        "You can only share with active members of your family.", code="INVALID_SHARE_TARGET"
    )


def visible_to(model: Any, caller: AuthContext) -> ColumnElement[bool]:
    """Build the WHERE clause for the rows of ``model`` the caller may see.

    Args:
        model: A ``FamilyOwnedMixin`` model class, e.g. ``Note``.
        caller: The authenticated caller.

    Returns:
        A condition to pass to ``select(model).where(...)``.
    """
    shared_with_me = and_(
        model.visibility == Visibility.SHARED,
        exists().where(
            Share.resource_type == model.__tablename__,
            Share.resource_id == model.id,
            Share.user_id == caller.user_id,
        ),
    )
    seen_by = [model.owner_id == caller.user_id, shared_with_me]
    if caller.role != Role.GUEST:
        seen_by.append(model.visibility == Visibility.FAMILY)
    return and_(model.family_id == caller.family_id, or_(*seen_by))


def can_modify(row: FamilyOwned, caller: AuthContext, write_permission: str) -> bool:
    """Check whether the caller may change a row they can already see.

    Args:
        row: The loaded row.
        caller: The authenticated caller.
        write_permission: The module's write permission, e.g. ``"shopping.write"``.

    Returns:
        True for the owner, and for ``FAMILY`` rows when the role has
        ``write_permission``. Shared rows are read-only for everyone but the owner.
    """
    if row.family_id != caller.family_id:
        return False
    if row.owner_id == caller.user_id:
        return True
    return row.visibility == Visibility.FAMILY and has_permission(caller.role, write_permission)


def can_contribute(row: FamilyOwned, caller: AuthContext, write_permission: str) -> bool:
    """Check whether the caller may change what's inside a row they can already see.

    For rows people work on together, such as a shopping list's items: whoever sees the
    row may add to it. Changing the row itself still needs ``can_modify``.

    Args:
        row: A row loaded with ``visible_to(...)``; this doesn't check visibility again.
        caller: The authenticated caller.
        write_permission: The module's write permission, e.g. ``"shopping.write"``.

    Returns:
        True if the caller's role has ``write_permission``.
    """
    return row.family_id == caller.family_id and has_permission(caller.role, write_permission)


async def shared_user_ids_by_row(
    session: AsyncSession, model: Any, row_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Like ``shared_user_ids`` for many rows of one table, in a single query.

    Args:
        session: Database session.
        model: The rows' model class.
        row_ids: The rows.

    Returns:
        The members each row is shared with; rows without shares are absent.
    """
    result = await session.execute(
        select(Share.resource_id, Share.user_id)
        .where(Share.resource_type == model.__tablename__, Share.resource_id.in_(row_ids))
        .order_by(Share.id)
    )
    by_row: dict[uuid.UUID, list[uuid.UUID]] = {}
    for row_id, user_id in result:
        by_row.setdefault(row_id, []).append(user_id)
    return by_row


async def shared_user_ids(session: AsyncSession, row: FamilyOwned) -> list[uuid.UUID]:
    """List the members a row is shared with, in the order they were added.

    Args:
        session: Database session.
        row: The loaded row.

    Returns:
        The members' IDs.
    """
    result = await session.scalars(
        select(Share.user_id)
        .where(Share.resource_type == row.__tablename__, Share.resource_id == row.id)
        .order_by(Share.id)
    )
    return list(result.all())


async def audience_of(session: AsyncSession, row: FamilyOwned) -> list[uuid.UUID] | None:
    """List who sees a row, by the same rule as ``visible_to``, to address its events.

    Args:
        session: Database session.
        row: The loaded row. When its visibility or shares change, or it's deleted, also
            take the audience from before and join them with ``merge_audiences``, so
            members who lose access hear about it.

    Returns:
        The members' IDs, or None for ``FAMILY`` rows (every member except GUESTs). The
        one difference with ``visible_to``: a GUEST who owns a ``FAMILY`` row (an ADULT
        whose role was changed) sees it but gets no live updates for it.
    """
    if row.visibility == Visibility.FAMILY:
        return None
    if row.visibility == Visibility.PRIVATE:
        return [row.owner_id]
    return [row.owner_id, *await shared_user_ids(session, row)]


def merge_audiences(
    before: list[uuid.UUID] | None, after: list[uuid.UUID] | None
) -> list[uuid.UUID] | None:
    """Join two audiences from ``audience_of``.

    A GUEST who had a row shared is not covered by a ``FAMILY`` audience, so they aren't
    told when it stops being shared with them; their next load answers 404.

    Args:
        before: Who saw the row before a change.
        after: Who sees it now.

    Returns:
        Everyone in either; None if either is the whole family.
    """
    if before is None or after is None:
        return None
    return list(dict.fromkeys([*before, *after]))


async def set_shares(
    session: AsyncSession, caller: AuthContext, row: FamilyOwned, user_ids: list[uuid.UUID]
) -> None:
    """Replace the list of members a row is shared with. Doesn't commit.

    The owner is never stored as a share (they always see their row). Sharing doesn't
    change ``visibility``; set it to ``SHARED`` for the shares to matter.

    Args:
        session: Database session.
        caller: The authenticated caller; must own the row.
        row: The loaded row.
        user_ids: Everyone who should see it; empty to stop sharing.

    Raises:
        ForbiddenError: ``NOT_OWNER`` if the caller doesn't own the row.
        BadRequestError: ``INVALID_SHARE_TARGET`` if a new ID isn't an active member of the
            caller's family (other families look the same as unknown IDs, SEC-02).
    """
    if row.owner_id != caller.user_id or row.family_id != caller.family_id:
        raise not_owner_error()
    wanted = set(user_ids) - {row.owner_id}
    # Someone deactivated after the row was shared may stay in the list, so a client can
    # send back the selection it was given plus one more member.
    added = wanted - set(await shared_user_ids(session, row))
    if added and not await users_service.all_active_in_family(session, caller.family_id, added):
        raise invalid_share_error()
    await delete_shares(session, row)
    session.add_all(
        Share(
            family_id=row.family_id,
            resource_type=row.__tablename__,
            resource_id=row.id,
            user_id=user_id,
        )
        # dict.fromkeys: drop repeated IDs but keep the order they were given in.
        for user_id in dict.fromkeys(user_ids)
        if user_id in wanted
    )
    await session.flush()


async def delete_shares(session: AsyncSession, row: FamilyOwned) -> None:
    """Remove every share of a row; call it when deleting the row. Doesn't commit.

    Args:
        session: Database session.
        row: The row being deleted.
    """
    await session.execute(
        delete(Share).where(Share.resource_type == row.__tablename__, Share.resource_id == row.id)
    )
