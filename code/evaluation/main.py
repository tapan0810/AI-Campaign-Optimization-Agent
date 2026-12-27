from __future__ import annotations

import argparse
import csv
import json
import math
import re
from pathlib import Path
from typing import Any

COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json", "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]


def read_csv(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def parse_array(value: str | None) -> list[Any]:
    if not value:
        return []
    result = json.loads(value)
    if not isinstance(result, list):
        raise ValueError("JSON cell must contain an array")
    if any(not isinstance(item, dict) for item in result):
        raise ValueError("Every JSON array item must be an object")
    return result


def allocation_shape_errors(allocations: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    seen: set[tuple[str, str]] = set()
    for index, allocation in enumerate(allocations, start=1):
        ad_id = allocation.get("ad_variant_id")
        scope = allocation.get("scope")
        amount = allocation.get("allocation_usd")
        if not isinstance(ad_id, str) or not ad_id.strip():
            errors.append(f"Allocation {index} needs a non-empty ad_variant_id.")
        if not isinstance(scope, dict) or not isinstance(scope.get("scope_id"), str) or not scope.get("scope_id", "").strip():
            errors.append(f"Allocation {index} needs scope.scope_id.")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount <= 0:
            errors.append(f"Allocation {index} amount must be a finite positive number.")
        if isinstance(ad_id, str) and isinstance(scope, dict) and isinstance(scope.get("scope_id"), str):
            key = (ad_id, scope["scope_id"])
            if key in seen:
                errors.append(f"Duplicate allocation for ad/scope pair {key}.")
            seen.add(key)
    return errors


def decision_metric_errors(
    allocations: list[dict[str, Any]],
    metrics: list[dict[str, Any]],
    candidate_map: dict[tuple[str, str], dict[str, Any]],
    objective: str,
) -> list[str]:
    errors: list[str] = []
    metric_map: dict[tuple[str, str], dict[str, Any]] = {}
    for index, metric in enumerate(metrics, start=1):
        ad_id = metric.get("ad_variant_id")
        scope = metric.get("scope")
        scope_id = scope.get("scope_id") if isinstance(scope, dict) else metric.get("scope_id")
        if not isinstance(ad_id, str) or not ad_id or not isinstance(scope_id, str) or not scope_id:
            errors.append(f"Decision metric {index} needs an ad_variant_id and scope_id.")
            continue
        key = (ad_id, scope_id)
        if key in metric_map:
            errors.append(f"Duplicate decision metric for ad/scope pair {key}.")
            continue
        metric_map[key] = metric
        if key not in candidate_map:
            errors.append(f"Decision metric {key} is absent from the retrieved candidate audit.")
            continue
        candidate = candidate_map[key]
        metric_secondary = metric.get("secondary")
        candidate_secondary = candidate.get("secondary") or {}
        if not isinstance(metric_secondary, dict):
            errors.append(f"Decision metric {key} requires a secondary metric object.")
            metric_secondary = {}
        if not isinstance(candidate_secondary, dict):
            candidate_secondary = {}
        for name in ("status", "value", "operator", "limit", "meets_limit", "numerator", "denominator"):
            if metric_secondary.get(name) != candidate_secondary.get(name):
                errors.append(f"Decision metric {key} secondary.{name} differs from retrieved evidence.")
        if metric.get("delivery_ids") != candidate.get("delivery_ids", []):
            errors.append(f"Decision metric {key} delivery_ids differ from retrieved evidence.")
        if objective != "net_value":
            metric_primary = metric.get("primary")
            candidate_primary = candidate.get("primary") or {}
            if not isinstance(metric_primary, dict):
                errors.append(f"Decision metric {key} requires a primary metric object.")
                metric_primary = {}
            if not isinstance(candidate_primary, dict):
                candidate_primary = {}
            for name in ("status", "value", "unit"):
                if metric_primary.get(name) != candidate_primary.get(name):
                    errors.append(f"Decision metric {key} primary.{name} differs from retrieved evidence.")

    for allocation in allocations:
        scope = allocation.get("scope") or {}
        key = (str(allocation.get("ad_variant_id", "")), str(scope.get("scope_id", "")))
        metric = metric_map.get(key)
        if metric is None:
            errors.append(f"Allocation {key} has no matching decision metric.")
            continue
        primary = metric.get("primary")
        secondary = metric.get("secondary")
        if not isinstance(primary, dict) or primary.get("status") not in ("confirmed", "projected"):
            errors.append(f"Allocation {key} has no confirmed or projected primary metric.")
        elif isinstance(primary.get("value"), bool) or not isinstance(primary.get("value"), (int, float)) or not math.isfinite(primary["value"]):
            errors.append(f"Allocation {key} primary metric value must be finite and numeric.")
        if not isinstance(secondary, dict) or secondary.get("status") != "confirmed" or secondary.get("meets_limit") is not True:
            errors.append(f"Allocation {key} has no confirmed passing secondary metric in decision_metrics_json.")
    return errors


def _allocation_pairs(row: dict[str, Any]) -> set[tuple[str, str]]:
    try:
        allocations = parse_array(row.get("allocations_json"))
    except Exception:
        return set()
    pairs = set()
    for item in allocations:
        if not isinstance(item, dict):
            continue
        scope = item.get("scope") or {}
        pairs.add((str(item.get("ad_variant_id", "")), str(scope.get("scope_id") or item.get("scope_id") or "")))
    return pairs


def _sample_calibration(outputs: list[dict[str, Any]], dataset_dir: Path) -> dict[str, Any] | None:
    reference_path = dataset_dir / "sample_output.csv"
    sample_requests_path = dataset_dir / "sample_marketing_requests.csv"
    if not reference_path.exists() or not sample_requests_path.exists():
        return None
    reference_rows = read_csv(reference_path)
    sample_ids = {str(x["case_id"]) for x in read_csv(sample_requests_path)}
    predicted = {str(x.get("case_id")): x for x in outputs if str(x.get("case_id")) in sample_ids}
    if not predicted:
        return None
    reference = {str(x["case_id"]): x for x in reference_rows}
    pair_jaccards: list[float] = []
    exact_pair_matches = 0
    budget_deltas: list[float] = []
    for case_id, row in predicted.items():
        expected = reference.get(case_id)
        if not expected:
            continue
        left, right = _allocation_pairs(row), _allocation_pairs(expected)
        union = left | right
        jaccard = len(left & right) / len(union) if union else 1.0
        pair_jaccards.append(jaccard)
        exact_pair_matches += int(left == right)
        try:
            budget_deltas.append(abs(float(row.get("unallocated_budget_usd") or 0) - float(expected.get("unallocated_budget_usd") or 0)))
        except (TypeError, ValueError):
            pass
    if not pair_jaccards:
        return None
    return {
        "matched_sample_cases": len(pair_jaccards),
        "exact_allocation_pair_matches": exact_pair_matches,
        "mean_allocation_pair_jaccard": round(sum(pair_jaccards) / len(pair_jaccards), 4),
        "mean_unallocated_budget_abs_delta_usd": round(sum(budget_deltas) / len(budget_deltas), 2) if budget_deltas else None,
    }


def creative_grounding_satisfied(creatives: list[dict[str, Any]], trace: dict[str, Any], refs: list[dict[str, Any]]) -> bool:
    """Accept inspected visual evidence or explicitly grounded copy/CTA-only analysis."""
    if not creatives:
        return False
    inspected_visual = any(
        x.get("name") == "inspect_creatives"
        and (x.get("result_summary") or {}).get("analysis_status") == "analyzed"
        and int((x.get("result_summary") or {}).get("visual_count") or 0) > 0
        for x in trace.get("llm_tool_calls", [])
    )
    inspected_text = any(
        x.get("name") == "inspect_creatives"
        and (x.get("result_summary") or {}).get("analysis_status") == "text_analyzed"
        and int((x.get("result_summary") or {}).get("text_count") or 0) > 0
        and (x.get("result_summary") or {}).get("source_type") == "ad_catalog_copy_cta"
        for x in trace.get("llm_tool_calls", [])
    )
    inspection_sources = set(trace.get("creative_inspection_source_ids", []))
    retrieved_ids = set(trace.get("retrieved_source_ids", []))
    text_sources_grounded = bool(inspection_sources.intersection(retrieved_ids)) and any(
        str(source_id).startswith("ad:") for source_id in inspection_sources
    )
    segment_cited = any("video-segment" in str(x.get("source_id", "")) for x in refs if isinstance(x, dict))
    return bool(inspected_visual or (inspected_text and text_sources_grounded) or segment_cited)


def codex_visual_grounding_satisfied(trace: dict[str, Any], refs: list[dict[str, Any]]) -> bool:
    if not str(trace.get("provider", "")).startswith("OpenAI Codex CLI"):
        return False
    calls = trace.get("llm_tool_calls", [])
    attached = any(
        x.get("name") == "inspect_creatives"
        and (x.get("result_summary") or {}).get("analysis_status") == "codex_visual_attachment"
        and int((x.get("result_summary") or {}).get("visual_count") or 0) > 0
        for x in calls
    )
    cited = {str(x.get("source_id")) for x in refs if isinstance(x, dict)}
    supplied = set(str(x) for x in trace.get("creative_inspection_source_ids", []))
    return attached and bool(cited.intersection(supplied)) and any(x.startswith("media:") for x in cited.intersection(supplied))

def run_evaluation(request_path: Path, output_path: Path, trace_path: Path, dataset_dir: Path, report_path: Path | None = None) -> dict[str, Any]:
    requests = read_csv(request_path)
    outputs = read_csv(output_path)
    template_path = dataset_dir / "output.csv"
    if template_path.exists():
        with template_path.open("r", encoding="utf-8-sig", newline="") as template_file:
            template_header = next(csv.reader(template_file), [])
        if template_header != COLUMNS:
            raise ValueError(f"Repository output template header differs from the published contract: {template_header}")
    sample_reference_rows = read_csv(dataset_dir / "sample_output.csv") if (dataset_dir / "sample_output.csv").exists() else []
    errors: list[str] = []
    traces: dict[str, dict[str, Any]] = {}
    if trace_path.exists():
        with trace_path.open("r", encoding="utf-8") as f:
            for line_number, line in enumerate(f, start=1):
                if line.strip():
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError as exc:
                        errors.append(f"Trace line {line_number} is invalid JSON: {exc}.")
                        continue
                    if not isinstance(item, dict):
                        errors.append(f"Trace line {line_number} is not a JSON object.")
                        continue
                    if item.get("case_id"):
                        case_id = str(item["case_id"])
                        if case_id in traces:
                            errors.append(f"Trace contains duplicate case_id {case_id}.")
                        traces[case_id] = item
    actual_ids = [str(r.get("case_id", "")) for r in outputs]
    expected_ids = [str(r["case_id"]) for r in requests]
    if len(outputs) != len(requests):
        errors.append(f"Output has {len(outputs)} rows; expected {len(requests)}.")
    if actual_ids != expected_ids:
        errors.append("Output case_id sequence does not exactly match the input request order.")
    if outputs and list(outputs[0].keys()) != COLUMNS:
        errors.append(f"Header mismatch: {list(outputs[0].keys())}")
    by_req = {str(r["case_id"]): r for r in requests}
    verdicts: list[dict[str, Any]] = []
    totals = {"budget_pass": 0, "eligibility_pass": 0, "secondary_pass": 0, "evidence_pass": 0, "cutoff_pass": 0, "model_mode_pass": 0, "creative_checked": 0, "creative_expected": 0, "comparison_checked": 0, "sample_cases": 0}
    for out in outputs:
        case_id = str(out.get("case_id", ""))
        req = by_req.get(case_id, {})
        trace = traces.get(case_id, {})
        reasons: list[str] = []
        checks: dict[str, bool] = {}
        json_cells_valid = True
        try:
            allocations = parse_array(out.get("allocations_json"))
            metrics = parse_array(out.get("decision_metrics_json"))
            creatives = parse_array(out.get("creative_recommendations_json"))
            comparisons = parse_array(out.get("comparisons_json"))
            refs = parse_array(out.get("evidence_refs_json"))
        except Exception as exc:
            allocations, metrics, creatives, comparisons, refs = [], [], [], [], []
            json_cells_valid = False
            reasons.append(f"JSON schema parse failed: {exc}")
        checks["json_cells_valid"] = json_cells_valid

        allocation_errors = allocation_shape_errors(allocations)
        if allocation_errors:
            reasons.extend(allocation_errors)
        allocation_shape_ok = not allocation_errors

        try:
            budget = float(req.get("budget_usd") or 0)
            unallocated = float(out.get("unallocated_budget_usd") or 0)
            numeric_values = [float(a["allocation_usd"]) for a in allocations]
            numeric_ok = math.isfinite(budget) and math.isfinite(unallocated) and all(math.isfinite(v) for v in numeric_values)
        except (TypeError, ValueError, KeyError):
            budget, unallocated, numeric_values, numeric_ok = 0.0, 0.0, [], False
        allocation_total = sum(numeric_values) if numeric_ok else 0.0
        checks["budget_reconciles"] = numeric_ok and abs(allocation_total + unallocated - budget) <= 0.02 and allocation_total <= budget + 0.01
        if checks["budget_reconciles"]:
            totals["budget_pass"] += 1
        else:
            reasons.append(f"Budget mismatch: allocated ${allocation_total:.2f} + unallocated ${unallocated:.2f} vs budget ${budget:.2f}.")

        candidate_audit = trace.get("candidate_audit", [])
        candidate_map = {(str(c.get("ad_id")), str(c.get("scope_id"))): c for c in candidate_audit}
        metric_errors = decision_metric_errors(allocations, metrics, candidate_map, str(req.get("objective", "")))
        if metric_errors:
            reasons.extend(metric_errors)
        eligibility_ok, secondary_ok = True, True
        for a in allocations:
            key = (str(a.get("ad_variant_id")), str((a.get("scope") or {}).get("scope_id") or a.get("scope_id")))
            c = candidate_map.get(key)
            if c is None or c.get("eligible") != 1 or c.get("ad_source") != "campaign" or c.get("campaign_id") != req.get("campaign_id"):
                eligibility_ok = False
                reasons.append(f"Allocation {key} is not a verified eligible client campaign placement.")
                continue
            sec = c.get("secondary") or {}
            if sec.get("status") != "confirmed" or sec.get("meets_limit") is not True:
                secondary_ok = False
                reasons.append(f"Allocation {key} does not have a confirmed passing secondary metric.")
            pri = c.get("primary") or {}
            if pri.get("status") != "confirmed" or (c.get("qualifying_outcomes") or 0) <= 0:
                eligibility_ok = False
                reasons.append(f"Allocation {key} lacks confirmed positive qualifying outcomes.")
            if float(a.get("allocation_usd") or 0) > float(c.get("spend_cap_usd") or 0) + 0.02:
                eligibility_ok = False
                reasons.append(f"Allocation {key} exceeds its local spend cap.")
        if eligibility_ok:
            totals["eligibility_pass"] += 1
        if secondary_ok:
            totals["secondary_pass"] += 1
        checks["allocations_eligible_and_supported"] = eligibility_ok and allocation_shape_ok
        checks["allocation_schema_valid"] = allocation_shape_ok
        checks["decision_metrics_supported"] = not metric_errors
        checks["secondary_limit_compliance"] = secondary_ok

        retrieved = set(str(x) for x in trace.get("retrieved_source_ids", []))
        cited = {str(x.get("source_id")) for x in refs if isinstance(x, dict)}
        evidence_ok = bool(trace.get("tools_called")) and bool(refs) and cited.issubset(retrieved)
        if evidence_ok:
            totals["evidence_pass"] += 1
        else:
            reasons.append("Evidence retrieval/citation incomplete or references are not present in the retrieval trace.")
        checks["evidence_retrieval_and_citations"] = evidence_ok

        cutoff_ok = True
        as_of = str(req.get("as_of", ""))
        for c in candidate_audit:
            for field in ("outcome_reports", "secondary_reports", "video_segments", "ad_limits"):
                for rec in c.get(field, []):
                    date = rec.get("reported_on")
                    if date and date > as_of:
                        cutoff_ok = False
            for date in c.get("delivery_dates", []):
                if date and date > as_of:
                    cutoff_ok = False
        for ref in trace.get("reference_delivery_audit", []):
            for field in ("delivery_date", "outcome_reported_on", "secondary_reported_on"):
                date = ref.get(field)
                if date and date > as_of:
                    cutoff_ok = False
        for comparison in trace.get("completed_comparisons", []):
            date = comparison.get("reported_on")
            if date and date > as_of:
                cutoff_ok = False
        if cutoff_ok:
            totals["cutoff_pass"] += 1
        else:
            reasons.append("Trace contains a delivery or report published after as_of.")
        checks["as_of_cutoff"] = cutoff_ok

        model_mode = not trace.get("offline_mode", False) and not trace.get("error")
        if model_mode:
            totals["model_mode_pass"] += 1
        else:
            reasons.append("This case was not planned by the AI model (offline or failed execution).")
        checks["ai_agent_execution"] = model_mode

        question = str(req.get("question", ""))
        # Share the production agent's phrase-aware detector to avoid false positives
        # such as the substring "edit" inside "credit".
        import sys
        code_dir = Path(__file__).resolve().parents[1]
        if str(code_dir) not in sys.path:
            sys.path.insert(0, str(code_dir))
        from marketing_agent.validation import has_creative_intent
        creative_intent = has_creative_intent(question)
        if creative_intent:
            totals["creative_expected"] += 1
            inspected_visual = any(
                x.get("name") == "inspect_creatives"
                and (x.get("result_summary") or {}).get("analysis_status") == "analyzed"
                and int((x.get("result_summary") or {}).get("visual_count") or 0) > 0
                for x in trace.get("llm_tool_calls", [])
            )
            inspected_visual = inspected_visual or codex_visual_grounding_satisfied(trace, refs)
            inspected_text = any(
                x.get("name") == "inspect_creatives"
                and (x.get("result_summary") or {}).get("analysis_status") == "text_analyzed"
                and int((x.get("result_summary") or {}).get("text_count") or 0) > 0
                and (x.get("result_summary") or {}).get("source_type") == "ad_catalog_copy_cta"
                for x in trace.get("llm_tool_calls", [])
            )
            inspected_ad_sources = set(trace.get("creative_inspection_source_ids", []))
            retrieved_ids = set(trace.get("retrieved_source_ids", []))
            text_sources_grounded = bool(inspected_ad_sources.intersection(retrieved_ids)) and any(
                str(source_id).startswith("ad:") for source_id in inspected_ad_sources
            )
            text_inspection_grounded = inspected_text and text_sources_grounded
            segment_cited = any("video-segment" in str(x.get("source_id", "")) for x in refs if isinstance(x, dict))
            if creatives and (inspected_visual or text_inspection_grounded or segment_cited):
                totals["creative_checked"] += 1
            else:
                reasons.append("Request has creative-specific intent but the agent did not ground a creative recommendation in a media inspection or video segment record.")
            checks["creative_grounding"] = bool(creatives and (inspected_visual or text_inspection_grounded or segment_cited))
        else:
            checks["creative_grounding"] = True

        comparison_ok = True
        known_tests = {str(x.get("comparison_id")): x for x in trace.get("completed_comparisons", [])}
        for comp in comparisons:
            if comp.get("status") == "analyzed":
                actual = known_tests.get(str(comp.get("comparison_id")))
                valid_arms = set(actual.get("arms", [])) if actual else set()
                if actual is None or len(comp.get("arms", [])) < 2 or not set(comp.get("arms", [])).issubset(valid_arms):
                    comparison_ok = False
            elif comp.get("status") == "proposed":
                if not comp.get("varied") or not comp.get("held_fixed") or not comp.get("decision_rule"):
                    comparison_ok = False
                if comp.get("estimated_cost_usd") is not None and comp.get("fits_budget") is not (float(comp["estimated_cost_usd"]) <= float(comp.get("available_for_test_usd") or 0) + 0.01):
                    comparison_ok = False
        if comparisons:
            totals["comparison_checked"] += 1
        checks["comparison_support"] = comparison_ok
        if not comparison_ok:
            reasons.append("Comparison is missing a retrieved completed test or a complete proposed-test design.")

        sample_note = ""
        if case_id.startswith("case_") and case_id in {x["case_id"] for x in read_csv(dataset_dir / "sample_marketing_requests.csv")}:
            totals["sample_cases"] += 1
            sample_note = "Sample request; compare this result with the supplied worked plan during calibration."

        checks["global_file_contract"] = not errors
        core = all(checks.get(k, False) for k in ("global_file_contract", "json_cells_valid", "allocation_schema_valid", "decision_metrics_supported", "budget_reconciles", "allocations_eligible_and_supported", "secondary_limit_compliance", "evidence_retrieval_and_citations", "as_of_cutoff", "ai_agent_execution", "comparison_support"))
        # Creative check is scored only when the question explicitly asks for creative evidence.
        if creative_intent:
            core = core and checks.get("creative_grounding", False)
        verdict = "PASS" if core else ("WARN" if checks.get("budget_reconciles") and checks.get("as_of_cutoff") else "FAIL")
        if not reasons:
            reasons.append("Evidence, budget, eligibility, secondary limit, cutoff and decision-shape checks passed.")
        if sample_note:
            reasons.append(sample_note)
        verdicts.append({"case_id": case_id, "verdict": verdict, "checks": checks, "reason": " ".join(reasons)})

    pass_count = sum(v["verdict"] == "PASS" for v in verdicts)
    warn_count = sum(v["verdict"] == "WARN" for v in verdicts)
    fail_count = sum(v["verdict"] == "FAIL" for v in verdicts)
    sample_calibration = _sample_calibration(outputs, dataset_dir)
    report = [
        "# Evaluation report", "",
        f"- Requests: **{len(requests)}**", f"- Output rows: **{len(outputs)}**", f"- PASS: **{pass_count}**", f"- WARN: **{warn_count}**", f"- FAIL: **{fail_count}**",
        f"- Budget reconciliation pass: **{totals['budget_pass']}/{len(outputs)}**",
        f"- Verified eligible placements: **{totals['eligibility_pass']}/{len(outputs)}**",
        f"- Secondary-limit checks: **{totals['secondary_pass']}/{len(outputs)}**",
        f"- Evidence retrieval/citations: **{totals['evidence_pass']}/{len(outputs)}**",
        f"- as_of compliance: **{totals['cutoff_pass']}/{len(outputs)}**",
        f"- AI execution: **{totals['model_mode_pass']}/{len(outputs)}**",
        f"- Creative-intent cases: **{totals['creative_expected']}**; grounded: **{totals['creative_checked']}**",
        f"- Cases with comparison output: **{totals['comparison_checked']}**",
        "", "## Global file checks", "",
    ]
    report.extend([f"- {'PASS' if not e else 'FAIL'}: {e or 'CSV header, row count and input order match.'}" for e in errors] or ["- PASS: CSV header, row count and input order match."])
    report += ["", "## Case-level verdicts", "", "| case_id | verdict | reason |", "|---|---|---|"]
    for v in verdicts:
        reason = v["reason"].replace("|", "\\|").replace("\n", " ")
        report.append(f"| {v['case_id']} | **{v['verdict']}** | {reason} |")
    if sample_calibration:
        report += [
            "", "## Worked-sample calibration", "",
            f"- Sample cases matched to `sample_output.csv`: **{sample_calibration['matched_sample_cases']}**",
            f"- Exact funded ad/scope pair matches: **{sample_calibration['exact_allocation_pair_matches']}**",
            f"- Mean allocation-pair Jaccard similarity: **{sample_calibration['mean_allocation_pair_jaccard']:.4f}**",
            f"- Mean absolute unallocated-budget difference: **${sample_calibration['mean_unallocated_budget_abs_delta_usd']:.2f}**" if sample_calibration['mean_unallocated_budget_abs_delta_usd'] is not None else "- Mean absolute unallocated-budget difference: unavailable",
            "- Calibration is diagnostic rather than a hard pass condition: equivalent evidence-supported plans can differ in amount splits or narrative.",
        ]
    report += ["", "## Evaluation methodology", "",
        "The evaluator independently parses every JSON output cell and reconciles the budget. It cross-checks allocations against the per-case retrieval trace for campaign ownership, explicit scope eligibility, settled primary outcomes, confirmed secondary-metric compliance, and recorded spend caps. It verifies that evidence citations were actually retrieved and that no report or delivery published after the request's `as_of` cutoff entered the trace. Completed comparisons must refer to retrieved comparison IDs and contain both arms; proposed comparisons must specify arms, the changed variable, held-fixed variables, and a decision rule. Creative-specific requests must cite a media inspection or a delivered video-segment record.",
        "", "The evaluator does not treat a high click count as a business outcome, does not convert missing values to zero, and does not assume exact equivalence with the 37 sample plans. The sample outputs are calibration references; semantic differences need a human review rather than an automatic exact-string match.",
        "", "## Known limitations and review items", "",
        "This evaluator's deterministic checks cannot fully judge whether a creative recommendation is persuasive, whether two cohorts are commercially comparable, or whether a narrative claim is semantically faithful. Those require review of the attached evidence and agent trace. WARN/FAIL cases should be inspected before submission. A successful report is evidence of constraint compliance, not a guarantee of a perfect challenge score.",
    ]
    out_file = report_path or (Path(__file__).resolve().parent / "evaluation.md")
    out_file.write_text("\n".join(report) + "\n", encoding="utf-8")
    summary = {"requests": len(requests), "outputs": len(outputs), "pass": pass_count, "warn": warn_count, "fail": fail_count, "global_errors": errors, "totals": totals, "sample_calibration": sample_calibration, "verdicts": verdicts}
    return summary


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Evaluate marketing allocation agent outputs")
    parser.add_argument("--dataset-dir", type=Path, default=root / "dataset")
    parser.add_argument("--requests", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=root / "output.csv")
    parser.add_argument("--traces", type=Path, default=root / "code" / "traces" / "agent_traces.jsonl")
    parser.add_argument("--report", type=Path, default=root / "code" / "evaluation" / "evaluation.md", help="Where to write this evaluation report")
    args = parser.parse_args()
    request_path = args.requests or args.dataset_dir / "marketing_requests.csv"
    result = run_evaluation(request_path, args.output, args.traces, args.dataset_dir, args.report)
    print(json.dumps({k: v for k, v in result.items() if k != "verdicts"}, indent=2))
    return 1 if result["fail"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
