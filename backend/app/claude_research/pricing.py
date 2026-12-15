"""Cost estimate for one Claude API call. ESTIMATE ONLY: list prices from the model table, no volume discounts, no taxes.

Prices are USD per 1M tokens (input, output). Cache reads cost 0.1x input; 5-minute cache writes cost 1.25x input.
Server-side web search is billed per search (WEB_SEARCH_USD_PER_1K in settings, default 10 USD per 1,000): web fetch has no
per-call fee, its page content is billed as ordinary input tokens. Verify against https://platform.claude.com/docs/en/about-claude/pricing.
"""
from __future__ import annotations

_FALLBACK: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-fable-5-1": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-5-5": (0.10, 0.50),  # prompts up to 100K tokens; beyond that the API charges more
    "claude-haiku-4-5": (1.0, 5.0),
}


def _load() -> tuple[dict[str, tuple[float, float]], float | None]:
    """Prices from config/model_prices.json (C6); the built-in table is the fallback when the file is missing."""
    import json
    from pathlib import Path
    try:
        d = json.loads((Path(__file__).resolve().parents[2] / "config" / "model_prices.json").read_text(encoding="utf-8"))
        return {k: (float(v[0]), float(v[1])) for k, v in d["models"].items()}, float(d.get("web_search_usd_each", 0.01))
    except Exception:  # noqa: BLE001
        return dict(_FALLBACK), None


PRICES, SEARCH_USD_EACH = _load()


def estimate_cost(model: str, input_tokens: int, output_tokens: int, cache_write_tokens: int = 0, cache_read_tokens: int = 0,
                  web_searches: int = 0, search_usd_per_1k: float = 10.0) -> float | None:
    """USD estimate, or None when the model is not in the price table (the sheet then leaves the cell empty rather than guess)."""
    price = PRICES.get(model)
    if price is None:
        return None
    p_in, p_out = price
    usd = (input_tokens * p_in + output_tokens * p_out + cache_write_tokens * p_in * 1.25 + cache_read_tokens * p_in * 0.10) / 1_000_000
    per_search = SEARCH_USD_EACH if SEARCH_USD_EACH is not None else search_usd_per_1k / 1000
    return round(usd + web_searches * per_search, 6)
