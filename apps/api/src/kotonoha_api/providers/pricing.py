from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

from kotonoha_api.providers.contracts import TokenUsage


@dataclass(frozen=True, slots=True)
class ModelPrice:
    input_usd_per_million: Decimal
    cached_input_usd_per_million: Decimal
    cache_write_usd_per_million: Decimal
    output_usd_per_million: Decimal
    snapshot_date: str
    source_url: str

    def estimate_microusd(self, usage: TokenUsage) -> int:
        regular_input = max(
            0,
            usage.input_tokens - usage.cached_input_tokens - usage.cache_write_input_tokens,
        )
        value = (
            Decimal(regular_input) * self.input_usd_per_million
            + Decimal(usage.cached_input_tokens) * self.cached_input_usd_per_million
            + Decimal(usage.cache_write_input_tokens) * self.cache_write_usd_per_million
            + Decimal(usage.output_tokens) * self.output_usd_per_million
        )
        return int(value.quantize(Decimal("1"), rounding=ROUND_CEILING))

    def estimate_limit_microusd(self, *, input_tokens: int, output_tokens: int) -> int:
        usage = TokenUsage(
            input_tokens=input_tokens,
            cached_input_tokens=0,
            cache_write_input_tokens=0,
            output_tokens=output_tokens,
            reasoning_tokens=0,
            total_tokens=input_tokens + output_tokens,
        )
        return self.estimate_microusd(usage)
