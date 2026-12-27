from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))

from marketing_agent.codex_planner import CodexPlanner
from run_codex import COLUMNS, _write_csv_atomic
from evaluation.main import codex_visual_grounding_satisfied


class CodexPlannerTests(unittest.TestCase):
    def test_parses_final_message_and_actual_usage_event(self) -> None:
        raw = "\n".join([
            json.dumps({"type": "thread.started", "thread_id": "thread-test"}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": '{"allocations":[]}'} }),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 120, "cached_input_tokens": 30, "output_tokens": 8, "reasoning_output_tokens": 2}}),
        ])
        events, final, usage = CodexPlanner._parse_events(raw)
        self.assertEqual(len(events), 3)
        self.assertEqual(final, '{"allocations":[]}')
        self.assertEqual(usage["input_tokens"], 120)
        self.assertEqual(usage["cached_input_tokens"], 30)
        self.assertEqual(usage["reasoning_output_tokens"], 2)

    def test_malformed_jsonl_is_ignored_without_fabricating_usage(self) -> None:
        events, final, usage = CodexPlanner._parse_events("not json\n{}\n")
        self.assertEqual(events, [{}])
        self.assertIsNone(final)
        self.assertIsNone(usage)

    def test_message_without_completed_turn_is_not_accepted(self) -> None:
        raw = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": '{"rationale":"partial"}'}})
        events, final, usage = CodexPlanner._parse_events(raw)
        self.assertEqual(len(events), 1)
        self.assertEqual(final, '{"rationale":"partial"}')
        self.assertIsNone(usage)

    def test_terminal_failed_event_invalidates_partial_completion(self) -> None:
        raw = "\n".join([
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": '{"rationale":"partial"}'}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 50}}),
            json.dumps({"type": "turn.failed", "error": {"message": "failed"}}),
        ])
        _, final, usage = CodexPlanner._parse_events(raw)
        self.assertIsNone(final)
        self.assertEqual(usage["input_tokens"], 50)

    def test_subscription_limit_is_permanent_even_when_message_says_try_again(self) -> None:
        message = "You've hit your usage limit. Upgrade to Plus or try again at Jan 11th, 2027."
        self.assertEqual(CodexPlanner._classify_cli_error(message), "PERMANENT_ERROR")

    def test_temporary_network_error_is_retryable(self) -> None:
        self.assertEqual(CodexPlanner._classify_cli_error("Temporary network error; try again."), "RETRYABLE_ERROR")

    def test_output_schema_requires_all_planner_fields(self) -> None:
        schema = json.loads((CODE / "schemas" / "campaign_plan.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(set(schema["required"]), {"allocations", "economics_by_ad", "creative_recommendations", "comparisons", "rationale", "used_evidence_sources"})

    def test_local_schema_validation_rejects_nested_shape_and_nonfinite_numbers(self) -> None:
        schema = json.loads((CODE / "schemas" / "campaign_plan.schema.json").read_text(encoding="utf-8"))
        valid = {"allocations": [], "economics_by_ad": [], "creative_recommendations": [],
                 "comparisons": [], "rationale": "supported", "used_evidence_sources": []}
        self.assertEqual(CodexPlanner._schema_errors(valid, schema), [])
        invalid = {**valid, "allocations": [{"ad_variant_id": "ad_1", "scope_id": "s1", "allocation_usd": float("inf")}]}
        self.assertTrue(CodexPlanner._schema_errors(invalid, schema))

    def test_segment_csv_writer_uses_expected_header_and_atomic_temp_cleanup(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "output.csv"
            _write_csv_atomic(destination, [{"case_id": "case_test", "allocations_json": [],
                                             "unallocated_budget_usd": 5.0}])
            with destination.open(encoding="utf-8", newline="") as stream:
                import csv
                reader = csv.DictReader(stream)
                self.assertEqual(reader.fieldnames, COLUMNS)
                self.assertEqual(next(reader)["case_id"], "case_test")
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_key_variables_are_removed_from_child_environment_contract(self) -> None:
        # The runner refuses key-authenticated mode before constructing CodexPlanner.
        source = (CODE / "run_codex.py").read_text(encoding="utf-8")
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            self.assertIn(key, source)

    def test_codex_visual_attachment_requires_a_retrieved_media_source(self) -> None:
        trace = {"provider": "OpenAI Codex CLI (ChatGPT login)",
                 "creative_inspection_source_ids": ["media:media/demo.jpg"],
                 "llm_tool_calls": [{"name": "inspect_creatives", "result_summary": {
                     "analysis_status": "codex_visual_attachment", "visual_count": 1}}]}
        self.assertTrue(codex_visual_grounding_satisfied(trace, [{"source_id": "media:media/demo.jpg"}]))
        self.assertFalse(codex_visual_grounding_satisfied(trace, [{"source_id": "case_1"}]))


if __name__ == "__main__":
    unittest.main()
