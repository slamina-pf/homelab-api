"""The family's security log: sign-ins, password changes, member changes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from homelab_api.core.db import get_session
from homelab_api.core.errors import problem_responses
from homelab_api.core.pagination import PAGINATION_ERRORS, Page, PageQuery
from homelab_api.modules.audit import service
from homelab_api.modules.audit.models import AuditEventType
from homelab_api.modules.audit.schemas import AuditEventOut
from homelab_api.modules.auth.deps import AUTH_ERRORS, forbidden_error, require_permission
from homelab_api.modules.auth.schemas import AuthContext

router = APIRouter(prefix="/audit-events", tags=["audit-events"])

DbSession = Annotated[AsyncSession, Depends(get_session)]


@router.get(
    "",
    summary="List security events",
    status_code=status.HTTP_200_OK,
    response_model=Page[AuditEventOut],
    responses=problem_responses(*PAGINATION_ERRORS, *AUTH_ERRORS, forbidden_error()),
)
async def list_audit_events(
    caller: Annotated[AuthContext, Depends(require_permission("audit.read"))],
    page: PageQuery,
    session: DbSession,
    type: Annotated[AuditEventType | None, Query(description="Only events of this type.")] = None,
    subject_user_id: Annotated[
        uuid.UUID | None, Query(description="Only events about this member.")
    ] = None,
) -> Page[AuditEventOut]:
    """List the family's security events, newest first.

    ADMIN only (`audit.read`). Covers sign-ins (including failed and rate-limited
    ones for existing usernames), sign-outs, password changes and resets, and changes
    to members. Events of other families never appear. Events older than the retention
    period (365 days by default) are removed.
    """
    return await service.list_events(
        session, caller, page, type=type, subject_user_id=subject_user_id
    )
