"""Exercise the private review CLI on team-authored field evidence."""

import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.database = self.directory / "reviews.sqlite"
        self.queue = self.directory / "queue.jsonl"
        self.item = dict(source_sha256="f" * 64, source_id="invented-1", split="validation",
                         field="total", printed=None, reason="missing", pdf="invented.pdf")
        self.queue.write_text(json.dumps(self.item) + "\n", encoding="utf-8")
        self.queue_before = self.queue.read_bytes()
        self.command = [sys.executable, str(Path(__file__).with_name("review.py").resolve()),
                        "--database", str(self.database), "--queue", str(self.queue),
                        "--source-sha256", self.item["source_sha256"], "--source-id", self.item["source_id"],
                        "--field", self.item["field"]]

    def run_command(self, *args):
        return subprocess.run([*self.command, *args], capture_output=True, text=True, timeout=30)

    def append(self, request="a", revision=0, value=None):
        args = ["append", "--request-id", request, "--expected-revision", str(revision),
                "--operator", "team-reviewer", "--page", "2", "--evidence", "Inspected gross amount"]
        args += ["--action", "correction", "--value-json", value] if value is not None else [
            "--action", "confirmed-as-printed"]
        return self.run_command(*args)

    def test_correction_and_idempotent_retry(self):
        self.assertEqual(json.loads(self.run_command("list").stdout), [])
        self.assertFalse(self.database.exists())
        self.assertEqual(self.append().returncode, 0)
        self.assertEqual(json.loads(self.append().stdout), {"revision": 1, "replayed": True})
        self.assertNotEqual(self.append("a", value="12.5").returncode, 0)
        self.assertNotEqual(self.append("b", value="12.5").returncode, 0)
        self.assertEqual(self.append("b", revision=1, value="12.5").returncode, 0)
        first, second = json.loads(self.run_command("list").stdout)
        self.assertEqual([first["value"], second["value"]], [None, 12.5])
        self.assertEqual(second["original"]["split"], "validation")
        self.assertIsNone(second["original"]["printed"])
        self.assertEqual(second["page"], 2)
        self.assertEqual(self.database.stat().st_mode & 0o077, 0)
        self.assertEqual(self.queue.read_bytes(), self.queue_before)

    def test_first_writers_compete_and_wrong_type_is_rejected(self):
        self.assertNotEqual(self.append(value='"twelve"').returncode, 0)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.append, ("x", "y")))
        self.assertEqual(sorted(r.returncode for r in results), [0, 2])
        self.assertIn("Stale revision", next(r.stderr for r in results if r.returncode))
        self.assertEqual(len(json.loads(self.run_command("list").stdout)), 1)
        self.assertEqual(self.queue.read_bytes(), self.queue_before)


if __name__ == "__main__":
    unittest.main()
