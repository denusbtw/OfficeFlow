from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OFFICEFLOW_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://officeflow:officeflow@localhost:5432/officeflow"
    environment: str = "development"

    session_cookie_name: str = "of_session"
    csrf_cookie_name: str = "of_csrf"
    # Secure cookies must be on everywhere except plain-HTTP local development.
    cookie_secure: bool = True
    session_idle_timeout_minutes: int = Field(default=12 * 60, ge=5)
    session_absolute_timeout_hours: int = Field(default=7 * 24, ge=1)

    login_max_failures: int = Field(default=5, ge=1)
    login_lockout_minutes: int = Field(default=15, ge=1)

    invitation_ttl_hours: int = Field(default=7 * 24, ge=1)
    max_request_body_bytes: int = Field(default=1_000_000, ge=1024)


@lru_cache
def get_settings() -> Settings:
    return Settings()
