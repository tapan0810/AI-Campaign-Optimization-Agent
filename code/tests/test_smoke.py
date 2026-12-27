from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = ROOT / "code"
sys.path.insert(0, str(CODE))

from marketing_agent.models import MarketingRequest
from marketing_agent.repository import CampaignRepository
from marketing_agent.validation import validate_plan


@unittest.skipUnless((ROOT / "dataset" / "ads.sqlite").is_file(), "Challenge dataset is not included in this public copy.")
class RepositorySmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.repo = CampaignRepository(ROOT / "dataset")
        cls.scored = cls.repo.load_requests()
        cls.sample = cls.repo.load_requests(ROOT / "dataset" / "sample_marketing_requests.csv")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.repo.close()

    def test_request_counts_and_unique_ids(self) -> None:
        self.assertEqual(len(self.scored), 500)
        self.assertEqual(len({r.case_id for r in self.scored}), 500)
        self.assertEqual(len(self.sample), 37)
        import csv
        with (ROOT / "dataset" / "sample_output.csv").open(encoding="utf-8-sig", newline="") as f:
            sample_output = list(csv.DictReader(f))
        self.assertEqual({r["case_id"] for r in sample_output}, {r.case_id for r in self.sample})

    def test_all_campaign_briefs_resolve(self) -> None:
        self.assertEqual(len(self.repo.get_briefs()), 30)
        self.assertTrue(all(self.repo.get_campaign_brief(r.campaign_id)["found"] for r in self.scored))

    def test_full_scored_retrieval(self) -> None:
        for request in self.scored:
            evidence = self.repo.get_case_performance(request)
            self.assertTrue(evidence["scopes"], request.case_id)
            self.assertTrue(evidence["campaign_brief"]["found"], request.case_id)
            self.assertLessEqual(evidence["evidence_cutoff"], request.as_of)

    def test_all_local_media_references_resolve(self) -> None:
        missing = []
        for ad in self.repo.get_ads().values():
            for rel in self.repo.split_media_paths(ad.get("media_path")):
                if not (ROOT / "dataset" / rel).is_file():
                    missing.append(rel)
        self.assertEqual(missing, [])

    def test_report_dates_obey_each_request_cutoff(self) -> None:
        for request in self.scored:
            evidence = self.repo.get_case_performance(request)
            for candidate in evidence["candidates"]:
                for delivery in candidate.get("deliveries", []):
                    self.assertLessEqual(delivery["delivery_date"], request.as_of, request.case_id)
                    for report_key in ("outcome_report", "secondary_report"):
                        report = delivery.get(report_key)
                        if report and report.get("reported_on"):
                            self.assertLessEqual(report["reported_on"], request.as_of, request.case_id)
                    for segment in delivery.get("video_segments", []):
                        self.assertLessEqual(segment["reported_on"], request.as_of, request.case_id)
                for limit in candidate.get("ad_limit_records", []):
                    self.assertLessEqual(limit["reported_on"], request.as_of, request.case_id)

    def test_unreconciled_dashboard_or_planning_counts_are_not_selected(self) -> None:
        disallowed = ("placeholder", "planning", "provisional", "dashboard", "draft", "preliminary", "unreconciled", "partial export")
        for request in self.scored:
            evidence = self.repo.get_case_performance(request)
            for candidate in evidence["candidates"]:
                for delivery in candidate.get("deliveries", []):
                    report = delivery.get("outcome_report")
                    if report and report.get("status") == "confirmed":
                        definition = (report.get("measurement_definition") or "").lower()
                        self.assertFalse(any(term in definition for term in disallowed), (request.case_id, report["report_id"], definition))

    def test_sample_comparison_retrieval(self) -> None:
        cases_with_tests = []
        for request in self.sample:
            evidence = self.repo.get_case_performance(request)
            comparisons = self.repo.get_comparisons(request, evidence)
            if comparisons:
                cases_with_tests.append((request.case_id, comparisons))
        self.assertTrue(cases_with_tests)
        self.assertTrue(all(len(test["arms"]) >= 2 for _, tests in cases_with_tests for test in tests))

    def test_indivisible_block_cannot_be_partially_funded(self) -> None:
        request = MarketingRequest(
            case_id="case_test", campaign_id="campaign_test", question="",
            as_of="2026-01-01", decision_deadline="2026-01-02", budget_usd=100,
            objective="cost_per_outcome", success_event="purchase", outcome_value_usd=None,
            incentive_cost_usd=None, secondary_metric="return_rate", secondary_operator="<=",
            secondary_limit_pct=8,
        )
        candidate = {
            "ad_id": "ad_test", "campaign_id": "campaign_test", "ad_source": "campaign",
            "scope": {"scope_id": "scope_test"}, "eligibility_raw": 1,
            "primary": {"status": "confirmed"}, "qualifying_outcomes": 10,
            "secondary": {"status": "confirmed", "meets_limit": True},
            "spend_cap_usd": 150, "fixed_block_usd": 150,
            "ad_limit_records": [{"reason": "Signed indivisible booking. No partial blocks."}],
        }
        evidence = {"candidates": [candidate]}
        accepted, reasons = validate_plan(request, evidence, {
            "allocations": [{"ad_variant_id": "ad_test", "scope_id": "scope_test", "allocation_usd": 100}]
        })
        self.assertEqual(accepted, [])
        self.assertTrue(any("indivisible" in reason for reason in reasons))


    def test_net_value_projection_is_recomputed(self) -> None:
        request = MarketingRequest(
            case_id="case_test", campaign_id="campaign_test", question="Signed contribution of $22 per qualifying order for ad_test.",
            as_of="2026-01-01", decision_deadline="2026-01-02", budget_usd=125,
            objective="net_value", success_event="purchase", outcome_value_usd=None,
            incentive_cost_usd=0.55, secondary_metric="return_rate", secondary_operator="<=",
            secondary_limit_pct=8,
        )
        candidate = {
            "ad_id": "ad_test", "campaign_id": "campaign_test", "ad_source": "campaign",
            "scope": {"scope_id": "scope_test"}, "eligibility_raw": 1,
            "primary": {"status": "confirmed"}, "qualifying_outcomes": 20,
            "spend_usd": 100, "secondary": {"status": "confirmed", "meets_limit": True},
            "spend_cap_usd": 125, "fixed_block_usd": 125,
            "ad_limit_records": [{"reason": "Signed account finance terms. Contribution is $22 per qualifying order. Signed full-budget alternative. No partial blocks."}],
        }
        good = {"economics_by_ad": [{
            "ad_variant_id": "ad_test", "contribution_per_outcome_usd": 22,
            "reservation_price_usd": 125, "projected_outcomes": 25,
            "net_value_usd": 411.25,
        }], "allocations": [{"ad_variant_id": "ad_test", "scope_id": "scope_test", "allocation_usd": 125}]}
        accepted, reasons = validate_plan(request, {"candidates": [candidate]}, good)
        self.assertEqual(len(accepted), 1)
        self.assertFalse(reasons)
        bad = {"economics_by_ad": [{
            "ad_variant_id": "ad_test", "contribution_per_outcome_usd": 22,
            "reservation_price_usd": 125, "projected_outcomes": 26,
            "net_value_usd": 432.7,
        }], "allocations": [{"ad_variant_id": "ad_test", "scope_id": "scope_test", "allocation_usd": 125}]}
        accepted, reasons = validate_plan(request, {"candidates": [candidate]}, bad)
        self.assertEqual(accepted, [])
        self.assertTrue(any("net value" in reason for reason in reasons))

        unsupported = {"economics_by_ad": [{
            "ad_variant_id": "ad_test", "contribution_per_outcome_usd": 220,
            "reservation_price_usd": 125, "projected_outcomes": 25,
        }], "allocations": [{"ad_variant_id": "ad_test", "scope_id": "scope_test", "allocation_usd": 125}]}
        accepted, reasons = validate_plan(request, {"candidates": [candidate]}, unsupported)
        self.assertEqual(accepted, [])
        self.assertTrue(any("net value" in reason for reason in reasons))


    def test_request_unit_value_overrides_conflicting_model_economics(self) -> None:
        from marketing_agent.validation import build_decision_metrics
        request = MarketingRequest(
            case_id="case_test", campaign_id="campaign_test", question="Use the stated unit value.",
            as_of="2026-01-01", decision_deadline="2026-01-03", budget_usd=125,
            objective="net_value", success_event="purchase", outcome_value_usd=26.0,
            incentive_cost_usd=None, secondary_metric="return_rate", secondary_operator="<=",
            secondary_limit_pct=13,
        )
        candidate = {
            "ad_id": "ad_test", "campaign_id": "campaign_test", "ad_source": "campaign",
            "scope": {"scope_id": "scope_test"}, "eligibility_raw": 1,
            "primary": {"name": "net_value", "status": "confirmed"},
            "qualifying_outcomes": 15, "spend_usd": 61.0,
            "secondary": {"status": "confirmed", "meets_limit": True},
            "spend_cap_usd": 75.0, "fixed_block_usd": None, "ad_limit_records": [],
        }
        plan = {
            "economics_by_ad": [{
                "ad_variant_id": "ad_test", "contribution_per_outcome_usd": 21.9333,
                "reservation_price_usd": 61.0, "projected_outcomes": 14,
                "net_value_usd": 245.0,
            }],
            "allocations": [{"ad_variant_id": "ad_test", "scope_id": "scope_test", "allocation_usd": 75}],
        }
        accepted, reasons = validate_plan(request, {"candidates": [candidate]}, plan)
        self.assertEqual(len(accepted), 1)
        self.assertFalse(reasons)
        metrics = build_decision_metrics(request, {"candidates": [candidate]}, plan)
        self.assertEqual(metrics[0]["primary"]["value"], 329.0)
        self.assertEqual(metrics[0]["primary"]["contribution_per_outcome_usd"], 26.0)
        self.assertEqual(metrics[0]["primary"]["status"], "confirmed")

    def test_explicit_up_to_cap_uses_incremental_capacity_not_historical_spend(self) -> None:
        from marketing_agent.validation import apply_explicit_cap_booking
        request = MarketingRequest(
            case_id="case_test", campaign_id="campaign_test",
            question="First book the ad up to the Northeast rollout cap.",
            as_of="2026-01-01", decision_deadline="2026-01-03", budget_usd=150,
            objective="cost_per_outcome", success_event="purchase", outcome_value_usd=None,
            incentive_cost_usd=None, secondary_metric="failure_rate", secondary_operator="<=",
            secondary_limit_pct=6,
        )
        candidate = {
            "ad_id": "ad_test", "campaign_id": "campaign_test", "ad_source": "campaign",
            "scope": {"scope_id": "scope_test"}, "eligibility_raw": 1,
            "primary": {"status": "confirmed"}, "qualifying_outcomes": 19,
            "spend_usd": 80.0, "secondary": {"status": "confirmed", "meets_limit": True},
            "spend_cap_usd": 90.0, "fixed_block_usd": None,
        }
        plan = {"allocations": [{"ad_variant_id": "ad_test", "scope_id": "scope_test", "allocation_usd": 10.0}]}
        normalized, changes = apply_explicit_cap_booking(request, {"candidates": [candidate]}, plan)
        self.assertEqual(normalized["allocations"][0]["allocation_usd"], 90.0)
        self.assertTrue(changes)

    def test_cap_is_not_auto_filled_without_explicit_request(self) -> None:
        from marketing_agent.validation import apply_explicit_cap_booking
        request = MarketingRequest(
            case_id="case_test", campaign_id="campaign_test", question="Choose an appropriate amount.",
            as_of="2026-01-01", decision_deadline="2026-01-03", budget_usd=150,
            objective="cost_per_outcome", success_event="purchase", outcome_value_usd=None,
            incentive_cost_usd=None, secondary_metric="failure_rate", secondary_operator="<=",
            secondary_limit_pct=6,
        )
        candidate = {
            "ad_id": "ad_test", "campaign_id": "campaign_test", "ad_source": "campaign",
            "scope": {"scope_id": "scope_test"}, "eligibility_raw": 1,
            "primary": {"status": "confirmed"}, "qualifying_outcomes": 19,
            "spend_usd": 80.0, "secondary": {"status": "confirmed", "meets_limit": True},
            "spend_cap_usd": 90.0, "fixed_block_usd": None,
        }
        plan = {"allocations": [{"ad_variant_id": "ad_test", "scope_id": "scope_test", "allocation_usd": 10.0}]}
        normalized, changes = apply_explicit_cap_booking(request, {"candidates": [candidate]}, plan)
        self.assertEqual(normalized["allocations"][0]["allocation_usd"], 10.0)
        self.assertFalse(changes)

    def test_allocations_use_documented_nested_scope_shape(self) -> None:
        request = MarketingRequest(
            case_id="case_test", campaign_id="campaign_test", question="",
            as_of="2026-01-01", decision_deadline="2026-01-02", budget_usd=50,
            objective="cost_per_outcome", success_event="purchase", outcome_value_usd=None,
            incentive_cost_usd=None, secondary_metric="return_rate", secondary_operator="<=",
            secondary_limit_pct=8,
        )
        candidate = {
            "ad_id": "ad_test", "campaign_id": "campaign_test", "ad_source": "campaign",
            "scope": {"scope_id": "scope_test"}, "eligibility_raw": 1,
            "primary": {"status": "confirmed"}, "qualifying_outcomes": 10,
            "secondary": {"status": "confirmed", "meets_limit": True},
            "spend_cap_usd": 50, "ad_limit_records": [],
        }
        accepted, reasons = validate_plan(request, {"candidates": [candidate]}, {
            "allocations": [{"ad_variant_id": "ad_test", "scope_id": "scope_test", "allocation_usd": 50}]
        })
        self.assertFalse(reasons)
        self.assertEqual(accepted[0]["scope"], {"scope_id": "scope_test"})


