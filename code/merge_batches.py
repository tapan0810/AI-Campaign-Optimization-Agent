from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

COLUMNS = [
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
]
USAGE_FIELDS = ("calls", "input_tokens", "cached_input_tokens", "output_tokens", "by_model_and_source")


def ensure_fresh_paths(paths: list[Path]) -> None:
    resolved = [path.resolve() for path in paths]
    if len(set(resolved)) != len(resolved):
        raise SystemExit("Merge output, trace, usage report, and summary paths must be distinct.")
    existing = [path for path in resolved if path.exists()]
    if existing:
        raise SystemExit("Refusing to overwrite existing merge destination(s): " + ", ".join(str(path) for path in existing))


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_usage_report(path: Path, summaries: list[dict[str, Any]], request_count: int) -> None:
    usage_totals = {"calls": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    by_model_source: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {
        "calls": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0
    })
    by_model: dict[str, dict[str, Any]] = {}
    estimated_cost = 0.0
    costs_known = True
    retry_count = 0
    throttle_wait = 0.0
    retry_wait = 0.0
    max_rpm_values = []
    failures = 0
    usage_coverage_complete = True
    usage_missing_segments: list[str] = []
    retry_metadata_complete = True
    throttle_metadata_complete = True
    retry_wait_metadata_complete = True
    rpm_metadata_complete = True

    for index, summary in enumerate(summaries, start=1):
        usage = summary.get("usage", {}) or {}
        segment_label = str(summary.get("input_path") or summary.get("output_path") or f"segment-{index}")
        if not all(field in usage for field in USAGE_FIELDS):
            usage_coverage_complete = False
            usage_missing_segments.append(segment_label)
        for key in usage_totals:
            usage_totals[key] += int(usage.get(key, 0) or 0)
        for item in usage.get("by_model_and_source", []) or []:
            key = (str(item.get("model", "unknown")), str(item.get("source", "planner")))
            target = by_model_source[key]
            for field in target:
                target[field] += int(item.get(field, 0) or 0)
        cost = summary.get("estimated_cost", {}) or {}
        costs_known = costs_known and bool(cost.get("known", False))
        if cost.get("total_usd") is not None:
            estimated_cost += float(cost["total_usd"])
        for model, item in (cost.get("by_model", {}) or {}).items():
            target = by_model.setdefault(model, {
                "calls": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0,
                "estimated_cost_usd": 0.0,
                "input_rate_usd_per_million": item.get("input_rate_usd_per_million", 0.0),
                "cached_input_rate_usd_per_million": item.get("cached_input_rate_usd_per_million", 0.0),
                "output_rate_usd_per_million": item.get("output_rate_usd_per_million", 0.0),
            })
            for field in ("calls", "input_tokens", "cached_input_tokens", "output_tokens"):
                target[field] += int(item.get(field, 0) or 0)
            target["estimated_cost_usd"] += float(item.get("estimated_cost_usd", 0.0) or 0.0)
        gateway = summary.get("gemini_gateway", {}) or {}
        retry_count += int(gateway.get("retry_count", 0) or 0)
        throttle_wait += float(gateway.get("throttle_wait_seconds", 0.0) or 0.0)
        retry_wait += float(gateway.get("retry_wait_seconds", 0.0) or 0.0)
        retry_metadata_complete = retry_metadata_complete and "retry_count" in gateway
        throttle_metadata_complete = throttle_metadata_complete and "throttle_wait_seconds" in gateway
        retry_wait_metadata_complete = retry_wait_metadata_complete and "retry_wait_seconds" in gateway
        rpm_metadata_complete = rpm_metadata_complete and "max_rpm" in gateway
        if gateway.get("max_rpm") is not None:
            max_rpm_values.append(int(gateway["max_rpm"]))
        failures += int(summary.get("failure_count", 0) or 0)

    total_tokens = usage_totals["input_tokens"] + usage_totals["output_tokens"]
    cost_text = f"${estimated_cost:.6f}" if costs_known else "Not estimable (one or more model rates were unknown)."
    models = sorted(by_model)
    planner_models = sorted({m for (m, s) in by_model_source if s == "planner"})
    vision_models = sorted({m for (m, s) in by_model_source if s in {"vision", "creative_text"}})
    provider = "Google Gemini Developer API" if usage_totals["calls"] else "None"
    usage_suffix = "" if usage_coverage_complete else " (incomplete observed total)"
    retry_text = str(retry_count) if retry_metadata_complete else "Unknown (not recorded for all segments)"
    throttle_text = f"{throttle_wait:.2f} seconds" if throttle_metadata_complete else "Unknown (not recorded for all segments)"
    retry_wait_text = f"{retry_wait:.2f} seconds" if retry_wait_metadata_complete else "Unknown (not recorded for all segments)"
    rpm_text = f"{min(max_rpm_values)} calls/minute maximum" if rpm_metadata_complete and max_rpm_values else "Unknown (not recorded for all segments)"
    lines = [
        "# Model usage and cost report", "",
        "- Run mode: **AI-multimodal (quota-split full run)**",
        f"- Requests processed: **{request_count}**",
        f"- Planner model(s): {', '.join(f'`{m}`' for m in planner_models) or 'None recorded'}",
        f"- Vision model(s): {', '.join(f'`{m}`' for m in vision_models) or 'None recorded'}",
        f"- Provider: **{provider}**",
        f"- Usage metadata coverage: **{'complete' if usage_coverage_complete else 'incomplete'}**" + ("" if usage_coverage_complete else f"; missing fields in: {', '.join(usage_missing_segments)}"),
        f"- Model/API calls: **{usage_totals['calls']:,}{usage_suffix}**",
        f"- Input tokens: **{usage_totals['input_tokens']:,}{usage_suffix}**",
        f"- Cached input tokens: **{usage_totals['cached_input_tokens']:,}{usage_suffix}**",
        f"- Output tokens: **{usage_totals['output_tokens']:,}{usage_suffix}**",
        f"- Total tokens: **{total_tokens:,}{usage_suffix}**",
        f"- Average tokens per request: **{(total_tokens / request_count if request_count else 0):,.2f}{usage_suffix}**",
        f"- Estimated total cost: **{cost_text}**",
        f"- Estimated cost per request: **${estimated_cost / request_count:.8f}**" if costs_known and request_count else "- Estimated cost per request: **Not estimable**",
        f"- Request pacing: **{rpm_text}**",
        f"- Rate-limit/server retries: **{retry_text}**",
        f"- Time spent pacing: **{throttle_text}**",
        f"- Time spent retrying: **{retry_wait_text}**",
        f"- Agent execution failures recorded: **{failures}**",
        "", "## Per-model breakdown", "",
        "| Model | Calls | Input tokens | Cached input | Output tokens | Input $/1M | Cached $/1M | Output $/1M | Estimated cost (known segments only) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for model in models:
        d = by_model[model]
        lines.append(
            f"| `{model}` | {d['calls']} | {d['input_tokens']:,} | {d['cached_input_tokens']:,} | {d['output_tokens']:,} | "
            f"${d['input_rate_usd_per_million']:.4f} | ${d['cached_input_rate_usd_per_million']:.4f} | "
            f"${d['output_rate_usd_per_million']:.4f} | ${d['estimated_cost_usd']:.6f} |"
        )
    lines += ["", "## Usage details", "", "| Model | Source | Calls | Input tokens | Cached input | Output tokens |", "|---|---|---:|---:|---:|---:|"]
    for (model, source), d in sorted(by_model_source.items()):
        lines.append(f"| `{model}` | {source} | {d['calls']} | {d['input_tokens']:,} | {d['cached_input_tokens']:,} | {d['output_tokens']:,} |")
    lines += [
        "", "## Batch provenance", "",
        f"- Batch summaries included: **{len(summaries)}**",
        "- Counts and token totals are aggregated from the run summaries created by the actual API runs.",
        "- Failed 5xx attempts may consume provider quota even when they do not produce billable token usage; retry counts are reported separately.",
        "", "## Cost assumptions", "",
        "Default Gemini rates represent the configured free-tier assumptions for the run. Free-tier quotas and availability are project/model-specific and can change. Google states free-tier content may be used to improve its products. Image-token treatment, taxes and rate changes may affect invoices.",
        "", "This report aggregates actual usage objects from the two batch summaries; it does not estimate model calls or fabricate token counts.",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Merge two quota-split runs into the final 500-row submission.")
    parser.add_argument("--requests", type=Path, default=root / "dataset" / "marketing_requests.csv")
    parser.add_argument("--outputs", nargs="+", type=Path, required=True)
    parser.add_argument("--traces", nargs="+", type=Path, required=True)
    parser.add_argument("--summaries", nargs="+", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=root / "output.csv")
    parser.add_argument("--trace-output", type=Path, default=root / "code" / "traces" / "agent_traces.jsonl")
    parser.add_argument("--usage-report", type=Path, default=root / "code" / "evaluation" / "usage_report.md")
    args = parser.parse_args()

    if not (len(args.outputs) == len(args.traces) == len(args.summaries)):
        parser.error("Pass the same number of --outputs, --traces and --summaries files.")

    summary_path = args.trace_output.parent / "run_summary.json"
    ensure_fresh_paths([args.output, args.trace_output, args.usage_report, summary_path])

    req_header, requests = read_csv(args.requests)
    expected_ids = [str(row["case_id"]) for row in requests]
    all_rows: dict[str, dict[str, str]] = {}
    all_traces: dict[str, dict[str, Any]] = {}
    summaries = []
    for path in args.outputs:
        header, rows = read_csv(path)
        if header != COLUMNS:
            raise SystemExit(f"Unexpected output header in {path}: {header}")
        for row in rows:
            cid = str(row.get("case_id", ""))
            if not cid or cid in all_rows:
                raise SystemExit(f"Missing or duplicate case_id in output batch {path}: {cid}")
            all_rows[cid] = row
    for path in args.traces:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                item = json.loads(line)
                cid = str(item.get("case_id", ""))
                if not cid or cid in all_traces:
                    raise SystemExit(f"Missing or duplicate case_id in trace batch {path}: {cid}")
                all_traces[cid] = item
    for path in args.summaries:
        summaries.append(read_json(path))

    missing_outputs = [cid for cid in expected_ids if cid not in all_rows]
    extra_outputs = [cid for cid in all_rows if cid not in set(expected_ids)]
    missing_traces = [cid for cid in expected_ids if cid not in all_traces]
    extra_traces = [cid for cid in all_traces if cid not in set(expected_ids)]
    if missing_outputs or extra_outputs or missing_traces or extra_traces:
        raise SystemExit(
            f"Batch merge incomplete. Missing outputs={len(missing_outputs)}, extra outputs={len(extra_outputs)}, "
            f"missing traces={len(missing_traces)}, extra traces={len(extra_traces)}."
        )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(all_rows[cid] for cid in expected_ids)

    args.trace_output.parent.mkdir(parents=True, exist_ok=True)
    with args.trace_output.open("x", encoding="utf-8", newline="\n") as f:
        for cid in expected_ids:
            f.write(json.dumps(all_traces[cid], ensure_ascii=False, separators=(",", ":")) + "\n")

    write_usage_report(args.usage_report, summaries, len(expected_ids))
    total_usage = {"calls": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    total_failures = 0
    for summary in summaries:
        for key in total_usage:
            total_usage[key] += int((summary.get("usage", {}) or {}).get(key, 0) or 0)
        total_failures += int(summary.get("failure_count", 0) or 0)
    combined = {
        "started_at": min((s.get("started_at", "") for s in summaries), default=""),
        "completed_at": max((s.get("completed_at", "") for s in summaries), default=datetime.now(timezone.utc).isoformat()),
        "mode": "AI-multimodal-quota-split",
        "input_path": str(args.requests.resolve()),
        "output_path": str(args.output.resolve()),
        "request_count": len(expected_ids),
        "failure_count": total_failures,
        "usage": total_usage,
        "batch_summary_files": [str(p.resolve()) for p in args.summaries],
        "batches": len(summaries),
    }
    usage_complete = all(all(field in (summary.get("usage", {}) or {}) for field in USAGE_FIELDS) for summary in summaries)
    combined["usage_complete"] = usage_complete
    combined["usage_missing_segments"] = [
        str(summary.get("input_path") or summary.get("output_path") or f"segment-{i}")
        for i, summary in enumerate(summaries, start=1)
        if not all(field in (summary.get("usage", {}) or {}) for field in USAGE_FIELDS)
    ]
    if usage_complete:
        combined["usage"] = total_usage
    else:
        combined["usage"] = None
        combined["observed_usage_partial"] = total_usage
    with summary_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(combined, f, indent=2)
        f.write("\n")
    print(f"Merged {len(expected_ids)} requests into {args.output}")
    print(f"Merged {len(expected_ids)} traces into {args.trace_output}")
    print(f"Combined usage report: {args.usage_report}")
    print(f"Aggregate model calls: {total_usage['calls']}; failures: {total_failures}")
    return 0 if total_failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
