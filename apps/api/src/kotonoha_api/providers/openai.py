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


class OpenAIResponsesProvider:
    provider = ModelProvider.OPENAI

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
        body: dict[str, Any] = {
            "model": request.model,
            "instructions": request.system_prompt,
            "input": [
                {
                    "role": "user",
                    "content": [{"type": "input_text", "text": request.user_payload_json}],
                }
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "research_assistance",
                    "schema": request.output_schema,
                    "strict": True,
                }
            },
            "max_output_tokens": request.max_output_tokens,
            "store": False,
        }
        if request.reasoning_effort:
            body["reasoning"] = {"effort": request.reasoning_effort}
        response = self.http.post(
            "responses",
            headers={
                "authorization": f"Bearer {self.api_key}",
                "content-type": "application/json",
            },
            payload=body,
        )
        data = response.data
        provider_request_id = _string_or_none(data.get("id")) or response.request_id
        usage = _usage(data)
        if data.get("status") == "incomplete":
            raise ProviderError(
                category="protocol",
                code="incomplete_response",
                safe_message="provider response was incomplete",
                retryable=False,
                attempts=response.attempts,
                usage=usage,
                provider_request_id=provider_request_id,
                latency_ms=response.elapsed_ms,
            )
        text_parts: list[str] = []
        for item in data.get("output", []):
            if not isinstance(item, dict):
                continue
            for content in item.get("content", []):
                if not isinstance(content, dict):
                    continue
                if content.get("type") == "refusal":
                    raise ProviderRefusal(
                        safe_message="provider refused this request",
                        provider_request_id=provider_request_id,
                        attempts=response.attempts,
                        latency_ms=response.elapsed_ms,
                        usage=usage,
                    )
                if content.get("type") == "output_text" and isinstance(content.get("text"), str):
                    text_parts.append(content["text"])
        if not text_parts and isinstance(data.get("output_text"), str):
            text_parts.append(data["output_text"])
        result = _validate_output(
            "".join(text_parts),
            attempts=response.attempts,
            usage=usage,
            provider_request_id=provider_request_id,
            latency_ms=response.elapsed_ms,
        )
        return ProviderResponse(
            result=result,
            usage=usage,
            provider_request_id=provider_request_id,
            latency_ms=response.elapsed_ms,
            attempts=response.attempts,
        )

    def close(self) -> None:
        self.http.close()


def _validate_output(
    text: str,
    *,
    attempts: list[Any],
    usage: TokenUsage,
    provider_request_id: str | None,
    latency_ms: float,
) -> ResearchAssistanceResult:
    if not text:
        raise ProviderError(
            category="protocol",
            code="missing_structured_output",
            safe_message="provider returned no structured output",
            retryable=False,
            attempts=attempts,
            usage=usage,
            provider_request_id=provider_request_id,
            latency_ms=latency_ms,
        )
    try:
        return ResearchAssistanceResult.model_validate(json.loads(text))
    except (ValueError, ValidationError):
        raise ProviderError(
            category="validation",
            code="invalid_structured_output",
            safe_message="provider output failed local schema validation",
            retryable=False,
            attempts=attempts,
            usage=usage,
            provider_request_id=provider_request_id,
            latency_ms=latency_ms,
        ) from None


def _nonnegative_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _string_or_none(value: object) -> str | None:
    return value[:255] if isinstance(value, str) and value else None


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _usage(data: dict[str, Any]) -> TokenUsage:
    usage_data = _dict(data.get("usage"))
    input_details = _dict(usage_data.get("input_tokens_details"))
    output_details = _dict(usage_data.get("output_tokens_details"))
    input_tokens = _nonnegative_int(usage_data.get("input_tokens"))
    output_tokens = _nonnegative_int(usage_data.get("output_tokens"))
    return TokenUsage(
        input_tokens=input_tokens,
        cached_input_tokens=_nonnegative_int(input_details.get("cached_tokens")),
        cache_write_input_tokens=_nonnegative_int(
            input_details.get("cache_write_tokens") or usage_data.get("cache_write_tokens")
        ),
        output_tokens=output_tokens,
        reasoning_tokens=_nonnegative_int(output_details.get("reasoning_tokens")),
        total_tokens=_nonnegative_int(usage_data.get("total_tokens"))
        or input_tokens + output_tokens,
    )
