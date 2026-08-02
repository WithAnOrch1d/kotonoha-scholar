from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables or a local .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="KOTONOHA_",
        extra="ignore",
    )

    app_name: str = "Kotonoha Scholar API"
    environment: Literal["development", "test", "production"] = "development"
    api_prefix: str = "/api/v1"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    database_url: str = "sqlite:///./data/kotonoha.db"
    artifact_root: Path = Path("data/artifacts")
    workflow_checkpoint_path: Path = Path("data/workflow-checkpoints.sqlite3")
    assistant_checkpoint_path: Path = Path("data/assistant-checkpoints.sqlite3")
    workflow_signing_key_path: Path = Path("data/workflow-signing.key")
    workflow_max_reflections: int = Field(default=2, ge=0, le=5)
    local_user_id: UUID = UUID("00000000-0000-0000-0000-000000000001")
    local_user_display_name: str = "本地研究者"
    upload_max_bytes: int = Field(default=64 * 1024 * 1024, ge=1)
    job_worker_enabled: bool = True
    job_poll_interval_seconds: float = Field(default=0.5, gt=0)
    job_lease_seconds: int = Field(default=300, ge=10)
    parse_timeout_seconds: int = Field(default=240, ge=10)
    parse_memory_limit_bytes: int = Field(default=2 * 1024 * 1024 * 1024, ge=256 * 1024 * 1024)
    parse_swap_limit_bytes: int = Field(default=512 * 1024 * 1024, ge=0)
    parse_output_limit_bytes: int = Field(default=64 * 1024 * 1024, ge=1024 * 1024)
    parse_task_limit: int = Field(default=64, ge=8)
    retrieval_index_version: str = "chapter-trigram-v1"
    retrieval_embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    retrieval_model_cache: Path = Path("data/models/fastembed")
    retrieval_embedding_threads: int = Field(default=2, ge=1, le=8)
    retrieval_chunk_max_chars: int = Field(default=900, ge=200, le=4000)
    retrieval_chunk_overlap_chars: int = Field(default=120, ge=0, le=1000)
    retrieval_candidate_limit: int = Field(default=2000, ge=5, le=100_000)
    retrieval_max_query_chars: int = Field(default=2000, ge=32, le=20_000)
    zotero_local_base_url: str = "http://127.0.0.1:23119/api"
    zotero_sync_max_items: int = Field(default=5000, ge=1, le=100_000)
    research_request_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    research_connect_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    research_search_max_results: int = Field(default=50, ge=1, le=200)
    research_download_max_bytes: int = Field(default=64 * 1024 * 1024, ge=1024)
    research_download_max_redirects: int = Field(default=3, ge=0, le=10)
    openalex_api_key: SecretStr | None = None
    crossref_mailto: str | None = None
    brave_search_api_key: SecretStr | None = None
    unpaywall_email: str | None = None
    model_max_materials: int = Field(default=20, ge=1, le=100)
    model_max_payload_bytes: int = Field(default=256 * 1024, ge=4096, le=2 * 1024 * 1024)
    model_default_max_output_tokens: int = Field(default=2000, ge=64, le=32_000)
    model_default_max_total_tokens: int = Field(default=24_000, ge=128, le=1_000_000)
    model_default_max_cost_microusd: int = Field(default=500_000, ge=1)
    model_request_timeout_seconds: float = Field(default=90.0, gt=0, le=600)
    model_connect_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    model_max_attempts: int = Field(default=3, ge=1, le=6)
    model_retry_base_seconds: float = Field(default=0.5, ge=0, le=10)
    model_retry_max_seconds: float = Field(default=8.0, ge=0, le=60)
    model_retry_max_elapsed_seconds: float = Field(default=30.0, ge=0, le=300)
    model_requests_per_minute: int = Field(default=30, ge=1, le=10_000)
    model_max_concurrency: int = Field(default=1, ge=1, le=32)
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_default_model: str = "gpt-5.6-sol"
    openai_reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] = (
        "low"
    )
    openai_input_usd_per_million: Decimal = Decimal("5.00")
    openai_cached_input_usd_per_million: Decimal = Decimal("0.50")
    openai_cache_write_usd_per_million: Decimal = Decimal("6.25")
    openai_output_usd_per_million: Decimal = Decimal("30.00")
    deepseek_api_key: SecretStr | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_default_model: str = "deepseek-v4-pro"
    deepseek_thinking_enabled: bool = False
    deepseek_input_usd_per_million: Decimal = Decimal("0.435")
    deepseek_cached_input_usd_per_million: Decimal = Decimal("0.003625")
    deepseek_output_usd_per_million: Decimal = Decimal("0.87")

    @property
    def allowed_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
