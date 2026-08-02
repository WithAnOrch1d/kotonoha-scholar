from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from kotonoha_api.domain.enums import ModelProvider
from kotonoha_api.providers.contracts import (
    ProviderError,
    ProviderRefusal,
    ProviderRequest,
    ProviderResponse,
    ResearchAssistanceResult,
    TokenUsage,
)
from kotonoha_api.providers.http import RetryingJsonClient


class DeepSeekChatProvider:
    provider = ModelProvider.DEEPSEEK

    def __init__(self, *, api_key: str | None, http: RetryingJsonClient) -> None:
        self.api_key = api_key
        self.http = http

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def generate(self, request: ProviderRequest) -> ProviderResponse:
        if not self.api_key:
            raise ProviderError(
                category="configuration",
                code="provider_not_configured",
                safe_message="provider API key is not configured",
                retryable=False,
            )
        schema_json = json.dumps(request.output_schema, ensure_ascii=False, separators=(",", ":"))
        body: dict[str, Any] = {
            "model": request.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"{request.system_prompt}\nReturn JSON matching this schema exactly: "
                        f"{schema_json}"
                    ),
                },
                {"role": "user", "content": request.user_payload_json},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": request.max_output_tokens,
            "thinking": {"type": "enabled" if request.thinking_enabled else "disabled"},
        }
        response = self.http.post(
            "chat/completions",
            headers={
                "authorization": f"Bearer {self.api_key}",
                "content-type": "application/json",
            },
            payload=body,
        )
        data = response.data
        provider_request_id = _string_or_none(data.get("id")) or response.request_id
        usage = _usage(data)
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(choice, dict):
            raise _protocol_error(
                "missing_choice",
                response.attempts,
                usage,
                provider_request_id,
                response.elapsed_ms,
            )
        finish_reason = choice.get("finish_reason")
        if finish_reason == "content_filter":
            raise ProviderRefusal(
                safe_message="provider refused this request",
                provider_request_id=provider_request_id,
                attempts=response.attempts,
                latency_ms=response.elapsed_ms,
                usage=usage,
            )
        if finish_reason == "length":
            raise _protocol_error(
                "incomplete_response",
                response.attempts,
                usage,
                provider_request_id,
                response.elapsed_ms,
            )
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content:
            raise _protocol_error(
                "missing_structured_output",
                response.attempts,
                usage,
                provider_request_id,
                response.elapsed_ms,
            )
        try:
            result = ResearchAssistanceResult.model_validate(json.loads(content))
        except (ValueError, ValidationError):
            raise ProviderError(
                category="validation",
                code="invalid_structured_output",
                safe_message="provider output failed local schema validation",
                retryable=False,
                attempts=response.attempts,
                usage=usage,
                provider_request_id=provider_request_id,
                latency_ms=response.elapsed_ms,
            ) from None
        return ProviderResponse(
            result=result,
            usage=usage,
            provider_request_id=provider_request_id,
            latency_ms=response.elapsed_ms,
            attempts=response.attempts,
        )

    def close(self) -> None:
        self.http.close()


def _protocol_error(
    code: str,
    attempts: list[Any],
    usage: TokenUsage,
    provider_request_id: str | None,
    latency_ms: float,
) -> ProviderError:
    return ProviderError(
        category="protocol",
        code=code,
        safe_message="provider returned an invalid response",
        retryable=False,
        attempts=attempts,
        usage=usage,
        provider_request_id=provider_request_id,
        latency_ms=latency_ms,
    )


def _nonnegative_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _string_or_none(value: object) -> str | None:
    return value[:255] if isinstance(value, str) and value else None


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _usage(data: dict[str, Any]) -> TokenUsage:
    usage_data = _dict(data.get("usage"))
    completion_details = _dict(usage_data.get("completion_tokens_details"))
    input_tokens = _nonnegative_int(usage_data.get("prompt_tokens"))
    output_tokens = _nonnegative_int(usage_data.get("completion_tokens"))
    return TokenUsage(
        input_tokens=input_tokens,
        cached_input_tokens=_nonnegative_int(usage_data.get("prompt_cache_hit_tokens")),
        cache_write_input_tokens=0,
        output_tokens=output_tokens,
        reasoning_tokens=_nonnegative_int(completion_details.get("reasoning_tokens")),
        total_tokens=_nonnegative_int(usage_data.get("total_tokens"))
        or input_tokens + output_tokens,
    )
