"""Settings. LLM_* and EMBEDDING_* names follow the specification (section 17)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    # Observability (ADR-0019).
    log_format: Literal["json", "text"] = Field(default="json", validation_alias="AI_LOG_FORMAT")
    log_level: str = Field(default="INFO", validation_alias="AI_LOG_LEVEL")
    # Bearer token for GET /metrics; empty = none (keep /metrics off the ingress).
    metrics_token: SecretStr | None = Field(default=None, validation_alias="AI_METRICS_TOKEN")
    database_url: str = Field(
        default="postgresql+psycopg://postgres@localhost:5433/officeflow_ai",
        validation_alias="AI_DATABASE_URL",
    )
    # Platform API base, reached server-to-server. Never chosen by a model.
    platform_api_url: str = "http://localhost:8000/api/v1"
    platform_timeout: float = 15.0
    session_cookie_name: str = "of_session"
    # Dedicated internal Telegram read-only channel; absent means disabled.
    telegram_channel_secret: SecretStr | None = Field(
        default=None, validation_alias="AI_TELEGRAM_CHANNEL_SECRET", repr=False
    )

    # Generation model. "fake" is a deterministic TEST implementation, not an LLM.
    llm_provider: Literal["ollama", "openai_compatible", "fake"] = "ollama"
    llm_base_url: str = "http://localhost:11434"
    llm_model: str = "qwen3:4b-instruct"
    llm_api_key: str | None = None
    llm_timeout: float = 60.0
    llm_max_concurrent_requests: int = Field(default=1, ge=1, le=16)
    llm_max_queue_depth: int = Field(default=4, ge=0, le=64)
    llm_temperature: float = 0.0
    llm_num_ctx: int = Field(default=4096, ge=512, le=32768)
    llm_num_predict: int = Field(default=1024, ge=64, le=8192)

    # Embedding model, independent from the generation model.
    embedding_provider: Literal["ollama", "fake"] = "ollama"
    embedding_base_url: str = "http://localhost:11434"
    embedding_model: str = "mxbai-embed-large"
    embedding_dimension: int = Field(default=1024, ge=8, le=4096)

    # Knowledge limits.
    max_upload_bytes: int = 2 * 1024 * 1024
    max_pdf_pages: int = 200
    max_extracted_chars: int = 400_000
    chunk_size: int = 750
    chunk_overlap: int = 100
    chunking_version: str = "md-paragraph-v1"
    retrieval_top_k: int = 6
    retrieval_candidates: int = 30
    # Minimum cosine similarity for a chunk to count as evidence when it has no
    # full-text match. Below it the assistant abstains.
    min_vector_similarity: float = 0.35
    # Floor for real dense models, whose cosine scores start much higher than the
    # hashing test embedder's. Chosen for mxbai-embed-large; re-check for others.
    dense_min_vector_similarity: float = 0.58
    # Deleted documents are purged for good after this many days.
    knowledge_retention_days: int = Field(default=30, ge=0, le=3650)

    proposal_ttl_minutes: int = 30
    max_message_chars: int = 4000

    @model_validator(mode="after")
    def require_production_providers(self) -> "Settings":
        if (
            self.telegram_channel_secret is not None
            and len(self.telegram_channel_secret.get_secret_value().encode()) < 32
        ):
            raise ValueError("AI_TELEGRAM_CHANNEL_SECRET must be at least 32 bytes")
        if self.environment == "production" and "fake" in (
            self.llm_provider,
            self.embedding_provider,
        ):
            raise ValueError("Production requires real generation and embedding providers")
        return self

    @property
    def psycopg_conninfo(self) -> str:
        return self.database_url.replace("postgresql+psycopg://", "postgresql://", 1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
