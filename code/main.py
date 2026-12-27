from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CODE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(CODE_DIR))

from marketing_agent.agent import MarketingBudgetAgent
from marketing_agent.gemini_gateway import GeminiQuotaStop, RateLimitedGeminiClient
from marketing_agent.media_inspector import MediaInspector
from marketing_agent.planner import LLMPlanner
from marketing_agent.repository import CampaignRepository
from marketing_agent.usage import UsageLedger

OUTPUT_COLUMNS = [
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
]


def ensure_new_run_paths(paths: list[Path]) -> None:
    resolved = [path.resolve() for path in paths]
    if len(set(resolved)) != len(resolved):
        raise FileExistsError("Run output, trace, usage report, and summary paths must be distinct.")
    existing = [path for path in resolved if path.exists()]
    if existing:
        raise FileExistsError("Refusing to overwrite run artifact(s): " + ", ".join(str(path) for path in existing))


def json_cell(value: Any) -> str:
    return json.dumps(value if value is not None else [], ensure_ascii=False, separators=(",", ":"))


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({
                "case_id": row.get("case_id", ""),
                "allocations_json": json_cell(row.get("allocations_json", [])),
                "unallocated_budget_usd": f"{float(row.get('unallocated_budget_usd', 0.0)):.2f}",
                "decision_metrics_json": json_cell(row.get("decision_metrics_json", [])),
                "creative_recommendations_json": json_cell(row.get("creative_recommendations_json", [])),
                "comparisons_json": json_cell(row.get("comparisons_json", [])),
                "evidence_refs_json": json_cell(row.get("evidence_refs_json", [])),
                "rationale": row.get("rationale", ""),
            })


