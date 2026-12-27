"""Request and response bodies for users (BODY-03, BODY-04)."""

import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)

from homelab_api.core.text import NO_NUL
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


def _upper(value: object) -> object:
    return value.upper() if isinstance(value, str) else value


CalendarColor = Annotated[
    str,
    BeforeValidator(_upper),
    StringConstraints(pattern=r"^#[0-9A-F]{6}$"),
    Field(
        description="Colour of the member's events, `#RRGGBB` (lowercase is uppercased).",
        examples=["#4F7CAC"],
    ),
]


def _past_birth_date(value: date | None) -> date | None:
    if value is not None and not date(1900, 1, 1) <= value <= date.today():
        raise ValueError("Birth date must be between 1900-01-01 and today")
    return value


BirthDate = Annotated[
    date | None,
    AfterValidator(_past_birth_date),
    Field(
        description="For birthdays on the calendar and home page. `null` clears it.",
        examples=["2015-04-23"],
    ),
]


DisplayName = Annotated[
    str,
    Field(min_length=1, max_length=100, description="Name shown in the app.", examples=["Sofía"]),
    NO_NUL,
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
    calendar_color: CalendarColor = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
    )
    birth_date: BirthDate = None


class ProfileUpdate(BaseModel):
    """Fields members change on their own profile (JSON Merge Patch, HTTP-03).

    Send only the fields to change. `birth_date: null` clears it; the others can't be
    cleared, so `null` is rejected (422).
    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {"display_name": "Sofi", "calendar_color": "#C2185B", "birth_date": "2015-04-23"}
            ]
        },
    )

    display_name: DisplayName = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
    )
    calendar_color: CalendarColor = Field(
        default=None,  # type: ignore[assignment]
        json_schema_extra=_hide_default,
    )
    birth_date: BirthDate = None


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
                    "calendar_color": "#C2185B",
                    "birth_date": "2015-04-23",
                    "avatar_file_id": "0193b5c4-7e2a-7c3d-9f10-00000000a001",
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
    calendar_color: str = Field(description="Colour of the member's events, `#RRGGBB`.")
    birth_date: date | None = Field(default=None, description="Birthday, if set.")
    avatar_file_id: uuid.UUID | None = Field(
        default=None,
        description="Profile picture: download it from `GET /files/{avatar_file_id}/content` "
        "(512 px WebP). Null when there is none.",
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
                    "calendar_color": "#C2185B",
                    "birth_date": "2015-04-23",
                    "avatar_file_id": None,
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
