from __future__ import annotations

import argparse
import csv
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Create a request CSV containing selected case IDs for safe reruns.")
    parser.add_argument("--ids", nargs="+", required=True, help="One or more case_id values")
    parser.add_argument("--input", type=Path, default=root / "dataset" / "marketing_requests.csv")
    parser.add_argument("--output", type=Path, default=root / "code" / "runtime_batches" / "selected_cases.csv")
    args = parser.parse_args()

    with args.input.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        headers = list(reader.fieldnames or [])
        rows = list(reader)
    wanted = set(args.ids)
    selected = [row for row in rows if str(row.get("case_id")) in wanted]
    found = {str(row.get("case_id")) for row in selected}
    missing = sorted(wanted - found)
    if missing:
        raise SystemExit(f"Unknown case IDs in input: {', '.join(missing)}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        writer.writerows(selected)
    print(f"Selected {len(selected)} requests -> {args.output}")
    print("Cases:", ", ".join(row["case_id"] for row in selected))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
