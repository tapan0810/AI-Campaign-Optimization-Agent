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


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def merge_usage(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    totals = {key: int(left.get(key, 0) or 0) + int(right.get(key, 0) or 0)
              for key in ("calls", "input_tokens", "cached_input_tokens", "output_tokens")}
    grouped: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {
        "calls": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0
    })
    for source in (left, right):
        for item in source.get("by_model_and_source", []) or []:
            key = (str(item.get("model", "unknown")), str(item.get("source", "planner")))
            for field in grouped[key]:
                grouped[key][field] += int(item.get(field, 0) or 0)
    totals["by_model_and_source"] = [
        {"model": model, "source": source, **values}
        for (model, source), values in sorted(grouped.items())
    ]
    return totals


def merge_cost(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    known = bool(left.get("known")) and bool(right.get("known"))
    total = None
    if known and left.get("total_usd") is not None and right.get("total_usd") is not None:
        total = round(float(left["total_usd"]) + float(right["total_usd"]), 6)
    else:
        known = False
    models: dict[str, dict[str, Any]] = {}
    for source in (left, right):
        for model, item in (source.get("by_model", {}) or {}).items():
            bucket = models.setdefault(model, {
                "calls": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0,
                "estimated_cost_usd": 0.0,
                "input_rate_usd_per_million": item.get("input_rate_usd_per_million", 0.0),
                "cached_input_rate_usd_per_million": item.get("cached_input_rate_usd_per_million", 0.0),
                "output_rate_usd_per_million": item.get("output_rate_usd_per_million", 0.0),
            })
            for field in ("calls", "input_tokens", "cached_input_tokens", "output_tokens"):
                bucket[field] += int(item.get(field, 0) or 0)
            bucket["estimated_cost_usd"] += float(item.get("estimated_cost_usd", 0.0) or 0.0)
    return {"known": known, "total_usd": total if known else None, "by_model": models}


def merge_gateway(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any] | None:
    if not left and not right:
        return None
    left, right = left or {}, right or {}
    rpm_values = [int(x["max_rpm"]) for x in (left, right) if x.get("max_rpm") is not None]
    return {
        "max_rpm": min(rpm_values) if rpm_values else None,
        "retry_count": int(left.get("retry_count", 0) or 0) + int(right.get("retry_count", 0) or 0),
        "throttle_wait_seconds": round(float(left.get("throttle_wait_seconds", 0) or 0) + float(right.get("throttle_wait_seconds", 0) or 0), 2),
        "retry_wait_seconds": round(float(left.get("retry_wait_seconds", 0) or 0) + float(right.get("retry_wait_seconds", 0) or 0), 2),
    }


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Replace selected batch rows and traces with their verified reruns.")
    parser.add_argument("--base-output", type=Path, required=True)
    parser.add_argument("--retry-output", type=Path, required=True)
    parser.add_argument("--base-trace", type=Path, required=True)
    parser.add_argument("--retry-trace", type=Path, required=True)
    parser.add_argument("--base-summary", type=Path, required=True)
    parser.add_argument("--retry-summary", type=Path, required=True)
    args = parser.parse_args()

    base_header, base_rows = read_csv(args.base_output)
    retry_header, retry_rows = read_csv(args.retry_output)
    if base_header != COLUMNS or retry_header != COLUMNS:
        raise SystemExit("Output CSV header does not match the official contract.")
    base_ids = [str(row.get("case_id", "")) for row in base_rows]
    retry_ids = [str(row.get("case_id", "")) for row in retry_rows]
    if len(set(base_ids)) != len(base_ids) or len(set(retry_ids)) != len(retry_ids):
        raise SystemExit("Duplicate case IDs found in an output file.")
    if not retry_ids or not set(retry_ids).issubset(set(base_ids)):
        raise SystemExit("Retry output must contain a non-empty subset of IDs from the base output.")
    replacements = {str(row["case_id"]): row for row in retry_rows}
    merged_rows = [replacements.get(str(row["case_id"]), row) for row in base_rows]
    with args.base_output.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(merged_rows)

    def read_traces(path: Path) -> dict[str, dict[str, Any]]:
        result = {}
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                item = json.loads(line)
                cid = str(item.get("case_id", ""))
                if not cid or cid in result:
                    raise SystemExit(f"Missing or duplicate trace case ID in {path}: {cid}")
                result[cid] = item
        return result

    base_traces = read_traces(args.base_trace)
    retry_traces = read_traces(args.retry_trace)
    if not set(retry_traces).issubset(set(base_traces)):
        raise SystemExit("Retry traces must contain a subset of case IDs from base traces.")
    old_failed = sum(1 for cid in retry_ids if base_traces.get(cid, {}).get("error"))
    base_traces.update(retry_traces)
    with args.base_trace.open("w", encoding="utf-8", newline="\n") as f:
        for cid in base_ids:
            f.write(json.dumps(base_traces[cid], ensure_ascii=False, separators=(",", ":")) + "\n")

    base_summary = json.loads(args.base_summary.read_text(encoding="utf-8"))
    retry_summary = json.loads(args.retry_summary.read_text(encoding="utf-8"))
    # A rerun replaces the earlier case result but its model usage still belongs in usage accounting.
    merged_summary = dict(base_summary)
    merged_summary["usage"] = merge_usage(base_summary.get("usage", {}), retry_summary.get("usage", {}))
    merged_summary["estimated_cost"] = merge_cost(base_summary.get("estimated_cost", {}), retry_summary.get("estimated_cost", {}))
    merged_summary["gemini_gateway"] = merge_gateway(base_summary.get("gemini_gateway"), retry_summary.get("gemini_gateway"))
    merged_summary["failure_count"] = max(0, int(base_summary.get("failure_count", 0) or 0) - old_failed) + int(retry_summary.get("failure_count", 0) or 0)
    merged_summary["completed_at"] = retry_summary.get("completed_at", datetime.now(timezone.utc).isoformat())
    merged_summary["replaced_case_reruns"] = sorted(retry_ids)
    merged_summary["total_case_executions"] = int(base_summary.get("request_count", len(base_ids)) or len(base_ids)) + int(retry_summary.get("request_count", len(retry_ids)) or len(retry_ids))
    args.base_summary.write_text(json.dumps(merged_summary, indent=2), encoding="utf-8")

    print(f"Replaced {len(retry_ids)} output rows and trace records in place:")
    for cid in retry_ids:
        print(" -", cid)
    print("Updated batch run summary with all original and retry model usage.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
