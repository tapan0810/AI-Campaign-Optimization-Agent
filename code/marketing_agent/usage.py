from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, asdict
from typing import Any
import os


# Standard processing rates, USD per million tokens. Keep these configurable
# because provider pricing and processing tiers can change.
# Gemini Developer API free-tier token rates. Paid-tier rates must be explicitly
# supplied via MARKETING_*_USD_PER_MILLION to avoid silently under-reporting cost.
DEFAULT_RATES = {
    "gemini-3.1-flash-lite": {"input_per_million": 0.0, "cached_input_per_million": 0.0, "output_per_million": 0.0},
    "gemini-3.8-flash": {"input_per_million": 0.0, "cached_input_per_million": 0.0, "output_per_million": 0.0},
}


def _get(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


@dataclass
class UsageRecord:
    model: str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    source: str = "planner"


class UsageLedger:
    def __init__(self) -> None:
        self.records: list[UsageRecord] = []

    def add_response(self, model: str, response: Any, source: str) -> None:
        usage = _get(response, "usage_metadata") or _get(response, "usage")
        if usage is None:
            return
        # Gemini reports prompt/candidate/thought counts under usage_metadata;
        # OpenAI-style names are retained as a compatibility fallback.
        input_tokens = int(_get(usage, "prompt_token_count", _get(usage, "input_tokens", 0)) or 0)
        candidate_tokens = int(_get(usage, "candidates_token_count", _get(usage, "output_tokens", 0)) or 0)
        thought_tokens = int(_get(usage, "thoughts_token_count", 0) or 0)
        output_tokens = candidate_tokens + thought_tokens
        input_details = _get(usage, "input_tokens_details", {}) or {}
        cached_tokens = int(_get(usage, "cached_content_token_count", _get(input_details, "cached_tokens", 0)) or 0)
        cached_tokens = min(cached_tokens, input_tokens)
        self.records.append(UsageRecord(model, input_tokens, cached_tokens, output_tokens, 1, source))

    def aggregate(self) -> dict[str, Any]:
        grouped: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {
            "calls": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0,
        })
        for r in self.records:
            g = grouped[(r.model, r.source)]
            g["calls"] += r.calls
            g["input_tokens"] += r.input_tokens
            g["cached_input_tokens"] += r.cached_input_tokens
            g["output_tokens"] += r.output_tokens
        return {
            "calls": sum(r.calls for r in self.records),
            "input_tokens": sum(r.input_tokens for r in self.records),
            "cached_input_tokens": sum(r.cached_input_tokens for r in self.records),
            "output_tokens": sum(r.output_tokens for r in self.records),
            "by_model_and_source": [
                {"model": m, "source": s, **v}
                for (m, s), v in sorted(grouped.items())
            ],
        }

    def estimate_cost(self) -> dict[str, Any]:
        override_in = os.getenv("MARKETING_INPUT_USD_PER_MILLION")
        override_cached = os.getenv("MARKETING_CACHED_INPUT_USD_PER_MILLION")
        override_out = os.getenv("MARKETING_OUTPUT_USD_PER_MILLION")
        totals: dict[str, dict[str, Any]] = {}
        overall = 0.0
        known = True
        for r in self.records:
            if override_in is not None and override_out is not None:
                rates = {
                    "input_per_million": float(override_in),
                    "cached_input_per_million": float(override_cached) if override_cached is not None else float(override_in),
                    "output_per_million": float(override_out),
                }
            else:
                rates = DEFAULT_RATES.get(r.model)
            if not rates:
                known = False
                continue
            uncached_tokens = max(0, r.input_tokens - r.cached_input_tokens)
            cost = (
                uncached_tokens * rates["input_per_million"]
                + r.cached_input_tokens * rates.get("cached_input_per_million", rates["input_per_million"])
                + r.output_tokens * rates["output_per_million"]
            ) / 1_000_000
            key = r.model
            bucket = totals.setdefault(key, {
                "calls": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0,
                "estimated_cost_usd": 0.0,
                "input_rate_usd_per_million": rates["input_per_million"],
                "cached_input_rate_usd_per_million": rates.get("cached_input_per_million", rates["input_per_million"]),
                "output_rate_usd_per_million": rates["output_per_million"],
            })
            bucket["calls"] += r.calls
            bucket["input_tokens"] += r.input_tokens
            bucket["cached_input_tokens"] += r.cached_input_tokens
            bucket["output_tokens"] += r.output_tokens
            bucket["estimated_cost_usd"] += cost
            overall += cost
        return {"known": known, "total_usd": round(overall, 6) if known else None, "by_model": totals}

    def dump_records(self) -> list[dict[str, Any]]:
        return [asdict(r) for r in self.records]
