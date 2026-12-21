"""Exercise the actual offline Actions attempt comparison CLI."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent
FIXTURE = ROOT / "examples" / "actions-attempt"


class AttemptCli(unittest.TestCase):
    def run_cli(self, older, latest, *opts):
        return subprocess.run(
            [sys.executable, str(ROOT / "actions_attempt_receipt.py"), str(older), str(latest),
             "--older-attempt", "1", "--latest-attempt", "2", *opts],
            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=10,
        )

    def test_default_and_explicit_handoff_leave_inputs_unchanged(self):
        older, latest = (FIXTURE / f"{side}.json" for side in ("older", "latest"))
        before = [p.read_bytes() for p in (older, latest)]
        default = self.run_cli(older, latest, "--json")
        self.assertEqual(default.returncode, 0, default.stderr)
        report = json.loads(default.stdout)
        self.assertEqual(report, {
            "schema": "test-receipt-actions-attempt/v1",
            "older": {"attempt": 1, "jobs": 3, "job_attempt_fields": 3},
            "latest_supplied": {"attempt": 2, "jobs": 4, "job_attempt_fields": 4},
            "display_label_counts": {
                "both_same_label": 1, "older_only": 1, "latest_only": 1, "ambiguous": 1,
            },
            "labels": None,
        })
        self.assertNotIn("Linux", default.stdout)
        out = self.run_cli(older, latest, "--json", "--show-jobs")
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = {row["label"]: row for row in json.loads(out.stdout)["labels"]}
        self.assertEqual(rows["Test (Linux)"]["group"], "older_only")
        self.assertEqual(rows["Test (Linux)"]["latest_supplied"], [])
        self.assertEqual(rows["Test (Windows)"]["group"], "both_same_label")
        self.assertEqual(rows["Test (Windows)"]["older"][0]["conclusion"], "failure")
        self.assertEqual(rows["Test (Windows)"]["latest_supplied"][0]["conclusion"], "success")
        self.assertEqual(rows["Package"]["group"], "ambiguous")
        self.assertEqual(len(rows["Package"]["latest_supplied"]), 2)
        self.assertIsNone(rows["Artifact check"]["latest_supplied"][0]["conclusion"])
        text = self.run_cli(older, latest)
        self.assertNotIn("Linux", text.stdout)
        self.assertIn("1 older only", text.stdout)
        self.assertIn("No job identity", text.stdout)
        self.assertEqual([p.read_bytes() for p in (older, latest)], before)

    def test_reject_incomplete_mixed_and_wrong_attempt_inputs(self):
        older = FIXTURE / "older.json"
        original = (FIXTURE / "latest.json").read_text()
        cases = (
            ('"total_count": 4', '"total_count": 8', "one complete"),
            ('"run_attempt": 2', '"run_attempt": 1', "disagrees"),
            ('"run_id": 707', '"run_id": 709', "mixed run"),
            ('"id": 4', '"id": 1', "both supposed attempts"),
            ('"id": 4', '"id": 5', "duplicate job ID"),
            ('"run_id": 707', '"run_id": 707, "run_id": 709', "bounded UTF-8"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            latest = Path(tmp) / "latest.json"
            for old, new, expected in cases:
                with self.subTest(expected=expected):
                    latest.write_text(original.replace(old, new, 1))
                    before = latest.read_bytes()
                    result = self.run_cli(older, latest, "--json")
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, "")
                    self.assertIn(expected, result.stderr)
                    self.assertEqual(latest.read_bytes(), before)

    def test_order_is_deterministic_and_conclusions_do_not_drive_labels(self):
        older = FIXTURE / "older.json"
        data = json.loads((FIXTURE / "latest.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            latest = Path(tmp) / "latest.json"
            latest.write_text(json.dumps(data))
            first = self.run_cli(older, latest, "--json", "--show-jobs")
            data["jobs"].reverse()
            latest.write_text(json.dumps(data))
            reordered = self.run_cli(older, latest, "--json", "--show-jobs")
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(reordered.stdout, first.stdout)
            for job in data["jobs"]:
                job.pop("run_attempt")
                job["conclusion"] = "cancelled"
            latest.write_text(json.dumps(data))
            stripped = self.run_cli(older, latest, "--json")
            self.assertEqual(stripped.returncode, 0, stripped.stderr)
            report = json.loads(stripped.stdout)
            self.assertEqual(report["latest_supplied"]["job_attempt_fields"], 0)
            self.assertEqual(report["display_label_counts"], json.loads(first.stdout)["display_label_counts"])
