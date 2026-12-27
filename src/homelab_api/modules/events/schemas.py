"""What travels through Redis, and what the browser receives (BODY-03)."""

import uuid

from pydantic import BaseModel, ConfigDict, Field


class EventOut(BaseModel):
    """The ``data`` of a ``change`` message: which resource to load again."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f",
                    "type": "shopping_item.checked",
                    "resource_type": "shopping_lists",
                    "resource_id": "0193b5c4-7e2a-7c3d-9f10-000000000010",
                }
            ]
        },
    )

    id: uuid.UUID = Field(description="The event's ID. The same event may arrive twice.")
    type: str = Field(description="What happened, as `<resource>.<action>`. New types may appear.")
    resource_type: str = Field(description="The kind of resource to load again.")
    resource_id: uuid.UUID = Field(description="The resource to load again.")


class EventMessage(EventOut):
    """The Redis message: the event plus who may receive it."""

    family_id: uuid.UUID
    permission: str
    audience: list[uuid.UUID] | None
