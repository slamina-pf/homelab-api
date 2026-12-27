"""Settings loaded from environment variables (CODE-06, SEC-05)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """App settings, read from environment variables (and .env in development)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "homelab-api"
    app_env: str = "development"
    log_level: str = "info"
    # Required, no default: a missing value must fail at startup, not fall back to a
    # guessable dev password (SEC-05).
    database_url: str
    redis_url: str
    # Every Redis key starts with this, so several apps (or test runs) can share one Redis.
    redis_key_prefix: str = "homelab:"

    # Sessions: sliding expiry, extended on use but never past the maximum age.
    session_ttl_days: int = Field(default=30, ge=1)
    session_max_age_days: int = Field(default=90, ge=1)
    # How long a session lookup stays cached in Redis. Revocation removes the entry at
    # once; this only matters if Redis is unreachable during a revocation, when a cached
    # entry can stay usable for at most this long (see modules/auth/cache.py).
    session_cache_seconds: int = Field(default=300, ge=1)

    # File storage: an S3-compatible object store (Garage in compose.yaml). Required, so a
    # missing value fails at startup (SEC-05).
    s3_endpoint_url: str
    s3_access_key_id: str
    s3_secret_access_key: str
    s3_region: str = "garage"
    s3_bucket: str = "homelab-files"
    s3_connect_timeout_seconds: float = Field(default=5, gt=0)
    s3_read_timeout_seconds: float = Field(default=30, gt=0)
    # Largest file any upload endpoint accepts, in bytes (25 MiB).
    max_upload_bytes: int = Field(default=25 * 1024 * 1024, ge=1)

    # Security events older than this are deleted by `homelab-api prune-audit`.
    audit_retention_days: int = Field(default=365, ge=1)

    # Events (live updates) older than this are deleted by `homelab-api prune-events`.
    event_retention_days: int = Field(default=30, ge=1)

    # Proxies (IPs or CIDRs, comma-separated) whose X-Forwarded-For is trusted, so rate
    # limits see real client IPs. "*" trusts everyone, which lets clients forge their IP.
    forwarded_allow_ips: str = "127.0.0.1"


@lru_cache
def get_settings() -> Settings:
    """Return the settings, read once per process."""
    return Settings()