def write_usage_report(path: Path, ledger: UsageLedger, request_count: int, model: str, vision_model: str, mode: str, gateway_stats: dict[str, Any] | None = None) -> None:
    aggregate = ledger.aggregate()
    cost = ledger.estimate_cost()
    total_tokens = aggregate["input_tokens"] + aggregate["output_tokens"]
    avg_tokens = total_tokens / request_count if request_count else 0.0
    cost_text = f"${cost['total_usd']:.6f}" if cost["known"] and cost["total_usd"] is not None else "Not estimable (model pricing is not configured)."
    lines = [
        "# Model usage and cost report", "",
        f"- Run mode: **{mode}**", f"- Requests processed: **{request_count}**",
        f"- Planner model: `{model}`", f"- Vision model: `{vision_model}`",
        f"- Provider: **Google Gemini Developer API**" if aggregate["calls"] else "- Provider: **None (offline smoke-test mode)**",
        f"- Model/API calls: **{aggregate['calls']}**",
        f"- Input tokens: **{aggregate['input_tokens']:,}**",
        f"- Cached input tokens: **{aggregate.get('cached_input_tokens', 0):,}**",
        f"- Output tokens: **{aggregate['output_tokens']:,}**",
        f"- Total tokens: **{total_tokens:,}**",
        f"- Average tokens per request: **{avg_tokens:,.2f}**",
        f"- Estimated total cost: **{cost_text}**",
        f"- Estimated cost per request: **${cost['total_usd'] / request_count:.8f}**" if cost["known"] and cost["total_usd"] is not None and request_count else "- Estimated cost per request: **Not estimable**",
        f"- Request pacing: **{gateway_stats.get('max_rpm')} calls/minute maximum**" if gateway_stats else "- Request pacing: **Not applicable (offline run)**",
        f"- Rate-limit retries: **{gateway_stats.get('retry_count')}**" if gateway_stats else "- Rate-limit retries: **0**",
        f"- Time spent pacing: **{gateway_stats.get('throttle_wait_seconds')} seconds**" if gateway_stats else "- Time spent pacing: **0 seconds**",
        f"- Time spent retrying: **{gateway_stats.get('retry_wait_seconds')} seconds**" if gateway_stats else "- Time spent retrying: **0 seconds**",
        "", "## Per-model breakdown", "",
    ]
    if cost["by_model"]:
        lines += ["| Model | Calls | Input tokens | Cached input | Output tokens | Input $/1M | Cached $/1M | Output $/1M | Estimated cost |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for name, d in cost["by_model"].items():
            lines.append(f"| `{name}` | {d['calls']} | {d['input_tokens']:,} | {d['cached_input_tokens']:,} | {d['output_tokens']:,} | ${d['input_rate_usd_per_million']:.4f} | ${d['cached_input_rate_usd_per_million']:.4f} | ${d['output_rate_usd_per_million']:.4f} | ${d['estimated_cost_usd']:.6f} |")
    else:
        lines.append("No model calls were made in this run.")
    lines += ["", "## Usage details", "", "| Model | Source | Calls | Input tokens | Cached input | Output tokens |", "|---|---|---:|---:|---:|---:|"]
    for item in aggregate["by_model_and_source"]:
        lines.append(f"| `{item['model']}` | {item['source']} | {item['calls']} | {item['input_tokens']:,} | {item.get('cached_input_tokens', 0):,} | {item['output_tokens']:,} |")
    lines += [
        "", "## Cost assumptions", "",
        "Default Gemini rates in this report represent the published free tier only. Free-tier availability and quotas are project/model-specific, can change, and may be exhausted. Google states that free-tier content may be used to improve its products. For a paid tier, set `MARKETING_INPUT_USD_PER_MILLION`, `MARKETING_CACHED_INPUT_USD_PER_MILLION`, and `MARKETING_OUTPUT_USD_PER_MILLION` to the rates applicable to the run before running. Image-token treatment, taxes and rate changes may affect invoices.",
        "", "This report is generated from the actual usage objects returned by the API. It does not estimate token counts or fabricate calls.",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evidence-grounded campaign allocation agent")
    parser.add_argument("--dataset-dir", type=Path, default=ROOT / "dataset")
    parser.add_argument("--input", type=Path, default=None, help="Defaults to dataset/marketing_requests.csv")
    parser.add_argument("--output", type=Path, default=ROOT / "output.csv")
    parser.add_argument("--start-index", type=int, default=0, help="Zero-based starting row in the scored request CSV (for quota-safe batches)")
    parser.add_argument("--limit", type=int, default=None, help="Optional request limit for development runs or quota-safe batches")
    parser.add_argument("--sample", action="store_true", help="Run the 37 worked sample requests instead of the scored CSV")
    parser.add_argument("--offline", action="store_true", help="Run deterministic smoke-test planner; not suitable as the scored AI submission")
    parser.add_argument("--no-vision", action="store_true", help="Disable visual model calls even when the API key is present")
    parser.add_argument("--trace-path", type=Path, default=CODE_DIR / "traces" / "agent_traces.jsonl")
    parser.add_argument("--usage-report", type=Path, default=CODE_DIR / "evaluation" / "usage_report.md")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    dataset_dir = args.dataset_dir.resolve()
    input_path = args.input.resolve() if args.input else dataset_dir / ("sample_marketing_requests.csv" if args.sample else "marketing_requests.csv")
    output_path = args.output.resolve()
    trace_path = args.trace_path.resolve()
    usage_path = args.usage_report.resolve()
    summary_path = trace_path.parent / "run_summary.json"
    try:
        ensure_new_run_paths([output_path, trace_path, usage_path, summary_path])
    except FileExistsError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not args.offline and not api_key:
        print("ERROR: GEMINI_API_KEY is not set. Create a key in Google AI Studio and set it in this CMD session, or use --offline only for a local smoke test.", file=sys.stderr)
        return 2

    model = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
    vision_model = os.getenv("GEMINI_VISION_MODEL", model)
    client = None
    if not args.offline:
        try:
            from google import genai
            raw_client = genai.Client(api_key=api_key)
            client = RateLimitedGeminiClient(raw_client)
        except Exception as exc:
            print(f"ERROR: Could not initialize Google Gen AI SDK: {exc}", file=sys.stderr)
            return 2

    ledger = UsageLedger()
    repo = CampaignRepository(dataset_dir)
    all_requests = repo.load_requests(input_path)
    start_index = max(0, int(args.start_index))
    requests = all_requests[start_index:]
    if args.limit is not None:
        requests = requests[: max(0, args.limit)]
    if start_index:
        print(f"Starting at request index {start_index} (zero-based) of {len(all_requests)}")
    if not requests:
        print(f"ERROR: No requests found in {input_path}", file=sys.stderr)
        return 2

    media_inspector = MediaInspector(dataset_dir, None if args.no_vision else client, vision_model, ledger)
    planner = LLMPlanner(repo, ledger, media_inspector, client, model)
    agent = MarketingBudgetAgent(repo, planner)
    rows: list[dict[str, Any]] = []
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "offline-smoke-test" if args.offline else ("AI-text-only" if args.no_vision else "AI-multimodal")
    started = datetime.now(timezone.utc).isoformat()
    failures = 0
    with trace_path.open("x", encoding="utf-8", newline="\n") as trace_file:
        for i, request in enumerate(requests, start=1):
            try:
                row, trace = agent.run_case(request)
            except GeminiQuotaStop as exc:
                print(f"STOP: {exc} Completed traces are preserved at {trace_path}; no incomplete output CSV was written.", file=sys.stderr, flush=True)
                repo.close()
                return 3
            except Exception as exc:
                failures += 1
                row = {
                    "case_id": request.case_id, "allocations_json": [], "unallocated_budget_usd": request.budget_usd,
                    "decision_metrics_json": [], "creative_recommendations_json": [], "comparisons_json": [],
                    "evidence_refs_json": [{"source_id": request.case_id, "detail": "Agent execution failed; budget left unallocated."}],
                    "rationale": f"Agent execution failed ({type(exc).__name__}); no spending was recommended. Review the trace and fix the error before submission.",
                }
                trace = {"case_id": request.case_id, "error": repr(exc), "offline_mode": args.offline}
            rows.append(row)
            trace_file.write(json.dumps(trace, ensure_ascii=False, default=str, separators=(",", ":")) + "\n")
            trace_file.flush()
            if i == 1 or i % 25 == 0 or i == len(requests):
                print(f"Processed {i}/{len(requests)} requests | model calls={ledger.aggregate()['calls']} | failures={failures}")
    write_csv(output_path, rows)
    gateway_stats = client.stats() if isinstance(client, RateLimitedGeminiClient) else None
    write_usage_report(usage_path, ledger, len(requests), model, vision_model, mode, gateway_stats)
    summary = {
        "started_at": started,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "input_path": str(input_path),
        "output_path": str(output_path),
        "request_count": len(requests),
        "failure_count": failures,
        "usage": ledger.aggregate(),
        "estimated_cost": ledger.estimate_cost(),
        "gemini_gateway": gateway_stats,
    }
    with summary_path.open("x", encoding="utf-8", newline="\n") as summary_file:
        json.dump(summary, summary_file, indent=2)
        summary_file.write("\n")
    repo.close()
    print(f"Generated {output_path} ({len(rows)} rows); failures={failures}")
    print(f"Trace: {trace_path}")
    print(f"Usage report: {usage_path}")
    if isinstance(client, RateLimitedGeminiClient):
        stats = client.stats()
        print(f"Gemini rate control: max_rpm={stats['max_rpm']} retries={stats['retry_count']} "
              f"throttle_wait={stats['throttle_wait_seconds']}s retry_wait={stats['retry_wait_seconds']}s")
    if args.offline:
        print("WARNING: --offline is only for smoke tests; run without --offline and with GEMINI_API_KEY for the scored AI agent.")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