if __name__ == "__main__":
    unittest.main()

@unittest.skipUnless((ROOT / "dataset" / "ads.sqlite").is_file(), "Challenge dataset is not included in this public copy.")
class CreativeIntentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.repo = CampaignRepository(ROOT / "dataset")
        cls.sample = cls.repo.load_requests(ROOT / "dataset" / "sample_marketing_requests.csv")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.repo.close()

    def test_creative_intent_uses_word_boundaries(self) -> None:
        from marketing_agent.validation import has_creative_intent
        self.assertFalse(has_creative_intent("Billing will credit a household after four lines are active."))
        self.assertFalse(has_creative_intent("The order is credited after fulfillment."))
        self.assertTrue(has_creative_intent("Inspect the actual video opening shot."))
        self.assertTrue(has_creative_intent("Use the exact wording on the live ads."))
        self.assertTrue(has_creative_intent("The request asks for a copy experiment."))
        self.assertTrue(has_creative_intent("Read the actual peer creative and identify the offer."))

    def test_sample_creative_intent_is_not_triggered_by_credit_substrings(self) -> None:
        from marketing_agent.validation import has_creative_intent
        actual = {r.case_id for r in self.sample if has_creative_intent(r.question)}
        expected = {"case_01", "case_09", "case_17", "case_30", "case_33", "case_34", "case_637"}
        self.assertEqual(actual, expected)

    def test_peer_creative_selection_includes_named_peer_and_client_ad(self) -> None:
        from marketing_agent.planner import LLMPlanner
        request = next(r for r in self.sample if r.case_id == "case_33")
        evidence = self.repo.get_case_performance(request)
        planner = object.__new__(LLMPlanner)
        planner.repository = self.repo
        selected = planner._select_creative_ad_ids(request, evidence, [])
        self.assertIn("ad_85", selected)  # campaign-owned Flipkart ad
        self.assertTrue({"ad_88", "ad_91"}.intersection(selected))  # named Meesho peer assets

    def test_preinspection_records_grounded_media_tool_result(self) -> None:
        from marketing_agent.planner import LLMPlanner
        request = next(r for r in self.sample if r.case_id == "case_01")
        evidence = self.repo.get_case_performance(request)

        class FakeInspector:
            def inspect_ads(self, ads, focus, segments_by_ad):
                self.ads = ads
                self.focus = focus
                self.segments_by_ad = segments_by_ad
                return {"status": "analyzed", "visual_count": len(ads), "analyses": [{"ad_id": a["ad_id"], "frames": a["media_paths"]} for a in ads], "analysis": "Visible phone shot with order-ahead CTA."}

        planner = object.__new__(LLMPlanner)
        planner.repository = self.repo
        planner.media_inspector = FakeInspector()
        trace = {}
        result = planner._preinspect_creatives(request, evidence, [], trace)
        self.assertEqual(result["status"], "analyzed")
        self.assertEqual(trace["llm_tool_calls"][0]["name"], "inspect_creatives")
        self.assertEqual(trace["llm_tool_calls"][0]["result_summary"]["analysis_status"], "analyzed")
        self.assertGreater(trace["llm_tool_calls"][0]["result_summary"]["visual_count"], 0)
        self.assertTrue(trace["creative_inspection_source_ids"])


