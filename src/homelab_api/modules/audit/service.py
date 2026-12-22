"""Writing and reading security events (CODE-02, CODE-03).

Other modules call ``record`` inside the transaction that makes the change, before they
commit (CODE-04), so an event exists exactly when its change does. ``record`` only adds
the row; it never commits.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.pagination import Page, PageParams, paginate
from homelab_api.core.request_meta import RequestMeta
from homelab_api.modules.audit.models import AuditEvent, AuditEventType
from homelab_api.modules.audit.schemas import AuditEventOut
from homelab_api.modules.auth.schemas import AuthContext


def record(
    session: AsyncSession,
    type: AuditEventType,
    *,
    family_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    subject_user_id: uuid.UUID | None = None,
    meta: RequestMeta | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Add a security event to the session; the caller commits it with its change.

    Args:
        session: The session holding the change being recorded.
        type: What happened.
        family_id: The family it happened in.
        actor_id: Who did it; None for the command line.
        subject_user_id: The member it happened to, if any.
        meta: Where the request came from; None for the command line.
        details: Extra facts (IDs, roles, counts, reason codes). Never secrets.
    """
    session.add(
        AuditEvent(
            family_id=family_id,
            actor_id=actor_id,
            subject_user_id=subject_user_id,
            type=type,
            ip=meta.ip if meta else None,
            user_agent=meta.user_agent if meta else None,
            details=details or {},
        )
    )


async def list_events(
    session: AsyncSession,
    caller: AuthContext,
    params: PageParams,
    *,
    type: AuditEventType | None = None,
    subject_user_id: uuid.UUID | None = None,
) -> Page[AuditEventOut]:
    """List the caller's family's events, newest first. The route checks ``audit.read``.

    Args:
        session: Database session.
        caller: The authenticated caller.
        params: Pagination parameters.
        type: Only events of this type.
        subject_user_id: Only events about this member.

    Returns:
        One page of events.
    """
    stmt = select(AuditEvent).where(AuditEvent.family_id == caller.family_id)
    if type is not None:
        stmt = stmt.where(AuditEvent.type == type)
    if subject_user_id is not None:
        stmt = stmt.where(AuditEvent.subject_user_id == subject_user_id)
    page = await paginate(session, stmt, AuditEvent.id, params, descending=True)
    return Page[AuditEventOut](
        items=[AuditEventOut.model_validate(e) for e in page.items],
        next_cursor=page.next_cursor,
    )


async def prune(session: AsyncSession, *, older_than_days: int) -> int:
    """Delete events older than the retention period, in every family.

    Args:
        session: Database session.
        older_than_days: Events created before this many days ago are deleted.

    Returns:
        How many events were deleted.
    """
    cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
    result = await session.execute(delete(AuditEvent).where(AuditEvent.created_at < cutoff))
    await session.commit()
    return result.rowcount  # type: ignore[attr-defined]
