from __future__ import annotations

"""Rate-limited Gemini SDK proxy with retry handling for transient API failures."""

import os
import re
import threading
import time
from typing import Any


class GeminiQuotaStop(BaseException):
    """Abort a run without converting exhausted quota into a scored fallback row."""


class _ModelsProxy:
    def __init__(self, gateway: "RateLimitedGeminiClient") -> None:
        self._gateway = gateway

    def generate_content(self, *args: Any, **kwargs: Any) -> Any:
        return self._gateway.generate_content(*args, **kwargs)


class RateLimitedGeminiClient:
    """Drop-in proxy for genai.Client that enforces a shared requests/minute cap.

    The proxy is shared by planning and vision calls, so both count against the
    same project/model budget. Defaults to 10 RPM to leave headroom below a
    15-RPM free-tier quota. 429 responses with retry guidance are retried.
    """

    def __init__(
        self,
        client: Any,
        max_rpm: int | None = None,
        max_retries: int | None = None,
        retry_padding_seconds: float | None = None,
        max_server_retry_seconds: float | None = None,
    ) -> None:
        self._client = client
        self.models = _ModelsProxy(self)
        self.max_rpm = max(1, min(14, int(max_rpm or os.getenv("GEMINI_MAX_RPM", "10"))))
        self.max_retries = max(0, int(max_retries if max_retries is not None else os.getenv("GEMINI_MAX_RETRIES", "4")))
        self.retry_padding_seconds = max(0.0, float(
            retry_padding_seconds if retry_padding_seconds is not None
            else os.getenv("GEMINI_RETRY_PADDING_SECONDS", "1.0")
        ))
        self.max_server_retry_seconds = max(1.0, float(
            max_server_retry_seconds if max_server_retry_seconds is not None
            else os.getenv("GEMINI_MAX_SERVER_RETRY_SECONDS", "300")
        ))
        self._next_allowed_at = 0.0
        self._lock = threading.Lock()
        self.retry_count = 0
        self.throttle_wait_seconds = 0.0
        self.retry_wait_seconds = 0.0

    @staticmethod
    def _error_text(exc: Exception) -> str:
        return f"{type(exc).__name__}: {exc}"

    @classmethod
    def _retry_delay(cls, exc: Exception, attempt: int) -> float | None:
        """Return a retry delay for quota/transient-server errors only.

        Google may return 429 RESOURCE_EXHAUSTED for quota limits or 503
        UNAVAILABLE when a model is temporarily under high demand. Retry both,
        plus the standard transient gateway/server statuses. Do not retry 4xx
        validation/authentication errors because repeating them cannot help.
        """
        message = cls._error_text(exc)
        upper = message.upper()
        is_rate_limit = (
            re.search(r"\b429\b", message) is not None
            or "RESOURCE_EXHAUSTED" in upper
        )
        is_transient_server = (
            any(re.search(rf"\b{code}\b", message) for code in (500, 502, 503, 504))
            or any(token in upper for token in ("UNAVAILABLE", "INTERNAL", "BAD_GATEWAY", "GATEWAY_TIMEOUT"))
        )
        if not (is_rate_limit or is_transient_server):
            return None

        # Prefer an explicit server retry delay when provided (e.g.
        # retryDelay: '23s' or 'Please retry in 23.2s').
        patterns = (
            r"retryDelay['\"]?\s*:\s*['\"]([0-9]+(?:\.[0-9]+)?)s",
            r"retry\s+in\s+([0-9]+(?:\.[0-9]+)?)s",
            r"retry[- ]after\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)s",
        )
        for pattern in patterns:
            match = re.search(pattern, message, flags=re.IGNORECASE)
            if match:
                return max(1.0, float(match.group(1)))

        # Exponential backoff for transient errors without RetryInfo. Keep it
        # bounded so a temporarily busy model does not stall indefinitely.
        return min(60.0, float(5 * (2 ** max(0, attempt - 1))))

    def _throttle(self) -> None:
        """Space requests evenly so a free-tier project does not burst its RPM."""
        interval = 60.0 / self.max_rpm
        with self._lock:
            now = time.monotonic()
            wait = max(0.0, self._next_allowed_at - now)
            self._next_allowed_at = max(now, self._next_allowed_at) + interval
        if wait > 0:
            time.sleep(wait)
            self.throttle_wait_seconds += wait

    def generate_content(self, *args: Any, **kwargs: Any) -> Any:
        attempt = 0
        while True:
            self._throttle()
            try:
                return self._client.models.generate_content(*args, **kwargs)
            except Exception as exc:
                delay = self._retry_delay(exc, attempt + 1)
                if delay is None or attempt >= self.max_retries:
                    if re.search(r"\b429\b", self._error_text(exc)) or "RESOURCE_EXHAUSTED" in self._error_text(exc).upper():
                        raise GeminiQuotaStop(
                            f"Gemini quota/rate limit remained exhausted after {attempt} retries; stopping before another request."
                        ) from exc
                    raise
                # Server Retry-After values can describe daily quota resets
                # (the observed value was over 15 hours). Do not keep a batch
                # process asleep for an operationally unbounded interval.
                if delay > self.max_server_retry_seconds:
                    raise GeminiQuotaStop(
                        f"Gemini requested a {delay:.0f}s retry delay, above the configured "
                        f"{self.max_server_retry_seconds:.0f}s run limit; stopping for safe resume."
                    ) from exc
                attempt += 1
                self.retry_count += 1
                wait = delay + self.retry_padding_seconds
                self.retry_wait_seconds += wait
                print(
                    f"Gemini transient API error; retry {attempt}/{self.max_retries} "
                    f"after {wait:.1f}s.",
                    flush=True,
                )
                time.sleep(wait)

    def stats(self) -> dict[str, Any]:
        return {
            "max_rpm": self.max_rpm,
            "max_retries": self.max_retries,
            "retry_count": self.retry_count,
            "throttle_wait_seconds": round(self.throttle_wait_seconds, 2),
            "retry_wait_seconds": round(self.retry_wait_seconds, 2),
        }
