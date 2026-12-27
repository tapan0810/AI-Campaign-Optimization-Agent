from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = ROOT / "code"
sys.path.insert(0, str(CODE))

from merge_batches import ensure_fresh_paths, write_usage_report


class MergeSafetyTests(unittest.TestCase):
    def test_merge_destinations_must_be_new_and_distinct(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ensure_fresh_paths([root / "out.csv", root / "trace.jsonl"])
            with (root / "exists.csv").open("w", encoding="utf-8"):
                pass
            with self.assertRaisesRegex(SystemExit, "Refusing to overwrite"):
                ensure_fresh_paths([root / "exists.csv"])
            with self.assertRaisesRegex(SystemExit, "must be distinct"):
                ensure_fresh_paths([root / "same", root / "." / "same"])

    def test_usage_report_marks_missing_retry_metadata_unknown(self) -> None:
        usage = {"calls": 3, "input_tokens": 30, "cached_input_tokens": 0, "output_tokens": 9, "by_model_and_source": []}
        full = {
            "usage": usage,
            "estimated_cost": {"known": True, "total_usd": 0.0, "by_model": {}},
            "gemini_gateway": {"retry_count": 1, "throttle_wait_seconds": 2.0, "retry_wait_seconds": 1.0, "max_rpm": 10},
        }
        recovered = {
            "usage": usage,
            "estimated_cost": {"known": False, "total_usd": None, "by_model": {}},
            "metadata_note": "Retry and pacing metadata unavailable in trace export.",
        }
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "usage.md"
            write_usage_report(report, [full, recovered], 2)
            text = report.read_text(encoding="utf-8")
            self.assertIn("Rate-limit/server retries: **Unknown (not recorded for all segments)**", text)
            self.assertIn("Time spent pacing: **Unknown (not recorded for all segments)**", text)
            self.assertIn("Estimated total cost: **Not estimable", text)

    def test_usage_report_marks_missing_token_usage_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "usage.md"
            write_usage_report(report, [{"usage": {}, "estimated_cost": {"known": False}}], 1)
            text = report.read_text(encoding="utf-8")
            self.assertIn("Usage metadata coverage: **incomplete**", text)
            self.assertIn("incomplete observed total", text)


if __name__ == "__main__":
    unittest.main()
