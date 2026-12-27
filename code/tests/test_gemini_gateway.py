from __future__ import annotations

import unittest
import sys
from pathlib import Path
from unittest.mock import patch

CODE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_DIR))
from marketing_agent.gemini_gateway import GeminiQuotaStop, RateLimitedGeminiClient


class FakeResponse:
    pass


class FakeModels:
    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls = 0

    def generate_content(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError(
                "429 RESOURCE_EXHAUSTED: Generate content requests per minute "
                "limit exceeded. Please retry in 1.2s."
            )
        return FakeResponse()


class FakeClient:
    def __init__(self, failures: int = 0) -> None:
        self.models = FakeModels(failures)


class GeminiGatewayTests(unittest.TestCase):
    def test_excessive_server_retry_delay_stops_without_sleeping(self) -> None:
        class QuotaModels:
            def generate_content(self, *args, **kwargs):
                raise RuntimeError("429 RESOURCE_EXHAUSTED: Please retry in 56585s.")

        class QuotaClient:
            models = QuotaModels()

        gateway = RateLimitedGeminiClient(QuotaClient(), max_rpm=10, max_retries=4)
        with patch("marketing_agent.gemini_gateway.time.sleep") as sleep:
            with self.assertRaisesRegex(GeminiQuotaStop, "above the configured"):
                gateway.models.generate_content(model="test", contents="hello")
        sleep.assert_not_called()

    def test_exhausted_quota_retries_raise_run_stop(self) -> None:
        raw = FakeClient(failures=10)
        gateway = RateLimitedGeminiClient(
            raw, max_rpm=10, max_retries=2, retry_padding_seconds=0
        )
        with patch("marketing_agent.gemini_gateway.time.sleep"):
            with self.assertRaisesRegex(GeminiQuotaStop, "remained exhausted"):
                gateway.models.generate_content(model="test", contents="hello")
        self.assertEqual(raw.models.calls, 3)
        self.assertEqual(gateway.stats()["retry_count"], 2)

    def test_retries_rate_limit_and_returns_response(self) -> None:
        raw = FakeClient(failures=2)
        gateway = RateLimitedGeminiClient(
            raw, max_rpm=10, max_retries=3, retry_padding_seconds=0
        )
        with patch("marketing_agent.gemini_gateway.time.sleep") as sleep:
            result = gateway.models.generate_content(model="test", contents="hello")
        self.assertIsInstance(result, FakeResponse)
        self.assertEqual(raw.models.calls, 3)
        self.assertEqual(gateway.stats()["retry_count"], 2)
        # Includes rate-spacing sleeps in addition to the two retry sleeps.
        self.assertGreaterEqual(sleep.call_count, 2)
        self.assertAlmostEqual(gateway.stats()["retry_wait_seconds"], 2.4, places=1)

    def test_does_not_retry_non_quota_errors(self) -> None:
        class BrokenModels:
            def generate_content(self, *args, **kwargs):
                raise ValueError("invalid request")

        class BrokenClient:
            models = BrokenModels()

        gateway = RateLimitedGeminiClient(BrokenClient(), max_rpm=10)
        with self.assertRaisesRegex(ValueError, "invalid request"):
            gateway.models.generate_content(model="test", contents="hello")
        self.assertEqual(gateway.stats()["retry_count"], 0)


    def test_retries_transient_503_unavailable_and_returns_response(self) -> None:
        class BusyModels:
            def __init__(self) -> None:
                self.calls = 0

            def generate_content(self, *args, **kwargs):
                self.calls += 1
                if self.calls <= 2:
                    raise RuntimeError(
                        "503 UNAVAILABLE: This model is currently experiencing high demand."
                    )
                return FakeResponse()

        class BusyClient:
            def __init__(self) -> None:
                self.models = BusyModels()

        raw = BusyClient()
        gateway = RateLimitedGeminiClient(
            raw, max_rpm=10, max_retries=3, retry_padding_seconds=0
        )
        with patch("marketing_agent.gemini_gateway.time.sleep") as sleep:
            result = gateway.models.generate_content(model="test", contents="hello")
        self.assertIsInstance(result, FakeResponse)
        self.assertEqual(raw.models.calls, 3)
        self.assertEqual(gateway.stats()["retry_count"], 2)
        self.assertAlmostEqual(gateway.stats()["retry_wait_seconds"], 15.0, places=1)
        # One 5s and one 10s exponential backoff.
        retry_sleeps = [call.args[0] for call in sleep.call_args_list if call.args]
        self.assertIn(5.0, retry_sleeps)
        self.assertIn(10.0, retry_sleeps)

    def test_does_not_retry_bad_request_400(self) -> None:
        class BadRequestModels:
            def generate_content(self, *args, **kwargs):
                raise RuntimeError("400 INVALID_ARGUMENT: malformed request")

        class BadRequestClient:
            models = BadRequestModels()

        gateway = RateLimitedGeminiClient(BadRequestClient(), max_rpm=10)
        with self.assertRaisesRegex(RuntimeError, "400 INVALID_ARGUMENT"):
            gateway.models.generate_content(model="test", contents="hello")
        self.assertEqual(gateway.stats()["retry_count"], 0)

    def test_evenly_spaces_requests(self) -> None:
        raw = FakeClient()
        gateway = RateLimitedGeminiClient(raw, max_rpm=10)
        with patch("marketing_agent.gemini_gateway.time.monotonic", side_effect=[100.0, 100.0]), \
             patch("marketing_agent.gemini_gateway.time.sleep") as sleep:
            gateway._throttle()
            gateway._throttle()
        sleep.assert_called_once()
        self.assertAlmostEqual(sleep.call_args.args[0], 6.0, places=2)


if __name__ == "__main__":
    unittest.main()
