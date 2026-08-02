from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from kotonoha_api.domain.enums import EvidenceStatementType, ModelAttemptStatus, ModelProvider


class ResearchClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1, max_length=6000)
    classification: EvidenceStatementType
    evidence_chunk_ids: list[UUID] = Field(max_length=50)
    confidence: Literal["high", "medium", "low"]
    limitations: str = Field(max_length=3000)


class ResearchAssistanceResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1, max_length=20_000)
    claims: list[ResearchClaim] = Field(min_length=1, max_length=100)
    questions_for_user: list[str] = Field(max_length=20)


RESEARCH_OUTPUT_SCHEMA: dict[str, Any] = ResearchAssistanceResult.model_json_schema(
    mode="validation"
)


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    provider: ModelProvider
    model: str
    system_prompt: str
    user_payload_json: str
    output_schema: dict[str, Any]
    max_output_tokens: int
    reasoning_effort: str | None = None
    thinking_enabled: bool = False


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int
    cached_input_tokens: int
    cache_write_input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    total_tokens: int


@dataclass(frozen=True, slots=True)
class ProviderAttempt:
    number: int
    status: ModelAttemptStatus
    latency_ms: float
    retry_delay_ms: int = 0
    http_status: int | None = None
    provider_request_id: str | None = None
    error_category: str | None = None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    result: ResearchAssistanceResult
    usage: TokenUsage
    provider_request_id: str | None
    latency_ms: float
    attempts: list[ProviderAttempt] = field(default_factory=list)


class ProviderError(Exception):
    def __init__(
        self,
        *,
        category: str,
        code: str,
        safe_message: str,
        retryable: bool,
        http_status: int | None = None,
        attempts: list[ProviderAttempt] | None = None,
        usage: TokenUsage | None = None,
        provider_request_id: str | None = None,
        latency_ms: float | None = None,
    ) -> None:
        super().__init__(safe_message)
        self.category = category
        self.code = code
        self.safe_message = safe_message
        self.retryable = retryable
        self.http_status = http_status
        self.attempts = list(attempts or [])
        self.usage = usage
        self.provider_request_id = provider_request_id
        self.latency_ms = latency_ms


class ProviderRefusal(Exception):
    def __init__(
        self,
        *,
        safe_message: str,
        provider_request_id: str | None,
        attempts: list[ProviderAttempt],
        latency_ms: float,
        usage: TokenUsage | None = None,
    ) -> None:
        super().__init__(safe_message)
        self.safe_message = safe_message
        self.provider_request_id = provider_request_id
        self.attempts = attempts
        self.latency_ms = latency_ms
        self.usage = usage


class ModelProviderClient(Protocol):
    @property
    def provider(self) -> ModelProvider: ...

    @property
    def configured(self) -> bool: ...

    def generate(self, request: ProviderRequest) -> ProviderResponse: ...

    def close(self) -> None: ...
