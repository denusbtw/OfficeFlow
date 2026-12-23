from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OFFICEFLOW_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://officeflow:officeflow@localhost:5432/officeflow"
    # Connections per process: pool_size kept open plus max_overflow on demand.
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=30, ge=0, le=200)
    environment: str = "development"
    # Observability (ADR-0019): JSON logs by default; "text" for local reading.
    log_format: str = Field(default="json", pattern="^(json|text)$")
    log_level: str = "INFO"
    # Bearer token for GET /metrics. Empty: no token (keep /metrics off the ingress).
    metrics_token: SecretStr | None = None
    # Worker exposes its own /metrics on this port (0 disables).
    worker_metrics_port: int = Field(default=9101, ge=0, le=65535)

    session_cookie_name: str = "of_session"
    csrf_cookie_name: str = "of_csrf"
    # Secure cookies must be on everywhere except plain-HTTP local development.
    cookie_secure: bool = True
    session_idle_timeout_minutes: int = Field(default=12 * 60, ge=5)
    session_absolute_timeout_hours: int = Field(default=7 * 24, ge=1)

    login_max_failures: int = Field(default=5, ge=1)
    login_lockout_minutes: int = Field(default=15, ge=1)
    # Per-IP sliding-window limit on auth endpoints (/auth/login, /auth/signup,
    # /invitations/accept). 0 disables (useful for test suites).
    auth_rate_limit_per_minute: int = Field(default=60, ge=0)
    # Comma-separated Python module paths for dynamic plugin discovery.
    extra_modules: str = ""
    # Reverse proxies in front of the API that append to X-Forwarded-For (the bundled
    # nginx is one). 0 when clients connect directly.
    trusted_proxy_hops: int = Field(default=1, ge=0, le=5)

    invitation_ttl_hours: int = Field(default=7 * 24, ge=1)
    password_reset_ttl_minutes: int = Field(default=30, ge=5, le=24 * 60)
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
    # Operator-trusted internal receivers, "host:port" comma-separated (e.g.
    # "n8n:5678"): http and private addresses allowed for exactly these.
    webhook_internal_targets: str = ""

    # API tokens (ADR-0011): requests per token per minute, shared by all replicas.
    api_token_rate_limit_per_minute: int = Field(default=120, ge=1)

    # Telegram (ADR-0015). off: no bot. mock: everything runs except the network
    # call to Telegram (messages are recorded as sent). live: real Bot API.
    telegram_mode: Literal["off", "mock", "live"] = "off"
    telegram_bot_token: SecretStr | None = Field(default=None, repr=False)
    # Echoed by Telegram in X-Telegram-Bot-Api-Secret-Token (setWebhook secret_token).
    telegram_webhook_secret: SecretStr | None = Field(default=None, repr=False)
    telegram_bot_username: str | None = None
    telegram_mini_app_url: str | None = None
    telegram_init_data_max_age_seconds: int = Field(default=300, ge=30, le=86_400)
    telegram_multi_profile_enabled: bool = False
    telegram_link_code_ttl_minutes: int = Field(default=10, ge=1, le=60)

    # E-mail (ADR-0016). off: nothing is queued. console: queued and logged
    # (recipient and subject only), never sent; development only. smtp: sent.
    email_mode: Literal["off", "console", "smtp"] = "off"
    email_from: str = "OfficeFlow <no-reply@officeflow.local>"
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = Field(default=None, repr=False)
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    # Base URL of the web app, used for links in e-mails.
    public_web_url: str = "http://localhost:5173"

    # Keyring for stored secrets (ADR-0012): "<kid>:<base64 32 bytes>,...", first
    # one encrypts. Required outside development.
    secrets_keys: str | None = Field(default=None, repr=False)

    @property
    def _development(self) -> bool:
        return self.environment in ("development", "test")

    @model_validator(mode="after")
    def _check_secrets(self):
        from app.core.crypto import parse_keyring

        if self.secrets_keys:
            parse_keyring(self.secrets_keys)  # fail fast on a malformed keyring
        elif not self._development:
            raise ValueError("OFFICEFLOW_SECRETS_KEYS is required outside development")
        if not self._development:
            if self.webhook_allow_http or self.webhook_allow_private_networks:
                raise ValueError("webhook_allow_* switches are for development only")
            if not self.cookie_secure:
                raise ValueError("OFFICEFLOW_COOKIE_SECURE=false is for development only")
        return self

    @model_validator(mode="after")
    def _check_telegram(self):
        if self.telegram_mode != "off":
            if not (
                self.telegram_bot_token
                and self.telegram_webhook_secret
                and self.telegram_bot_username
            ):
                raise ValueError("telegram_mode needs bot token, webhook secret and bot username")
            if len(self.telegram_webhook_secret.get_secret_value()) < 32:
                raise ValueError("telegram_webhook_secret must be at least 32 characters")
            if self.telegram_mode == "mock" and not self._development:
                raise ValueError("telegram_mode=mock is for development only")
        if self.telegram_mini_app_url and not self.telegram_mini_app_url.startswith("https://"):
            raise ValueError("telegram_mini_app_url must be https (Telegram requirement)")
        return self

    @model_validator(mode="after")
    def _check_email(self):
        if self.email_mode == "smtp" and not self.smtp_host:
            raise ValueError("email_mode=smtp needs smtp_host")
        if not self._development:
            if self.email_mode == "console":
                raise ValueError("email_mode=console is for development only")
            if self.email_mode == "smtp" and self.smtp_security == "none" and self.smtp_password:
                raise ValueError("SMTP credentials over an unencrypted connection")
        return self

    def internal_webhook_targets(self) -> set[str]:
        return {t.strip().lower() for t in self.webhook_internal_targets.split(",") if t.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
