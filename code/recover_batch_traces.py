from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


OUTPUT_COLUMNS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]
JSON_COLUMNS = {
    "allocations_json",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
}


class RecoveryError(ValueError):
    """Raised when traces cannot be safely recovered into a contract CSV."""


def _read_expected_ids(requests_path: Path, expected_count: int, request_offset: int = 0) -> list[str]:
    with requests_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if "case_id" not in (reader.fieldnames or []):
            raise RecoveryError(f"Request file has no case_id column: {requests_path}")
        ids = [str(row.get("case_id") or "") for row in reader]
    if request_offset < 0 or expected_count < 0:
        raise RecoveryError("Request offset and expected count must be nonnegative.")
    if len(ids) < request_offset + expected_count:
        raise RecoveryError(f"Request file has {len(ids)} rows; need slice [{request_offset}:{request_offset + expected_count}].")
    selected = ids[request_offset:request_offset + expected_count]
    duplicates = sorted(case_id for case_id, count in Counter(selected).items() if count > 1)
    if any(not case_id for case_id in selected) or duplicates:
        raise RecoveryError(f"Expected request prefix has blank or duplicate IDs: {duplicates}")
    return selected


def _validate_row(row: Any, trace_case_id: str, line_number: int) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise RecoveryError(f"Trace line {line_number}: output_row must be an object.")
    if list(row.keys()) != OUTPUT_COLUMNS:
        raise RecoveryError(
            f"Trace line {line_number}: output_row columns/order differ from contract; "
            f"expected {OUTPUT_COLUMNS}, got {list(row.keys())}."
        )
    if not isinstance(row["case_id"], str) or not row["case_id"] or row["case_id"] != trace_case_id:
        raise RecoveryError(f"Trace line {line_number}: output_row case_id is blank or differs from trace case_id.")
    for column in JSON_COLUMNS:
        value = row[column]
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            raise RecoveryError(f"Trace line {line_number}: {column} must be an array of objects.")
    amount = row["unallocated_budget_usd"]
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount):
        raise RecoveryError(f"Trace line {line_number}: unallocated_budget_usd must be a finite number.")
    if not isinstance(row["rationale"], str):
        raise RecoveryError(f"Trace line {line_number}: rationale must be a string.")
    return row


def _csv_row(row: dict[str, Any]) -> dict[str, str]:
    """Apply the same cell serialization and numeric formatting as code/main.py."""
    result: dict[str, str] = {}
    for column in OUTPUT_COLUMNS:
        value = row[column]
        if column in JSON_COLUMNS:
            result[column] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        elif column == "unallocated_budget_usd":
            result[column] = f"{float(value):.2f}"
        else:
            result[column] = value
    return result


def _usage_manifest(records: list[dict[str, Any]]) -> dict[str, Any]:
    usage_records = [
        {"case_id": record["case_id"], "llm_usage": record["llm_usage"]}
        for record in records
        if isinstance(record.get("llm_usage"), dict)
    ]
    missing = [record["case_id"] for record in records if not isinstance(record.get("llm_usage"), dict)]
    metric_names = ("calls", "input_tokens", "cached_input_tokens", "output_tokens")
    snapshots = [record["llm_usage"] for record in usage_records]
    numeric_snapshots = [
        {key: value for key in metric_names if isinstance((value := snapshot.get(key)), int) and not isinstance(value, bool)}
        for snapshot in snapshots
    ]
    monotonic = all(
        all(current.get(key, 0) >= previous.get(key, 0) for key in metric_names)
        for previous, current in zip(numeric_snapshots, numeric_snapshots[1:])
    )
    complete_final_snapshot = bool(snapshots) and all(key in numeric_snapshots[-1] for key in metric_names)
    totals = numeric_snapshots[-1] if complete_final_snapshot and monotonic else None
    by_model_source: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {key: 0 for key in metric_names}
    )
    if totals is not None:
        for item in snapshots[-1].get("by_model_and_source", []):
            if not isinstance(item, dict):
                continue
            key = (str(item.get("model", "unknown")), str(item.get("source", "unknown")))
            for field in metric_names:
                value = item.get(field)
                if isinstance(value, int) and not isinstance(value, bool):
                    by_model_source[key][field] += value
        # Verify that the final per-source breakdown reconciles to the final
        # cumulative totals. Never silently publish partial/mismatched usage.
        if any(sum(values[field] for values in by_model_source.values()) != totals[field] for field in metric_names):
            totals = None
            by_model_source.clear()
    return {
        "usage_records_present": len(usage_records),
        "usage_records_missing_case_ids": missing,
        "aggregation_semantics": "last cumulative llm_usage snapshot; trace usage is a shared run-level ledger snapshot, not a per-case delta",
        "observed_usage_totals": totals,
        "totals_cover_all_recovered_rows": len(usage_records) == len(records) and monotonic and totals is not None,
        "usage_snapshots_monotonic": monotonic,
        "observed_usage_by_model_and_source": [
            {"model": model, "source": source, **values}
            for (model, source), values in sorted(by_model_source.items())
        ],
        "usage_metadata_by_case": usage_records,
    }


