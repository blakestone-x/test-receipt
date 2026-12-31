"""Compare independently created, synthetic JUnit receipts through both public CLIs."""

from itertools import count
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples"
POLICY = EXAMPLES / "expected.json"
FULL = EXAMPLES / "full.xml"
REV = "a" * 40


class RerunTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.serial = count()
        self.failed = self.report("failure", '<testcase classname="Checkout" name="test_total">'
                                  '<failure>PRIVATE log</failure></testcase>')
        self.before = self.create("before", EXAMPLES / "partial.xml", self.failed, runner=1)

    def report(self, name, case):
        path = self.tmp / f"PRIVATE-{name}.xml"
        path.write_text(f'<testsuite name="cart">{case}</testsuite>', encoding="utf-8")
        return path

    def cli(self, script, *args):
        return subprocess.run([sys.executable, "-B", "-S", ROOT / script, *args],
                              cwd=self.tmp, capture_output=True, text=True, timeout=10)

    def create(self, side, *reports, runner=0, revision=REV, policy=POLICY):
        receipt = self.tmp / f"{side}-{next(self.serial)}.json"
        flags = [] if runner is None else ["--runner-exit", str(runner)]
        result = self.cli("test_receipt.py", "create", receipt, *reports, "--revision", revision,
                          "--expected", policy, *flags)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        args = [f"--{side}", receipt]
        for report in reports:
            args.extend([f"--{side}-report", report])
        return args + [f"--{side}-exit", str(runner or 0)]

    def compare(self, code, after, before=None):
        result = self.cli("compare_rerun.py", "--expected", POLICY, "--revision", REV,
                          *(before or self.before), *after)
        self.assertEqual(result.returncode, code, result.stderr)
        for marker in ("PRIVATE", "Checkout", "test_total", "test_empty", REV, "Traceback"):
            self.assertNotIn(marker, result.stdout + result.stderr)
        if code == 2:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr)
            return
        self.assertEqual(result.stderr, "")
        data = json.loads(result.stdout)
        self.assertEqual(data["schema"], "test-receipt-rerun/v1")
        self.assertEqual(set(data), {"schema", "before", "after", "transitions"})
        self.assertIs(data["after"]["pass"], code == 0)
        return data

    def test_two_passes_do_not_prove_the_failed_test_returned(self):
        fixed = self.compare(0, self.create("after", FULL))
        replacement = self.report("replacement", '<testcase classname="Checkout" name="PRIVATE-other"/>')
        swapped = self.compare(1, self.create("after", EXAMPLES / "partial.xml", replacement))
        self.assertEqual(fixed["before"], {
            "pass": False, "runner_exit": 1, "missing": 0, "unexpected": 0,
            "counts": {"passed": 1, "failures": 1, "errors": 0, "skipped": 0},
        })
        self.assertEqual(fixed["after"]["counts"]["passed"], 2)
        self.assertEqual(swapped["after"]["counts"], fixed["after"]["counts"])
        self.assertEqual((swapped["after"]["missing"], swapped["after"]["unexpected"]), (1, 1))
        for run, outcome in ((fixed, "passed"), (swapped, "missing")):
            self.assertEqual(run["transitions"], [
                {"before": "failures", "after": outcome, "count": 1},
                {"before": "passed", "after": "passed", "count": 1},
            ])

    def test_skipping_or_a_nonzero_runner_still_blocks(self):
        skipped = self.compare(1, self.create("after", EXAMPLES / "skipped.xml"))
        self.assertIn({"before": "failures", "after": "skipped", "count": 1}, skipped["transitions"])
        failed = self.compare(1, self.create("after", FULL, runner=7), self.create("before", FULL))
        self.assertEqual(failed["after"]["runner_exit"], 7)
        self.assertEqual(failed["transitions"], [{"before": "passed", "after": "passed", "count": 2}])

    def test_collection_error_is_not_an_expected_test_outcome(self):
        collection = self.report("collection", '<testcase classname="" name="test_total">'
                                 '<error message="collection failure"/></testcase>')
        data = self.compare(1, self.create("after", EXAMPLES / "partial.xml", collection))
        self.assertEqual(data["after"]["counts"]["errors"], 1)
        self.assertEqual(data["after"]["unexpected"], 0)
        self.assertIn({"before": "failures", "after": "missing", "count": 1}, data["transitions"])

    def test_both_receipts_must_verify_against_one_revision_and_policy(self):
        after = self.create("after", FULL)
        self.compare(2, after, self.create("before", FULL, revision="b" * 40))
        self.compare(2, self.create("after", FULL, runner=None))
        self.compare(2, after[:-2])
        self.compare(2, after, self.before[:-1] + ["0"])
        other = self.tmp / "policy.json"
        other.write_text('[["cart","Checkout","test_empty"]]', encoding="utf-8")
        self.compare(2, self.create("after", FULL, policy=other))
        receipt = after[1]
        receipt.write_text(json.dumps({**json.loads(receipt.read_bytes()), "pass": False}), encoding="utf-8")
        self.compare(2, after)
        self.failed.write_bytes(self.failed.read_bytes() + b"\n")
        self.compare(2, self.create("after", FULL))


if __name__ == "__main__":
    unittest.main()
