"""Request and response bodies for sessions, plus the authenticated-caller context."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from homelab_api.modules.users.schemas import Role, Username


class LoginIn(BaseModel):
    """Credentials for signing in."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"username": "mama", "password": "correct horse battery"}]},
    )

    username: Username
    # No minimum length here: login only checks the password, it doesn't set one.
    password: str = Field(min_length=1, max_length=128, examples=["correct horse battery"])


class TokenOut(BaseModel):
    """A new session's bearer token. The token is shown only once; store it securely."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "access_token": "q3Jx2l0rVv8bN1m4PZ7yK9s6TcA5dE0fGhIjKlMnOpQ",
                    "token_type": "Bearer",
                    "expires_at": "2027-01-09T15:04:05Z",
                    "session_id": "0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f",
                    "must_change_password": False,
                }
            ]
        }
    )

    access_token: str = Field(
        description="Send as `Authorization: Bearer <access_token>` on every request."
    )
    token_type: Literal["Bearer"] = "Bearer"
    expires_at: datetime = Field(
        description="When the session ends if unused. Each use extends it (sliding "
        "expiry), up to a maximum age after sign-in."
    )
    session_id: uuid.UUID = Field(description="ID of this session, for `DELETE /sessions/{id}`.")
    must_change_password: bool = Field(
        default=False,
        description="True after an ADMIN reset the password: until the user sets a new one "
        "with `POST /users/me:change-password`, other requests return "
        "`403 PASSWORD_CHANGE_REQUIRED`.",
    )


class SessionOut(BaseModel):
    """A device the user is signed in on."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "0193b5c4-7e2a-7c3d-9f10-2b4c6d8e0a1f",
                    "created_at": "2026-12-10T15:04:05Z",
                    "last_used_at": "2026-12-10T18:30:00Z",
                    "expires_at": "2027-01-09T18:30:00Z",
                    "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)",
                    "current": True,
                }
            ]
        },
    )

    id: uuid.UUID
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    user_agent: str | None = Field(
        default=None, description="Browser or app that signed in, to tell devices apart."
    )
    current: bool = Field(default=False, description="True for the session making this request.")


class AuthContext(BaseModel):
    """Who is calling: what services receive as ``caller`` (CODE-03).

    Also the value cached in Redis for each session, so it holds only what's needed to
    authorize a request and to slide the session's expiry.
    """

    model_config = ConfigDict(frozen=True)

    session_id: uuid.UUID
    user_id: uuid.UUID
    family_id: uuid.UUID
    role: Role
    session_created_at: datetime
    expires_at: datetime
    # Defaults to False so entries cached before this field existed still parse.
    must_change_password: bool = False