def _recovered_run_summary(trace_path: Path, output_path: Path, records: list[dict[str, Any]], usage: dict[str, Any]) -> dict[str, Any]:
    totals = usage["observed_usage_totals"]
    return {
        "mode": "AI-multimodal-recovered-from-cumulative-traces",
        "input_path": str(trace_path),
        "output_path": str(output_path),
        "request_count": len(records),
        "failure_count": sum(bool(record.get("error")) for record in records),
        "usage": ({**totals, "by_model_and_source": usage["observed_usage_by_model_and_source"]}
                  if usage["totals_cover_all_recovered_rows"] and totals is not None else {}),
        "estimated_cost": {"known": False, "total_usd": None, "by_model": {}},
        "metadata_note": "Usage is the final cumulative shared-ledger snapshot in this trace segment, validated for monotonicity and model/source reconciliation. Cost, timestamps, retries and pacing are unavailable and not estimated.",
    }


def recover(
    trace_path: Path,
    requests_path: Path,
    output_path: Path,
    manifest_path: Path,
    expected_count: int = 73,
    verify_existing_output: bool = False,
    request_offset: int = 0,
    summary_path: Path | None = None,
) -> dict[str, Any]:
    if summary_path is None:
        summary_path = manifest_path.with_name(manifest_path.stem + "_run_summary.json")
    if output_path.exists():
        if not verify_existing_output:
            raise RecoveryError(f"Refusing to overwrite existing recovery CSV: {output_path}")
    if manifest_path.exists():
        raise RecoveryError(f"Refusing to overwrite existing recovery manifest: {manifest_path}")
    if summary_path.exists():
        raise RecoveryError(f"Refusing to overwrite existing recovery summary: {summary_path}")

    expected_ids = _read_expected_ids(requests_path, expected_count, request_offset)
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    duplicates: list[str] = []
    unexpected: list[str] = []
    with trace_path.open("r", encoding="utf-8") as f:
        for line_number, line in enumerate(f, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RecoveryError(f"Trace line {line_number}: invalid JSON: {exc}") from exc
            if not isinstance(record, dict):
                raise RecoveryError(f"Trace line {line_number}: trace record must be an object.")
            case_id = record.get("case_id")
            if not isinstance(case_id, str) or not case_id:
                raise RecoveryError(f"Trace line {line_number}: missing or invalid trace case_id.")
            if case_id in seen:
                duplicates.append(case_id)
                continue
            seen.add(case_id)
            if case_id not in set(expected_ids):
                unexpected.append(case_id)
            records.append({"case_id": case_id, "row": _validate_row(record.get("output_row"), case_id, line_number), "trace": record})

    actual_ids = [record["case_id"] for record in records]
    counts = Counter(actual_ids)
    missing = [case_id for case_id in expected_ids if case_id not in counts]
    duplicate_ids = sorted(set(duplicates) | {case_id for case_id, count in counts.items() if count > 1})
    order_matches = actual_ids == expected_ids
    if missing or duplicate_ids or unexpected or not order_matches:
        raise RecoveryError(
            "Trace case coverage does not exactly match the requested prefix: "
            f"missing={missing}, duplicates={duplicate_ids}, unexpected={unexpected}, ordered_match={order_matches}."
        )

    expected_csv_rows = [_csv_row(record["row"]) for record in records]
    if output_path.exists():
        with output_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            existing_rows = list(reader)
            if list(reader.fieldnames or []) != OUTPUT_COLUMNS or existing_rows != expected_csv_rows:
                raise RecoveryError(f"Existing CSV differs from trace recovery; refusing to modify: {output_path}")
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("x", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(expected_csv_rows)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    usage = _usage_manifest([record["trace"] for record in records])
    manifest = {
        "recovered_row_count": len(records),
        "ordered_case_ids": actual_ids,
        "unique_case_id_count": len(set(actual_ids)),
        "missing_case_ids": missing,
        "duplicate_case_ids": duplicate_ids,
        "unexpected_case_ids": unexpected,
        "matches_first_batch_02_requests": request_offset == 0 and order_matches,
        "request_offset": request_offset,
        "matches_requested_request_slice": order_matches,
        "expected_request_count": expected_count,
        "expected_request_prefix_count": expected_count,
        "trace_path": str(trace_path),
        "recovered_csv_path": str(output_path),
        "usage_metadata": usage,
        "run_summary_path": str(summary_path),
    }
    with manifest_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
        f.write("\n")
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    with summary_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(_recovered_run_summary(trace_path, output_path, [record["trace"] for record in records], usage), f, ensure_ascii=False, indent=2)
        f.write("\n")
    return manifest


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Recover completed output rows from persisted agent traces without API calls.")
    parser.add_argument("--traces", type=Path, default=root / "code" / "traces" / "batch_02" / "agent_traces.jsonl")
    parser.add_argument("--requests", type=Path, default=root / "code" / "runtime_batches" / "requests_batch_02.csv")
    parser.add_argument("--output", type=Path, default=root / "output_batch_02_recovered_73.csv")
    parser.add_argument("--manifest", type=Path, default=root / "batch_02_recovery_manifest.json")
    parser.add_argument("--summary", type=Path, default=None)
    parser.add_argument("--expected-count", type=int, default=73)
    parser.add_argument("--request-offset", type=int, default=0, help="Zero-based offset in --requests for safely recovering a later contiguous segment.")
    parser.add_argument("--verify-existing-output", action="store_true", help="Verify an existing CSV against the trace without overwriting it; useful for producing a corrected manifest.")
    args = parser.parse_args()
    manifest = recover(
        args.traces, args.requests, args.output, args.manifest,
        args.expected_count, args.verify_existing_output, args.request_offset, args.summary,
    )
    print(json.dumps({key: manifest[key] for key in (
        "recovered_row_count", "unique_case_id_count", "missing_case_ids", "duplicate_case_ids",
        "unexpected_case_ids", "matches_first_batch_02_requests",
    )}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
