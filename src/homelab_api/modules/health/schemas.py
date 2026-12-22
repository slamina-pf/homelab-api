"""Response schema for the health check."""

from typing import Literal

from pydantic import BaseModel, Field


class HealthOut(BaseModel):
    """Health of the API and the services it depends on."""

    status: Literal["ok", "degraded"] = Field(
        description="`ok` when every dependency is reachable.", examples=["ok"]
    )
    version: str = Field(description="Running API version (SemVer).", examples=["0.2.0"])
    db: Literal["ok", "error"] = Field(description="PostgreSQL connectivity.", examples=["ok"])
    redis: Literal["ok", "error"] = Field(
        description="Redis connectivity (session cache and sign-in rate limits).",
        examples=["ok"],
    )
    storage: Literal["ok", "error"] = Field(
        description="Object store connectivity (uploaded files).", examples=["ok"]
    )
