from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = ROOT / "code"
sys.path.insert(0, str(CODE))

from main import ensure_new_run_paths


class MainOutputSafetyTests(unittest.TestCase):
    def test_fresh_distinct_paths_are_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ensure_new_run_paths([root / "output.csv", root / "trace.jsonl", root / "usage.md", root / "summary.json"])

    def test_existing_destination_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp) / "trace.jsonl"
            existing.write_text("original", encoding="utf-8")
            with self.assertRaisesRegex(FileExistsError, "Refusing to overwrite"):
                ensure_new_run_paths([existing])
            self.assertEqual(existing.read_text(encoding="utf-8"), "original")

    def test_duplicate_destination_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "same"
            with self.assertRaisesRegex(FileExistsError, "must be distinct"):
                ensure_new_run_paths([path, path.parent / "." / path.name])


if __name__ == "__main__":
    unittest.main()
