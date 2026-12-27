from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = ROOT / "code"
sys.path.insert(0, str(CODE))

from recover_batch_traces import OUTPUT_COLUMNS, RecoveryError, recover


def output_row(case_id: str) -> dict:
    return {
        "case_id": case_id,
        "allocations_json": [{"ad_variant_id": "ad_x", "scope": {"scope_id": "scope_x"}, "allocation_usd": 2.0}],
        "unallocated_budget_usd": 3.0,
        "decision_metrics_json": [],
        "creative_recommendations_json": [],
        "comparisons_json": [],
        "evidence_refs_json": [{"source_id": "case_x", "detail": "test"}],
        "rationale": "Recorded test result.",
    }


class TraceRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.trace = self.root / "traces.jsonl"
        self.requests = self.root / "requests.csv"
        self.output = self.root / "recovered.csv"
        self.manifest = self.root / "manifest.json"
        self.summary = self.root / "summary.json"
        with self.requests.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["case_id", "campaign_id"])
            writer.writeheader()
            writer.writerows({"case_id": f"case_{i}", "campaign_id": "campaign_x"} for i in range(3))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write_traces(self, ids: list[str], rows: list[dict | None] | None = None) -> None:
        with self.trace.open("w", encoding="utf-8", newline="\n") as f:
            for index, case_id in enumerate(ids):
                row = output_row(case_id) if rows is None else rows[index]
                record = {"case_id": case_id, "output_row": row, "llm_usage": {"calls": 2, "input_tokens": 4, "cached_input_tokens": 0, "output_tokens": 1, "by_model_and_source": [{"model": "test-model", "source": "planner", "calls": 2, "input_tokens": 4, "cached_input_tokens": 0, "output_tokens": 1}]}}
                f.write(json.dumps(record) + "\n")

    def test_valid_trace_recovery_preserves_rows_and_manifest(self) -> None:
        ids = ["case_0", "case_1", "case_2"]
        self.write_traces(ids)
        manifest = recover(self.trace, self.requests, self.output, self.manifest, 3, summary_path=self.summary)
        with self.output.open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(list(rows[0].keys()), OUTPUT_COLUMNS)
        self.assertEqual([row["case_id"] for row in rows], ids)
        self.assertEqual(json.loads(rows[0]["allocations_json"]), output_row("case_0")["allocations_json"])
        self.assertEqual(manifest["recovered_row_count"], 3)
        self.assertEqual(manifest["unique_case_id_count"], 3)
        self.assertTrue(manifest["matches_first_batch_02_requests"])
        self.assertEqual(manifest["usage_metadata"]["observed_usage_totals"]["calls"], 2)
        summary = json.loads(self.summary.read_text(encoding="utf-8"))
        self.assertEqual(summary["usage"]["calls"], 2)
        self.assertFalse(summary["estimated_cost"]["known"])

    def test_duplicate_ids_are_rejected(self) -> None:
        self.write_traces(["case_0", "case_0", "case_2"])
        with self.assertRaisesRegex(RecoveryError, "duplicates"):
            recover(self.trace, self.requests, self.output, self.manifest, 3)

    def test_missing_ids_are_rejected(self) -> None:
        self.write_traces(["case_0", "case_2"])
        with self.assertRaisesRegex(RecoveryError, "missing"):
            recover(self.trace, self.requests, self.output, self.manifest, 3)

    def test_unexpected_ids_are_rejected(self) -> None:
        self.write_traces(["case_0", "case_1", "case_outside"])
        with self.assertRaisesRegex(RecoveryError, "unexpected"):
            recover(self.trace, self.requests, self.output, self.manifest, 3)

    def test_malformed_output_row_is_rejected(self) -> None:
        self.write_traces(["case_0", "case_1", "case_2"], [output_row("case_0"), None, output_row("case_2")])
        with self.assertRaisesRegex(RecoveryError, "output_row must be an object"):
            recover(self.trace, self.requests, self.output, self.manifest, 3)

    def test_incorrect_column_structure_is_rejected(self) -> None:
        bad = output_row("case_0")
        bad["extra"] = "unexpected"
        self.write_traces(["case_0", "case_1", "case_2"], [bad, output_row("case_1"), output_row("case_2")])
        with self.assertRaisesRegex(RecoveryError, "columns/order"):
            recover(self.trace, self.requests, self.output, self.manifest, 3)

    def test_recovery_is_idempotent_and_never_overwrites(self) -> None:
        self.write_traces(["case_0", "case_1", "case_2"])
        recover(self.trace, self.requests, self.output, self.manifest, 3, summary_path=self.summary)
        first_output = self.output.read_bytes()
        first_manifest = self.manifest.read_bytes()
        with self.assertRaisesRegex(RecoveryError, "Refusing to overwrite"):
            recover(self.trace, self.requests, self.output, self.manifest, 3)
        self.assertEqual(self.output.read_bytes(), first_output)
        self.assertEqual(self.manifest.read_bytes(), first_manifest)

    def test_cumulative_usage_uses_final_snapshot_not_sum(self) -> None:
        ids = ["case_0", "case_1", "case_2"]
        self.write_traces(ids)
        traces = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        for value, record in zip((2, 5, 7), traces):
            record["llm_usage"]["calls"] = value
            record["llm_usage"]["by_model_and_source"][0]["calls"] = value
        self.trace.write_text("\n".join(json.dumps(record) for record in traces) + "\n", encoding="utf-8")
        manifest = recover(self.trace, self.requests, self.output, self.manifest, 3)
        usage = manifest["usage_metadata"]
        self.assertEqual(usage["observed_usage_totals"]["calls"], 7)
        self.assertTrue(usage["usage_snapshots_monotonic"])

    def test_existing_csv_can_be_verified_without_overwrite(self) -> None:
        self.write_traces(["case_0", "case_1", "case_2"])
        recover(self.trace, self.requests, self.output, self.manifest, 3)
        original = self.output.read_bytes()
        verified_manifest = self.root / "verified_manifest.json"
        recover(self.trace, self.requests, self.output, verified_manifest, 3, True, summary_path=self.root / "verified_summary.json")
        self.assertEqual(self.output.read_bytes(), original)
        self.assertTrue(verified_manifest.exists())

    def test_later_request_slice_supports_safe_resume(self) -> None:
        self.write_traces(["case_1", "case_2"])
        manifest = recover(
            self.trace, self.requests, self.output, self.manifest,
            expected_count=2, request_offset=1,
        )
        with self.output.open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([row["case_id"] for row in rows], ["case_1", "case_2"])
        self.assertEqual(manifest["request_offset"], 1)
        self.assertTrue(manifest["matches_requested_request_slice"])
        self.assertFalse(manifest["matches_first_batch_02_requests"])

    def test_nonmonotonic_cumulative_usage_is_not_reported_as_total(self) -> None:
        self.write_traces(["case_0", "case_1", "case_2"])
        traces = [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]
        for value, record in zip((2, 5, 3), traces):
            record["llm_usage"]["calls"] = value
            record["llm_usage"]["by_model_and_source"][0]["calls"] = value
        self.trace.write_text("\n".join(json.dumps(record) for record in traces) + "\n", encoding="utf-8")
        usage = recover(self.trace, self.requests, self.output, self.manifest, 3)["usage_metadata"]
        self.assertFalse(usage["usage_snapshots_monotonic"])
        self.assertIsNone(usage["observed_usage_totals"])


if __name__ == "__main__":
    unittest.main()
