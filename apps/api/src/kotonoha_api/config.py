from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field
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

    @property
    def allowed_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
