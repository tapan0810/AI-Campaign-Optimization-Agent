from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = ROOT / "code"
sys.path.insert(0, str(CODE))

from evaluation.main import allocation_shape_errors, decision_metric_errors, parse_array


class EvaluationContractTests(unittest.TestCase):
    def test_json_arrays_must_contain_objects(self) -> None:
        with self.assertRaisesRegex(ValueError, "Every JSON array item must be an object"):
            parse_array('[{"ok":true}, 7]')

    def test_duplicate_ad_scope_allocations_are_rejected(self) -> None:
        item = {"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": 10}
        errors = allocation_shape_errors([item, dict(item)])
        self.assertTrue(any("Duplicate allocation" in error for error in errors))

    def test_nonfinite_and_nonpositive_amounts_are_rejected(self) -> None:
        for amount in (float("nan"), float("inf"), 0, -1, True):
            item = {"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": amount}
            self.assertTrue(allocation_shape_errors([item]))

    def test_documented_allocation_shape_passes(self) -> None:
        item = {"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": 10.0}
        self.assertEqual(allocation_shape_errors([item]), [])

    def test_funded_placement_requires_a_supported_decision_metric(self) -> None:
        allocation = {"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": 10.0}
        candidate = {
            "delivery_ids": ["delivery_1"],
            "primary": {"status": "confirmed", "value": 2.0, "unit": "USD"},
            "secondary": {"status": "confirmed", "value": 4.0, "operator": "<=", "limit": 8.0, "meets_limit": True, "numerator": 1, "denominator": 25},
        }
        metric = {
            "ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "delivery_ids": ["delivery_1"],
            "primary": dict(candidate["primary"]), "secondary": dict(candidate["secondary"]),
        }
        self.assertEqual(decision_metric_errors([allocation], [metric], {("ad_1", "scope_1"): candidate}, "cost_per_outcome"), [])
        self.assertTrue(decision_metric_errors([allocation], [], {("ad_1", "scope_1"): candidate}, "cost_per_outcome"))

    def test_secondary_decision_metric_must_match_retrieved_evidence(self) -> None:
        candidate = {
            "delivery_ids": [], "primary": {"status": "confirmed", "value": 2.0, "unit": "USD"},
            "secondary": {"status": "confirmed", "value": 4.0, "operator": "<=", "limit": 8.0, "meets_limit": True, "numerator": 1, "denominator": 25},
        }
        metric = {
            "ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "delivery_ids": [],
            "primary": dict(candidate["primary"]), "secondary": {**candidate["secondary"], "value": 9.0},
        }
        errors = decision_metric_errors([], [metric], {("ad_1", "scope_1"): candidate}, "cost_per_outcome")
        self.assertTrue(any("secondary.value differs" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
