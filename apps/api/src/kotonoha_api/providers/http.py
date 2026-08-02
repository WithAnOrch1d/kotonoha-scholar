from __future__ import annotations

import random
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from kotonoha_api.domain.enums import ModelAttemptStatus
from kotonoha_api.providers.contracts import ProviderAttempt, ProviderError

SAFE_CODE = re.compile(r"[^0-9A-Za-z._-]+")
KNOWN_PROVIDER_ERROR_CODES = {
    "authentication_error",
    "billing_hard_limit_reached",
    "context_length_exceeded",
    "insufficient_quota",
    "invalid_request_error",
    "model_not_found",
    "permission_error",
    "quota_exceeded",
    "rate_limit_exceeded",
    "server_error",
}
RETRYABLE_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
NON_RETRYABLE_QUOTA_CODES = {
    "billing_hard_limit_reached",
    "insufficient_quota",
    "quota_exceeded",
}


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int
    base_seconds: float
    max_seconds: float
    max_elapsed_seconds: float


@dataclass(frozen=True, slots=True)
class HttpJsonResponse:
    data: dict[str, Any]
    request_id: str | None
    elapsed_ms: float
    attempts: list[ProviderAttempt]


class ProviderRateLimiter:
    def __init__(
        self,
        *,
        requests_per_minute: int,
        max_concurrency: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.requests_per_minute = requests_per_minute
        self.clock = clock
        self.sleep = sleep
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()
        self._concurrency = threading.BoundedSemaphore(max_concurrency)

    @contextmanager
    def slot(self) -> Iterator[None]:
        self._concurrency.acquire()
        try:
            while True:
                delay = self._reserve_or_delay()
                if delay <= 0:
                    break
                self.sleep(delay)
            yield
        finally:
            self._concurrency.release()

    def _reserve_or_delay(self) -> float:
        now = self.clock()
        with self._lock:
            while self._timestamps and now - self._timestamps[0] >= 60:
                self._timestamps.popleft()
            if len(self._timestamps) < self.requests_per_minute:
                self._timestamps.append(now)
                return 0
            return max(0, 60 - (now - self._timestamps[0]))


class RetryingJsonClient:
    def __init__(
        self,
        client: httpx.Client,
        *,
        retry_policy: RetryPolicy,
        rate_limiter: ProviderRateLimiter,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[float], float] | None = None,
    ) -> None:
        self.client = client
        self.retry_policy = retry_policy
        self.rate_limiter = rate_limiter
        self.clock = clock
        self.sleep = sleep
        self.jitter = jitter or (lambda value: random.uniform(value * 0.75, value * 1.25))

    def post(
        self,
        path: str,
        *,
        headers: Mapping[str, str],
        payload: dict[str, Any],
    ) -> HttpJsonResponse:
        attempts: list[ProviderAttempt] = []
        overall_started = self.clock()
        for number in range(1, self.retry_policy.max_attempts + 1):
            attempt_started = self.clock()
            try:
                with self.rate_limiter.slot():
                    response = self.client.post(path, headers=headers, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as transport_error:
                latency_ms = (self.clock() - attempt_started) * 1000
                category = (
                    "timeout" if isinstance(transport_error, httpx.TimeoutException) else "network"
                )
                provider_error = ProviderError(
                    category=category,
                    code=f"provider_{category}",
                    safe_message=f"provider {category} error",
                    retryable=True,
                )
                if self._can_retry(number=number, started=overall_started):
                    delay = self._retry_delay(
                        number=number,
                        retry_after=None,
                        started=overall_started,
                    )
                    attempts.append(
                        _attempt_from_error(
                            number=number,
                            latency_ms=latency_ms,
                            retry_delay_ms=round(delay * 1000),
                            error=provider_error,
                            retryable=True,
                        )
                    )
                    self.sleep(delay)
                    continue
                attempts.append(
                    _attempt_from_error(
                        number=number,
                        latency_ms=latency_ms,
                        retry_delay_ms=0,
                        error=provider_error,
                        retryable=False,
                    )
                )
                provider_error.attempts = attempts
                raise provider_error from None

            latency_ms = (self.clock() - attempt_started) * 1000
            request_id = _request_id(response.headers)
            if 200 <= response.status_code < 300:
                try:
                    body = response.json()
                except ValueError:
                    protocol_error = ProviderError(
                        category="protocol",
                        code="invalid_json_response",
                        safe_message="provider returned an invalid response",
                        retryable=False,
                        http_status=response.status_code,
                    )
                    attempts.append(
                        _attempt_from_error(
                            number=number,
                            latency_ms=latency_ms,
                            retry_delay_ms=0,
                            error=protocol_error,
                            retryable=False,
                            request_id=request_id,
                        )
                    )
                    protocol_error.attempts = attempts
                    raise protocol_error from None
                if not isinstance(body, dict):
                    protocol_error = ProviderError(
                        category="protocol",
                        code="invalid_json_shape",
                        safe_message="provider returned an invalid response",
                        retryable=False,
                        http_status=response.status_code,
                        attempts=attempts,
                    )
                    attempts.append(
                        _attempt_from_error(
                            number=number,
                            latency_ms=latency_ms,
                            retry_delay_ms=0,
                            error=protocol_error,
                            retryable=False,
                            request_id=request_id,
                        )
                    )
                    protocol_error.attempts = attempts
                    raise protocol_error
                attempts.append(
                    ProviderAttempt(
                        number=number,
                        status=ModelAttemptStatus.SUCCEEDED,
                        latency_ms=latency_ms,
                        http_status=response.status_code,
                        provider_request_id=request_id,
                    )
                )
                return HttpJsonResponse(
                    data=body,
                    request_id=request_id,
                    elapsed_ms=(self.clock() - overall_started) * 1000,
                    attempts=attempts,
                )

            http_error = _http_error(response)
            retryable = http_error.retryable and self._can_retry(
                number=number, started=overall_started
            )
            retry_after = _retry_after_seconds(response.headers.get("retry-after"))
            delay = (
                self._retry_delay(
                    number=number,
                    retry_after=retry_after,
                    started=overall_started,
                )
                if retryable
                else 0
            )
            attempts.append(
                _attempt_from_error(
                    number=number,
                    latency_ms=latency_ms,
                    retry_delay_ms=round(delay * 1000),
                    error=http_error,
                    retryable=retryable,
                    request_id=request_id,
                )
            )
            if retryable:
                self.sleep(delay)
                continue
            http_error.attempts = attempts
            raise http_error

        raise AssertionError("retry loop exited without a response")

    def close(self) -> None:
        self.client.close()

    def _can_retry(self, *, number: int, started: float) -> bool:
        if number >= self.retry_policy.max_attempts:
            return False
        return self.clock() - started < self.retry_policy.max_elapsed_seconds

    def _backoff_seconds(self, *, number: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, self.retry_policy.max_seconds)
        exponential = min(
            self.retry_policy.base_seconds * (2 ** (number - 1)),
            self.retry_policy.max_seconds,
        )
        return max(0, self.jitter(exponential))

    def _retry_delay(self, *, number: int, retry_after: float | None, started: float) -> float:
        remaining = max(0, self.retry_policy.max_elapsed_seconds - (self.clock() - started))
        return min(self._backoff_seconds(number=number, retry_after=retry_after), remaining)


def _request_id(headers: Mapping[str, str]) -> str | None:
    value = headers.get("x-request-id") or headers.get("request-id")
    return value[:255] if value else None


def _safe_code(value: object, default: str) -> str:
    normalized = SAFE_CODE.sub("_", str(value)).strip("_")[:120]
    return normalized if normalized.lower() in KNOWN_PROVIDER_ERROR_CODES else default


def _http_error(response: httpx.Response) -> ProviderError:
    status = response.status_code
    raw_code: object = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            item = body.get("error")
            if isinstance(item, dict):
                raw_code = item.get("code") or item.get("type") or ""
    except ValueError:
        pass
    default_code = f"http_{status}"
    code = _safe_code(raw_code, default_code)
    lowered = code.lower()
    quota_blocked = lowered in NON_RETRYABLE_QUOTA_CODES or "billing" in lowered
    retryable = status in RETRYABLE_STATUS_CODES and not quota_blocked
    if status == 401:
        category, safe_message = "authentication", "provider authentication failed"
    elif status == 403:
        category, safe_message = "authorization", "provider access was denied"
    elif status == 429 and quota_blocked:
        category, safe_message = "quota", "provider quota is unavailable"
    elif status == 429:
        category, safe_message = "rate_limit", "provider rate limit reached"
    elif status >= 500:
        category, safe_message = "availability", "provider is temporarily unavailable"
    else:
        category, safe_message = "request", "provider rejected the request"
    return ProviderError(
        category=category,
        code=code,
        safe_message=safe_message,
        retryable=retryable,
        http_status=status,
    )


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0, float(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            return max(0, (retry_at - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _attempt_from_error(
    *,
    number: int,
    latency_ms: float,
    retry_delay_ms: int,
    error: ProviderError,
    retryable: bool,
    request_id: str | None = None,
) -> ProviderAttempt:
    return ProviderAttempt(
        number=number,
        status=(
            ModelAttemptStatus.RETRYABLE_ERROR if retryable else ModelAttemptStatus.FINAL_ERROR
        ),
        latency_ms=latency_ms,
        retry_delay_ms=retry_delay_ms,
        http_status=error.http_status,
        provider_request_id=request_id,
        error_category=error.category,
        error_code=error.code,
    )