class CopyOnlyCreativeEvaluationTests(unittest.TestCase):
    def test_text_only_creative_inspection_is_grounded_by_ad_catalog_record(self) -> None:
        from evaluation.main import creative_grounding_satisfied
        trace = {
            "creative_inspection_source_ids": ["ad:ad_58"],
            "retrieved_source_ids": ["ad:ad_58", "case_109"],
            "llm_tool_calls": [{"name": "inspect_creatives", "result_summary": {
                "analysis_status": "text_analyzed", "text_count": 1, "visual_count": 0,
                "source_type": "ad_catalog_copy_cta"}}],
        }
        refs = [{"source_id": "ad:ad_58", "detail": "Ad catalog copy/CTA supplied to text-only inspection."}]
        self.assertTrue(creative_grounding_satisfied([{"ad_variant_id": "ad_58"}], trace, refs))

    def test_text_only_analysis_without_retrieved_ad_source_is_not_grounded(self) -> None:
        from evaluation.main import creative_grounding_satisfied
        trace = {
            "creative_inspection_source_ids": ["ad:ad_58"],
            "retrieved_source_ids": ["case_109"],
            "llm_tool_calls": [{"name": "inspect_creatives", "result_summary": {
                "analysis_status": "text_analyzed", "text_count": 1, "visual_count": 0,
                "source_type": "ad_catalog_copy_cta"}}],
        }
        self.assertFalse(creative_grounding_satisfied([{"ad_variant_id": "ad_58"}], trace, []))
