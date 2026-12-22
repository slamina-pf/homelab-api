"""Request and response bodies for users (BODY-03, BODY-04)."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)

from homelab_api.modules.users.models import Role

USERNAME_PATTERN = r"^[a-z0-9._-]{3,32}$"


def _normalise_username(value: object) -> object:
    # Runs before the pattern check, so "Sofia " is accepted and stored as "sofia".
    return value.strip().lower() if isinstance(value, str) else value


Username = Annotated[
    str,
    BeforeValidator(_normalise_username),
    StringConstraints(pattern=USERNAME_PATTERN),
    Field(
        description="3–32 characters: lowercase letters, digits, `.`, `_` or `-`. "
        "Uppercase input is lowercased.",
        examples=["sofia"],
    ),
]


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("Password must not be blank")
    return value


Password = Annotated[
    str,
    Field(
        min_length=8,
        max_length=128,
        description="8–128 characters.",
        examples=["correct horse battery"],
    ),
    AfterValidator(_not_blank),
]


class UserCreate(BaseModel):
    """A new family member. They join the creating ADMIN's family."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "username": "sofia",
                    "display_name": "Sofía",
                    "password": "correct horse battery",
                    "role": "CHILD",
                }
            ]
        },
    )

    username: Username
    display_name: str = Field(
        min_length=1, max_length=100, description="Name shown in the app.", examples=["Sofía"]
    )
    password: Password
    role: Role = Field(description="What the member may do.", examples=["ADULT"])


class ChangePasswordIn(BaseModel):
    """Change the signed-in user's own password."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {"current_password": "old password here", "new_password": "correct horse battery"}
            ]
        },
    )

    current_password: str = Field(
        min_length=1, max_length=128, description="The password in use now."
    )
    new_password: Password


class UserOut(BaseModel):
    """A family member, as other members see them. Never includes the password hash."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f",
                    "username": "sofia",
                    "display_name": "Sofía",
                    "role": "CHILD",
                    "family_id": "0193b5c4-7e2a-7c3d-9f10-000000000001",
                    "is_active": True,
                    "created_at": "2026-12-10T15:04:05Z",
                }
            ]
        },
    )

    id: uuid.UUID
    username: str
    display_name: str
    role: Role
    family_id: uuid.UUID
    is_active: bool
    created_at: datetime


class MeOut(UserOut):
    """The signed-in user, plus what their role allows."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f",
                    "username": "sofia",
                    "display_name": "Sofía",
                    "role": "CHILD",
                    "family_id": "0193b5c4-7e2a-7c3d-9f10-000000000001",
                    "is_active": True,
                    "created_at": "2026-12-10T15:04:05Z",
                    "permissions": [
                        "calendar.read",
                        "calendar.write",
                        "chores.complete",
                        "chores.read",
                        "shopping.read",
                        "shopping.write",
                    ],
                }
            ]
        },
    )

    permissions: list[str] = Field(
        description="Every `<module>.<action>` permission the caller's role grants, sorted. "
        "Clients use it to hide what the role can't do; the API still checks each request.",
        examples=[["calendar.read", "shopping.read"]],
    )
