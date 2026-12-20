"""Exercise the exact command used by the GitLab copy-in recipe."""

from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
REVISION = "a" * 40


@unittest.skipUnless(find_spec("pytest") is not None, "example requires existing pytest")
class GitLabRecipeTest(unittest.TestCase):
    def test_gate_status_and_saved_original_evidence(self):
        for scenario, runner, outcome, missing in (
            ("complete", 0, 0, 0), ("deselected", 0, 1, 1),
            ("missing-xml", 0, 2, None), ("collection-error", 2, 1, 2),
        ):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                def run(script, *args):
                    return subprocess.run(
                        [sys.executable, ROOT / script, *args], cwd=tmp,
                        capture_output=True, encoding="utf-8", timeout=25,
                    )

                recipe = "examples/gitlab_gate.py"
                switches = () if scenario == "complete" else ("--scenario", scenario)
                args = ("--revision", REVISION, *switches)
                result = run(recipe, *args)
                self.assertEqual(result.returncode, outcome, result.stdout + result.stderr)
                self.assertIn(f"pytest exit: {runner}\n", result.stdout)
                output = Path(tmp, "test-receipt-artifacts")
                xml, receipt = output / "run.xml", output / "run.json"
                self.assertEqual((output / "runner-exit.txt").read_text().strip(), str(runner))
                expected = output / "expected.json"
                if scenario == "missing-xml":
                    self.assertIn("NO CURRENT XML; no receipt", result.stderr)
                    self.assertFalse(xml.exists())
                    self.assertFalse(receipt.exists())
                else:
                    saved = json.loads(receipt.read_text())
                    self.assertEqual(saved["runner_exit"], runner)
                    self.assertEqual(saved["missing"], missing)
                    self.assertIs(saved["pass"], outcome == 0)
                    verify = ("verify", receipt, xml, "--expected", expected,
                              "--revision", REVISION, "--runner-exit")
                    original = run("test_receipt.py", *verify, str(runner))
                    self.assertEqual(original.returncode, outcome, original.stdout + original.stderr)
                    altered = run("test_receipt.py", *verify, str(4 if runner == 0 else 0))
                    self.assertEqual(altered.returncode, 1)
                    self.assertIn("MISMATCH:", altered.stderr)
                    self.assertIn("runner_exit", altered.stderr)

                original_bytes = {item.name: item.read_bytes() for item in output.iterdir()}
                repeated = run(recipe, *args)
                self.assertEqual(repeated.returncode, 2)
                self.assertIn("fresh artifact directory", repeated.stderr)
                self.assertEqual({item.name: item.read_bytes() for item in output.iterdir()},
                                 original_bytes)
