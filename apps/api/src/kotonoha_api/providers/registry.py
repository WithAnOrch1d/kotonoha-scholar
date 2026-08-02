from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

import httpx

from kotonoha_api.config import Settings
from kotonoha_api.domain.enums import ModelProvider
from kotonoha_api.providers.contracts import ModelProviderClient
from kotonoha_api.providers.deepseek import DeepSeekChatProvider
from kotonoha_api.providers.http import ProviderRateLimiter, RetryingJsonClient, RetryPolicy
from kotonoha_api.providers.openai import OpenAIResponsesProvider
from kotonoha_api.providers.pricing import ModelPrice


class ProviderRegistry:
    def __init__(
        self,
        clients: Mapping[ModelProvider, ModelProviderClient],
        prices: Mapping[ModelProvider, ModelPrice] | None = None,
    ) -> None:
        self._clients = dict(clients)
        self._prices = dict(prices or {})

    @classmethod
    def from_settings(cls, settings: Settings) -> ProviderRegistry:
        policy = RetryPolicy(
            max_attempts=settings.model_max_attempts,
            base_seconds=settings.model_retry_base_seconds,
            max_seconds=settings.model_retry_max_seconds,
            max_elapsed_seconds=settings.model_retry_max_elapsed_seconds,
        )

        def http_client(base_url: str) -> RetryingJsonClient:
            timeout = httpx.Timeout(
                connect=settings.model_connect_timeout_seconds,
                read=settings.model_request_timeout_seconds,
                write=settings.model_request_timeout_seconds,
                pool=settings.model_connect_timeout_seconds,
            )
            return RetryingJsonClient(
                httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout),
                retry_policy=policy,
                rate_limiter=ProviderRateLimiter(
                    requests_per_minute=settings.model_requests_per_minute,
                    max_concurrency=settings.model_max_concurrency,
                ),
            )

        openai_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        deepseek_key = (
            settings.deepseek_api_key.get_secret_value() if settings.deepseek_api_key else None
        )
        clients: dict[ModelProvider, ModelProviderClient] = {
            ModelProvider.OPENAI: OpenAIResponsesProvider(
                api_key=openai_key,
                http=http_client(settings.openai_base_url),
            ),
            ModelProvider.DEEPSEEK: DeepSeekChatProvider(
                api_key=deepseek_key,
                http=http_client(settings.deepseek_base_url),
            ),
        }
        prices = {
            ModelProvider.OPENAI: ModelPrice(
                input_usd_per_million=settings.openai_input_usd_per_million,
                cached_input_usd_per_million=settings.openai_cached_input_usd_per_million,
                cache_write_usd_per_million=settings.openai_cache_write_usd_per_million,
                output_usd_per_million=settings.openai_output_usd_per_million,
                snapshot_date="2026-08-01",
                source_url="https://developers.openai.com/api/docs/pricing",
            ),
            ModelProvider.DEEPSEEK: ModelPrice(
                input_usd_per_million=settings.deepseek_input_usd_per_million,
                cached_input_usd_per_million=settings.deepseek_cached_input_usd_per_million,
                cache_write_usd_per_million=Decimal("0"),
                output_usd_per_million=settings.deepseek_output_usd_per_million,
                snapshot_date="2026-08-01",
                source_url="https://api-docs.deepseek.com/quick_start/pricing/",
            ),
        }
        return cls(clients, prices)

    def get(self, provider: ModelProvider) -> ModelProviderClient:
        return self._clients[provider]

    def price(self, provider: ModelProvider) -> ModelPrice | None:
        return self._prices.get(provider)

    def close(self) -> None:
        for client in self._clients.values():
            client.close()
