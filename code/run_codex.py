from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from marketing_agent.agent import MarketingBudgetAgent
from marketing_agent.codex_planner import CodexExecutionError, CodexPlanner
from marketing_agent.media_inspector import MediaInspector
from marketing_agent.repository import CampaignRepository
from marketing_agent.usage import UsageLedger

ROOT = Path(__file__).resolve().parents[1]
CODE = Path(__file__).resolve().parent
COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
           "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]


def _json_cell(value: Any) -> str:
    return json.dumps(value if value is not None else [], ensure_ascii=False, separators=(",", ":"))


def _write_usage(path: Path, ledger: UsageLedger, count: int, model: str) -> None:
    usage = ledger.aggregate()
    total = usage["input_tokens"] + usage["output_tokens"]
    lines = [
        "# Codex subscription usage report", "",
        "- Provider: **OpenAI Codex CLI using saved ChatGPT login**",
        f"- Model: `{model}`", f"- Completed requests: **{count}**",
        f"- Codex turns with usage events: **{usage['calls']}**",
        f"- Input tokens: **{usage['input_tokens']}**",
        f"- Cached input tokens: **{usage['cached_input_tokens']}**",
        f"- Output tokens: **{usage['output_tokens']}**", f"- Total observed tokens: **{total}**",
        f"- Average observed tokens per completed request: **{total / count:.2f}**" if count else "- Average observed tokens per completed request: **unavailable**",
        "- Separate per-token monetary cost: **not available from the Codex subscription event**",
        "- Remaining subscription allowance: **not exposed by the CLI; not estimated**",
        "", "Token totals include only usage returned in completed Codex turn events.",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def _write_csv_atomic(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as stream:
            temporary_path = Path(stream.name)
            writer = csv.DictWriter(stream, fieldnames=COLUMNS, lineterminator="\n")
            writer.writeheader()
            for row in rows:
                writer.writerow({**row, **{k: _json_cell(row.get(k, [])) for k in COLUMNS if k.endswith("_json")},
                                 "unallocated_budget_usd": f"{float(row.get('unallocated_budget_usd', 0)):.2f}"})
            stream.flush()
            os.fsync(stream.fileno())
        # On Windows, os.rename is atomic on the same volume and refuses to overwrite a destination.
        os.rename(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run campaign requests through the authenticated local Codex CLI.")
    parser.add_argument("--dataset-dir", type=Path, default=ROOT / "dataset")
    parser.add_argument("--input", type=Path, default=None)
    parser.add_argument("--start-index", type=int, default=0)
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--trace-path", type=Path, required=True)
    parser.add_argument("--usage-report", type=Path, required=True)
    parser.add_argument("--model", default="gpt-6-luna")
    args = parser.parse_args()
    started_at = datetime.now(timezone.utc).isoformat()
    dataset = args.dataset_dir.resolve()
    requests_path = args.input.resolve() if args.input else dataset / "marketing_requests.csv"
    output, trace_path, usage_path = (p.resolve() for p in (args.output, args.trace_path, args.usage_report))
    summary_path = trace_path.parent / "run_summary.json"
    state_path = trace_path.parent / "case_state.jsonl"
    destinations = [output, trace_path, usage_path, summary_path, state_path]
    if len({p.resolve() for p in destinations}) != len(destinations) or any(p.exists() for p in destinations):
        parser.error("Output, trace, usage and summary paths must be distinct and new.")
    if any(os.getenv(k) for k in ("OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")):
        # The subprocess also removes these values. Fail closed so this run's auth source is clear.
        print("ERROR: API-key environment variables are set. Unset them before using saved ChatGPT login.")
        return 2
    if shutil.which("codex") is None:
        print("ERROR: Codex CLI was not found on PATH.")
        return 2
    repo = CampaignRepository(dataset)
    requests = repo.load_requests(requests_path)
    start = max(0, args.start_index)
    selected = requests[start:start + max(0, args.limit)]
    if not selected:
        print("ERROR: Request slice is empty.")
        return 2
    ledger = UsageLedger()
    media = MediaInspector(dataset, None, args.model, ledger)
    planner = CodexPlanner(repo, media, args.model)
    agent = MarketingBudgetAgent(repo, planner)  # type: ignore[arg-type]
    rows = []
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    with trace_path.open("x", encoding="utf-8", newline="\n") as tf, state_path.open("x", encoding="utf-8", newline="\n") as sf:
        for request_index, request in enumerate(selected, start=start):
            fingerprint_payload = json.dumps(request.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            request_fingerprint = hashlib.sha256(fingerprint_payload.encode("utf-8")).hexdigest()
            state = {"case_id": request.case_id, "request_index": request_index,
                     "request_fingerprint": request_fingerprint, "state": "RUNNING",
                     "updated_at": datetime.now(timezone.utc).isoformat()}
            sf.write(json.dumps(state, separators=(",", ":")) + "\n")
            sf.flush()
            os.fsync(sf.fileno())
            try:
                row, trace = agent.run_case(request)
            except CodexExecutionError as exc:
                trace = exc.trace
                trace.setdefault("case_id", request.case_id)
                trace.update({"request_index": request_index, "request_fingerprint": request_fingerprint,
                              "case_state": exc.case_state})
                trace["error"] = str(exc)
                tf.write(json.dumps(trace, ensure_ascii=False, default=str, separators=(",", ":")) + "\n")
                tf.flush()
                os.fsync(tf.fileno())
                state.update({"state": trace["case_state"], "updated_at": datetime.now(timezone.utc).isoformat(),
                              "error": str(exc)})
                sf.write(json.dumps(state, separators=(",", ":")) + "\n")
                sf.flush()
                os.fsync(sf.fileno())
                repo.close()
                print(f"STOP: Codex failed for {request.case_id}; completed rows were not written as a segment CSV.")
                return 3
            trace["provider"] = "OpenAI Codex CLI (ChatGPT login)"
            trace["model"] = args.model
            trace.update({"request_index": request_index, "request_fingerprint": request_fingerprint,
                          "case_state": "COMPLETED"})
            rows.append(row)
            tf.write(json.dumps(trace, ensure_ascii=False, default=str, separators=(",", ":")) + "\n")
            tf.flush()
            os.fsync(tf.fileno())
            state.update({"state": "COMPLETED", "updated_at": datetime.now(timezone.utc).isoformat()})
            sf.write(json.dumps(state, separators=(",", ":")) + "\n")
            sf.flush()
            os.fsync(sf.fileno())
    _write_csv_atomic(output, rows)
    _write_usage(usage_path, planner.ledger, len(rows), args.model)
    summary = {"started_at": started_at, "completed_at": datetime.now(timezone.utc).isoformat(),
               "mode": "codex-cli-chatgpt-subscription", "provider": "OpenAI Codex CLI",
               "model": args.model, "input_path": str(requests_path), "output_path": str(output),
               "case_state_path": str(state_path),
               "request_count": len(rows), "failure_count": 0, "usage": planner.ledger.aggregate(),
               "estimated_cost": {"known": False, "total_usd": None},
               "subscription_remaining_usage": "not exposed by CLI"}
    with summary_path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(summary, f, indent=2); f.write("\n")
    repo.close()
    print(f"Generated {output} with {len(rows)} Codex-planned request(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
