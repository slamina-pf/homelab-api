"""Response bodies for the audit log (BODY-03)."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from homelab_api.modules.audit.models import AuditEventType


class AuditEventOut(BaseModel):
    """One security event."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f",
                    "created_at": "2026-12-21T15:04:05Z",
                    "type": "MEMBER_UPDATED",
                    "actor_id": "0193b5c4-7e2a-7c3d-9f10-000000000002",
                    "subject_user_id": "0193b5c4-7e2a-7c3d-9f10-000000000003",
                    "ip": "100.64.0.7",
                    "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)",
                    "details": {"role": {"from": "CHILD", "to": "ADULT"}},
                }
            ]
        },
    )

    id: uuid.UUID
    created_at: datetime
    type: AuditEventType = Field(
        description="What happened. Clients must tolerate types added later."
    )
    actor_id: uuid.UUID | None = Field(
        default=None,
        description="Who did it. Null when done from the server's command line.",
    )
    subject_user_id: uuid.UUID | None = Field(
        default=None, description="The member it happened to."
    )
    ip: str | None = Field(default=None, description="Address the request came from.")
    user_agent: str | None = Field(default=None, description="Browser or app that made it.")
    details: dict[str, Any] = Field(
        default_factory=dict,
        description='Extra facts per type, e.g. `{"reason": "WRONG_PASSWORD"}` for '
        '`LOGIN_FAILED` or `{"role": {"from": "CHILD", "to": "ADULT"}}` for '
        "`MEMBER_UPDATED`. Never contains passwords or tokens.",
        examples=[{"reason": "WRONG_PASSWORD"}],
    )
