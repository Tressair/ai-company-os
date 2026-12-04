"""Model prices in USD per 1 million tokens, used to compute and cap spend.

Sources (checked 2026-12-04):
- Anthropic: platform pricing table (Claude API reference).
- OpenAI: https://developers.openai.com/api/docs/pricing (standard tier, context up to 272K tokens).
Prices change: update this table when the providers change them. A model that is not in this
table cannot be called for real, so spend can never be untracked.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    cache_write: float  # Anthropic 5-minute cache write; OpenAI has no separate write price


PRICES: dict[str, Price] = {
    # Anthropic
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20, cache_write=5.00),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10, cache_write=2.50),
    "claude-haiku-5-5": Price(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
    # OpenAI
    "gpt-6.2-astra": Price(input=8.00, output=40.00, cache_read=0.40, cache_write=8.00),
    "gpt-6.2-sol": Price(input=2.00, output=10.00, cache_read=0.10, cache_write=2.00),
    "gpt-6.1-terra": Price(input=1.00, output=5.00, cache_read=0.05, cache_write=1.00),
    "gpt-6-luna": Price(input=0.10, output=0.50, cache_read=0.01, cache_write=0.10),
}


class UnknownModelPrice(KeyError):
    pass


def price_of(model: str) -> Price:
    try:
        return PRICES[model]
    except KeyError:
        raise UnknownModelPrice(f"no price known for model {model!r}; add it to app/pricing.py first") from None


def cost_usd(model: str, usage: dict) -> float:
    """usage keys: input_tokens (uncached), output_tokens, cache_read_tokens, cache_write_tokens."""
    p = price_of(model)
    total = (
        usage.get("input_tokens", 0) * p.input
        + usage.get("output_tokens", 0) * p.output
        + usage.get("cache_read_tokens", 0) * p.cache_read
        + usage.get("cache_write_tokens", 0) * p.cache_write
    )
    return round(total / 1_000_000, 6)
