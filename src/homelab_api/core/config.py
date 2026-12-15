"""Settings loaded from environment variables (CODE-06, SEC-05)."""

from functools import lru_cache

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


@lru_cache
def get_settings() -> Settings:
    """Return the settings, read once per process."""
    return Settings()
