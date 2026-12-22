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


DisplayName = Annotated[
    str,
    Field(min_length=1, max_length=100, description="Name shown in the app.", examples=["Sofía"]),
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
                    "must_change_password": True,
                }
            ]
        },
    )

    username: Username
    display_name: DisplayName
    password: Password
    role: Role = Field(description="What the member may do.", examples=["ADULT"])
    must_change_password: bool = Field(
        default=False,
        description="Make the member choose their own password at first sign-in. Until "
        "they do, their requests return `403 PASSWORD_CHANGE_REQUIRED`.",
    )


def _hide_default(schema: dict) -> None:
    schema.pop("default", None)


class UserUpdate(BaseModel):
    """Fields an ADMIN may change on a member (JSON Merge Patch, HTTP-03).

    Send only the fields to change. Neither can be cleared, so `null` is rejected (422).
    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"display_name": "Sofía P.", "role": "ADULT"}]},
    )

    # Typed without None: an explicit null fails validation, while an absent field keeps
    # its (unvalidated) default and is dropped by model_dump(exclude_unset=True). The
    # default is hidden from the schema so it doesn't advertise null.
    display_name: DisplayName = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
    )
    role: Role = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
        description="New role. Changing it signs the member out everywhere, so their next "
        "sign-in gets the new permissions.",
        examples=["ADULT"],
    )


class ResetPasswordIn(BaseModel):
    """A temporary password an ADMIN sets for a member."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"new_password": "temporary password 1"}]},
    )

    new_password: Password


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
                    "must_change_password": False,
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
    must_change_password: bool = Field(
        description="True after an ADMIN reset the password, until the member sets their own."
    )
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
                    "must_change_password": False,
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
