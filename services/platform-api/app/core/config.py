from functools import lru_cache

from pydantic import Field, model_validator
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

    # Background jobs (ADR-0009).
    scheduler_enabled: bool = True
    outbox_retention_days: int = Field(default=30, ge=1)
    job_batch_size: int = Field(default=500, ge=1, le=10_000)
    # External-calendar resources are pulled at most this often (ADR-0014).
    calendar_pull_interval_seconds: int = Field(default=50, ge=10, le=86_400)
    # Retention of expired/revoked login sessions and of idempotency records.
    session_retention_days: int = Field(default=7, ge=1)
    idempotency_ttl_hours: int = Field(default=24, ge=1)

    # Outbound webhooks (ADR-0010). The two allow_* switches exist for local
    # development against http://localhost receivers; never enable in production.
    webhook_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    webhook_allow_http: bool = False
    webhook_allow_private_networks: bool = False

    # API tokens (ADR-0011): requests per token per minute, shared by all replicas.
    api_token_rate_limit_per_minute: int = Field(default=120, ge=1)

    # Keyring for stored secrets (ADR-0012): "<kid>:<base64 32 bytes>,...", first
    # one encrypts. Required outside development.
    secrets_keys: str | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def _check_secrets(self):
        from app.core.crypto import parse_keyring

        if self.secrets_keys:
            parse_keyring(self.secrets_keys)  # fail fast on a malformed keyring
        elif self.environment not in ("development", "test"):
            raise ValueError("OFFICEFLOW_SECRETS_KEYS is required outside development")
        if self.environment not in ("development", "test") and (
                self.webhook_allow_http or self.webhook_allow_private_networks):
            raise ValueError("webhook_allow_* switches are for development only")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
