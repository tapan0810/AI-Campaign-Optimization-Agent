from __future__ import annotations

import argparse
import csv
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Create quota-safe CSV input slices without modifying dataset files.")
    parser.add_argument("--requests", type=Path, default=root / "dataset" / "marketing_requests.csv")
    parser.add_argument("--first-batch-size", type=int, default=150)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent / "runtime_batches")
    args = parser.parse_args()

    if args.first_batch_size <= 0:
        parser.error("--first-batch-size must be positive")

    with args.requests.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        rows = list(reader)
    if not fieldnames or not rows:
        raise SystemExit("Request CSV is empty or has no header.")
    if len(rows) != 500:
        raise SystemExit(f"Expected 500 scored requests; found {len(rows)}. Refusing to create batch files.")
    if args.first_batch_size >= len(rows):
        raise SystemExit("First batch size must leave at least one request for the second batch.")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    batches = [rows[:args.first_batch_size], rows[args.first_batch_size:]]
    paths = []
    for idx, batch in enumerate(batches, start=1):
        path = args.output_dir / f"requests_batch_{idx:02d}.csv"
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
            writer.writeheader()
            writer.writerows(batch)
        paths.append(path)
        print(f"Batch {idx}: {len(batch)} requests -> {path}")

    print(f"Created {len(rows)} requests in two batches. Original dataset was not modified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
