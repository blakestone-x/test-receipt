"""End-to-end checks against the public CLI; no project checkout required."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_receipt

ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples"
FULL = EXAMPLES / "full.xml"
POLICY = EXAMPLES / "expected.json"
REV = "a" * 40


class ReceiptTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.receipt = self.tmp / "receipt.json"

    def put(self, content, name="report.xml"):
        path = self.tmp / name
        path.write_text(content, encoding="utf-8")
        return path

    def cli(self, code, *reports, action="create", rev=REV, expected=POLICY):
        return self.raw_cli(code, action, self.receipt, *(reports or [FULL]),
                            "--revision", rev, "--expected", expected)

    def raw_cli(self, code, *args):
        result = subprocess.run(
            [sys.executable, ROOT / "test_receipt.py", *args],
            cwd=self.tmp, capture_output=True, text=True, timeout=10,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, code, output)
        self.assertNotIn("Traceback", output)
        return output

    def verify_json(self, report=FULL, *extra, rev=REV, expected=POLICY):
        return subprocess.run(
            [sys.executable, ROOT / "test_receipt.py", "verify", self.receipt, report,
             "--json", "--revision", rev, "--expected", expected, *extra],
            cwd=self.tmp, capture_output=True, text=True, timeout=10,
        )

    def test_verify_json_returns_only_redacted_verified_outcome(self):
        self.cli(0, FULL)
        before = self.receipt.read_bytes()
        output = self.verify_json()
        self.assertEqual((output.returncode, output.stderr), (0, ""))
        self.assertEqual(json.loads(output.stdout), {
            "schema": "test-receipt-verification/v1",
            "outcome": "verified_pass",
            "counts": {"passed": 2, "failures": 0, "errors": 0, "skipped": 0},
            "missing": 0, "unexpected": 0, "runner_exit": None,
        })
        self.assertEqual(self.receipt.read_bytes(), before)
        self.assertEqual(self.cli(0, FULL, action="verify"),
                         "PASS passed=2 failures=0 errors=0 skipped=0 missing=0 unexpected=0\n")

    def test_verify_json_distinguishes_verified_block_from_mismatch(self):
        self.raw_cli(1, "create", self.receipt, FULL,
                     "--revision", REV, "--expected", POLICY, "--runner-exit", "7")
        output = self.verify_json(FULL, "--runner-exit", "7")
        self.assertEqual((output.returncode, output.stderr), (1, ""))
        verified = json.loads(output.stdout)
        self.assertEqual((verified["outcome"], verified["runner_exit"]), ("verified_block", 7))
        mismatch = self.verify_json(FULL, "--runner-exit", "0")
        self.assertEqual((mismatch.returncode, mismatch.stdout), (1, ""))
        self.assertIn("MISMATCH:", mismatch.stderr)
        invalid = self.verify_json()
        self.assertEqual((invalid.returncode, invalid.stdout), (2, ""))
        self.assertIn("INVALID:", invalid.stderr)

    def test_verify_json_disallows_create_and_identity_output(self):
        self.raw_cli(2, "create", self.receipt, FULL,
                     "--revision", REV, "--expected", POLICY, "--json")
        self.assertFalse(self.receipt.exists())
        self.cli(0, FULL)
        output = self.verify_json(FULL, "--show-identities")
        self.assertEqual((output.returncode, output.stdout), (2, ""))
        self.assertIn("--show-identities", output.stderr)

    def create_with_fault(self):
        argv = [str(ROOT / "test_receipt.py"), "create", str(self.receipt), str(FULL),
                "--revision", REV, "--expected", str(POLICY)]
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.argv", argv), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(test_receipt.main(), 2)
        self.assertEqual(out.getvalue(), "")
        return err.getvalue()

    def test_serialization_failure_does_not_reserve_output(self):
        dumps = json.dumps

        def fail_receipt(obj, **kwargs):
            if isinstance(obj, dict) and obj.get("schema") == "test-receipt/v1":
                raise ValueError("synthetic serialization failure")
            return dumps(obj, **kwargs)

        with patch("test_receipt.json.dumps", side_effect=fail_receipt):
            self.assertIn("serialization failure", self.create_with_fault())
        self.assertFalse(self.receipt.exists())
        self.cli(0)

    def test_write_or_close_failure_leaves_path_alone_and_explains_retry(self):
        open_path = Path.open
        for fail_on in ("write", "close"):
            with self.subTest(fail_on=fail_on):
                self.receipt = self.tmp / f"{fail_on}.json"

                class FailedOutput:
                    def __init__(inner, stream):
                        inner.stream = stream

                    def __enter__(inner):
                        return inner

                    def write(inner, text):
                        if fail_on == "write":
                            inner.stream.write(text[:1])
                            raise OSError("synthetic write failure")
                        return inner.stream.write(text)

                    def __exit__(inner, *args):
                        inner.stream.close()
                        if fail_on == "close":
                            raise OSError("synthetic close failure")

                def open_file(path, mode="r", **kwargs):
                    stream = open_path(path, mode, **kwargs)
                    if path == self.receipt and mode == "x":
                        return FailedOutput(stream)
                    return stream

                with patch.object(Path, "open", open_file):
                    message = self.create_with_fault()
                self.assertIn("may be incomplete", message)
                self.assertIn("retry create with a new filename", message)
                before = self.receipt.read_bytes()
                self.cli(2)
                self.assertEqual(self.receipt.read_bytes(), before)
                if fail_on == "write":
                    self.assertEqual(before, b"{")
                    self.cli(2, action="verify")
                else:
                    self.cli(0, action="verify")
                self.receipt = self.tmp / f"retry-{fail_on}.json"
                self.cli(0)
                self.cli(0, action="verify")

    def test_opt_in_identity_details_are_exact_sorted_and_never_saved(self):
        report = self.put("""<testsuites><testsuite name="pytest" tests="2">
            <testcase classname="test_cards" name="test_z"/>
            <testcase classname="test_cards" name="test_a[&quot;one&quot;]"/>
            </testsuite></testsuites>""")
        expected = self.put(json.dumps([
            ["pytest", "test_cards", "test_z_missing"],
            ["pytest", "test_cards", "test_a_missing"],
        ]), "policy.json")
        args = (report, "--revision", REV, "--expected", expected)
        plain = self.raw_cli(1, "create", self.receipt, *args)
        self.assertNotIn("test_cards", plain)
        details = self.tmp / "details.json"
        with_details = self.raw_cli(1, "create", details, *args, "--show-identities")
        self.assertEqual(with_details.splitlines(), plain.splitlines() + [
            'MISSING ["pytest", "test_cards", "test_a_missing"]',
            'MISSING ["pytest", "test_cards", "test_z_missing"]',
            'UNEXPECTED ' + json.dumps(["pytest", "test_cards", 'test_a["one"]']),
            'UNEXPECTED ["pytest", "test_cards", "test_z"]',
        ])
        self.assertEqual(self.receipt.read_bytes(), details.read_bytes())
        self.assertNotIn(b"test_cards", details.read_bytes())
        self.assertEqual(self.raw_cli(1, "verify", details, *args, "--show-identities"),
                         with_details)
        mismatch = self.raw_cli(1, "verify", details, report, "--revision", "b" * 40,
                                "--expected", expected, "--show-identities")
        self.assertEqual(mismatch, "MISMATCH: revision\n")

    def test_identity_details_do_not_print_for_invalid_or_duplicate_input(self):
        xml = FULL.read_text()
        for invalid in ("<testsuite", xml.replace("test_total", "test_empty")):
            report = self.put(invalid)
            output = self.raw_cli(2, "create", self.receipt, report, "--revision", REV,
                                  "--expected", POLICY, "--show-identities")
            self.assertIn("INVALID:", output)
            self.assertNotIn("MISSING ", output)
            self.assertNotIn("UNEXPECTED ", output)
            self.assertFalse(self.receipt.exists())

    def test_identity_details_do_not_count_collection_errors_as_test_cases(self):
        report = self.put("""<testsuites><testsuite name="pytest" tests="1" errors="1">
            <testcase classname="" name="test_module">
              <error message="collection failure"/>
            </testcase></testsuite></testsuites>""")
        expected = self.put('[["pytest","test_module","test_one"]]', "policy.json")
        text = self.raw_cli(1, "create", self.receipt, report, "--revision", REV,
                            "--expected", expected, "--show-identities")
        self.assertIn('MISSING ["pytest", "test_module", "test_one"]', text)
        self.assertNotIn("UNEXPECTED ", text)

    def test_round_trip(self):
        self.assertIn("PASS", self.cli(0))
        record = json.loads(self.receipt.read_text())
        self.assertEqual(record["reports_sha256"], [hashlib.sha256(FULL.read_bytes()).hexdigest()])
        self.assertEqual(record["revision"], REV)
        self.cli(0, action="verify")
        self.assertIn("revision", self.cli(1, action="verify", rev="b" * 40))
        self.cli(2)  # exclusive create

    def test_runner_status_is_opt_in_and_must_match_on_verify(self):
        def run(code, action, report, *flags):
            return self.raw_cli(code, action, self.receipt, report, "--revision", REV,
                                "--expected", POLICY, *flags)

        self.assertIn("PASS", run(0, "create", FULL))
        legacy = json.loads(self.receipt.read_text())
        self.assertEqual(legacy["schema"], "test-receipt/v1")
        self.assertNotIn("runner_exit", legacy)
        self.assertIn("did not record --runner-exit",
                      run(2, "verify", FULL, "--runner-exit", "0"))
        self.assertIn("PASS", run(0, "verify", FULL))
        self.receipt.unlink()

        for runner, report, code, summary in (
            ("1", FULL, 1, "BLOCK passed=2"),
            ("0", FULL, 0, "PASS passed=2"),
            ("0", EXAMPLES / "skipped.xml", 1, "BLOCK passed=1"),
        ):
            with self.subTest(runner=runner, report=report.name):
                flags = ("--runner-exit", runner)
                for action in ("create", "verify"):
                    result = run(code, action, report, *flags)
                    self.assertIn(summary, result)
                    self.assertTrue(result.rstrip().endswith(f"runner_exit={runner}"))
                saved = json.loads(self.receipt.read_text())
                self.assertEqual(saved["schema"], "test-receipt/v2")
                self.assertEqual(saved["runner_exit"], int(runner))
                self.assertIs(saved["pass"], code == 0)
                self.assertIn("requires --runner-exit", run(2, "verify", report))
                mismatch = run(1, "verify", report, "--runner-exit", "2")
                self.assertIn("MISMATCH:", mismatch)
                self.assertIn("runner_exit", mismatch)
                self.receipt.unlink()
        run(2, "create", FULL, "--runner-exit", "unknown")
        self.assertFalse(self.receipt.exists())

    def test_interleaved_report_options_and_end_of_options(self):
        first = EXAMPLES / "partial.xml"
        second = self.put(first.read_text().replace("test_empty", "test_total"), "-shard.xml")
        interleaved = (first, "--revision", REV, "--expected", POLICY, second)
        output = self.raw_cli(0, "create", self.receipt, *interleaved)
        self.assertIn("PASS passed=2", output)
        self.assertEqual(output, self.raw_cli(0, "verify", self.receipt, *interleaved))
        self.assertEqual(output, self.raw_cli(0, "verify", self.receipt,
                         "--revision", REV, "--expected", POLICY, "--", first, second.name))
        self.assertIn("unrecognized arguments", self.raw_cli(
            2, "verify", self.receipt, *interleaved, "--not-an-option"))

    def test_bytes_and_policy_rechecked(self):
        self.cli(0)
        changed = self.put(FULL.read_text() + "\n")
        self.assertIn("reports_sha256", self.cli(1, changed, action="verify"))
        rows = json.loads(POLICY.read_text())
        alt = self.put(json.dumps(rows[::-1]), "other.json")
        self.cli(0, action="verify", expected=alt)
        alt.write_text(json.dumps(rows[:1]))
        self.assertIn("expected_sha256", self.cli(1, action="verify", expected=alt))

    def test_blocked_receipts_stay_blocked(self):
        for file, label in [("partial", "missing=1"), ("skipped", "skipped=1")]:
            path = EXAMPLES / (file + ".xml")
            self.assertIn(label, self.cli(1, path))
            self.assertIn(label, self.cli(1, path, action="verify"))
            self.receipt.unlink()

    def test_counts_and_distinct_outcomes(self):
        xml = FULL.read_text().replace('failures="0" errors="0"', 'failures="1" errors="1"')
        xml = xml.replace('/>', '><failure>private log</failure></testcase>', 1)
        xml = xml.replace('/>', '><error/></testcase>')
        self.assertIn("failures=1 errors=1", self.cli(1, self.put(xml)))
        self.assertNotIn("private log", self.receipt.read_text())

    def test_redundant_failure_message(self):
        xml = FULL.read_text().replace('failures="0"', 'failures="1"').replace(
            '/>', ' failure="synthetic"><failure message="synthetic"/></testcase>', 1)
        path = self.put(xml)
        for action in ("create", "verify"):
            self.assertIn("BLOCK passed=1 failures=1", self.cli(1, path, action=action))
        self.assertNotIn("synthetic", self.receipt.read_text())
        self.put(xml.replace("synthetic", "edited", 1))
        self.assertIn("reports_sha256", self.cli(1, path, action="verify"))

    def test_failure_attribute_requires_failure_child(self):
        for marker in ("", "<skipped/>", "<error/>"):
            xml = ('<testsuite name="cart"><testcase classname="Checkout" '
                   'name="test_empty" failure="synthetic">' + marker +
                   '</testcase></testsuite>')
            self.assertIn("unsupported testcase attribute", self.cli(2, self.put(xml)))
            self.assertFalse(self.receipt.exists())

    def test_pytest_case_properties_with_same_name_in_two_modules(self):
        expected = self.put(
            '[["pytest","test_orders","test_total"],'
            '["pytest","test_returns","test_total"]]', "expected.json")
        # Minimized pytest xunit1 output for tests in separate modules.
        xml = ('<testsuites><testsuite name="pytest" tests="2" failures="1">'
               '<testcase classname="test_orders" name="test_total" file="test_orders.py" line="0">'
               '<properties><property name="scenario" value="empty-cart"/></properties>'
               '<failure message="assert 0 == 1"/></testcase>'
               '<testcase classname="test_returns" name="test_total"/>'
               '</testsuite></testsuites>')
        path = self.put(xml)
        for action in ("create", "verify"):
            out = self.cli(1, path, action=action, expected=expected)
            self.assertIn("BLOCK passed=1 failures=1 errors=0 skipped=0 missing=0 unexpected=0", out)
        self.assertNotIn("empty-cart", self.receipt.read_text())
        self.put(xml.replace("empty-cart", "full-cart"))
        self.assertIn("reports_sha256", self.cli(1, path, action="verify", expected=expected))
        self.receipt.unlink()
        self.put(xml.replace('failures="1"', 'failures="0"')
                 .replace('<failure message="assert 0 == 1"/>', ''))
        self.assertIn("PASS passed=2", self.cli(0, path, expected=expected))

    def test_reject_malformed_testcase_properties(self):
        for metadata in ('<properties><failure/></properties>',
                         '<properties><property name="x"/></properties>',
                         '<properties><property name="x" value="y"><error/></property></properties>',
                         '<properties/><properties/>'):
            with self.subTest(metadata=metadata):
                xml = FULL.read_text().replace('/>', '>' + metadata + '</testcase>', 1)
                self.cli(2, self.put(xml))
                self.assertFalse(self.receipt.exists())

    def node_expected_failure_xml(self):
        # Minimised output from Node 24's JUnit reporter.
        return (
            '<testsuites tests="3" failures="2" errors="0" skipped="1">'
            '<testsuite name="cart" tests="3" failures="2" errors="0" skipped="1">'
            '<testcase classname="cart" name="passes"/>'
            '<testcase classname="cart" name="todo" failure="synthetic">'
            '<skipped type="todo" message="pending cleanup"/>'
            '<failure type="testCodeFailure" message="synthetic"/></testcase>'
            '<testcase classname="cart" name="hard failure"><failure/></testcase>'
            '</testsuite></testsuites>'
        )

    def test_node_expected_failure_counts_once_and_stays_blocked(self):
        expected = self.put(
            '[["cart","cart","passes"],["cart","cart","todo"],'
            '["cart","cart","hard failure"]]', "expected.json")
        path = self.put(self.node_expected_failure_xml())
        for action in ("create", "verify"):
            self.assertIn("BLOCK passed=1 failures=1 errors=0 skipped=1 missing=0 unexpected=0",
                          self.cli(1, path, action=action, expected=expected))
        self.assertNotIn("synthetic", self.receipt.read_text())
        self.assertFalse(json.loads(self.receipt.read_text())["pass"])

    def test_vitest_soft_assertion_details_count_as_one_failed_test(self):
        # Minimized Vitest 4.1.12 JUnit output from two failing expect.soft calls.
        first = '<failure message="fictional first" type="AssertionError">fictional log</failure>'
        second = '<failure message="fictional second" type="AssertionError">fictional log</failure>'
        failed_case = (
            '<testcase classname="cart.test.js" name="cart &gt; totals" time="0.01">'
            + first + second + '</testcase>'
        )
        xml = (
            '<testsuites name="vitest tests" tests="2" failures="1" errors="0">'
            '<testsuite name="cart.test.js" tests="2" failures="1" errors="0" skipped="0">'
            '<testcase classname="cart.test.js" name="cart &gt; empty" time="0.01"/>'
            + failed_case + '</testsuite></testsuites>'
        )
        reviewed = self.put(json.dumps([
            ["cart.test.js", "cart.test.js", "cart > empty"],
            ["cart.test.js", "cart.test.js", "cart > totals"],
        ]), "vitest-policy.json")
        path = self.put(xml)
        self.assertEqual(self.cli(1, path, expected=reviewed),
                         "BLOCK passed=1 failures=1 errors=0 skipped=0 missing=0 unexpected=0\n")
        self.assertNotIn("fictional", self.receipt.read_text(encoding="utf-8"))
        result = self.verify_json(path, expected=reviewed)
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        self.assertNotIn("fictional", result.stdout)
        self.assertEqual(json.loads(result.stdout), {
            "schema": "test-receipt-verification/v1",
            "outcome": "verified_block",
            "counts": {"passed": 1, "failures": 1, "errors": 0, "skipped": 0},
            "missing": 0, "unexpected": 0, "runner_exit": None,
        })
        self.receipt.unlink()
        for invalid, message in (
            (xml.replace("vitest tests", "other producer"), "multiple outcome markers"),
            (xml.replace(' tests="2"', "", 1), "multiple outcome markers"),
            (xml.replace(' skipped="0"', ""), "multiple outcome markers"),
            (xml.replace('failures="1"', 'failures="2"'), "inconsistent failures count"),
            (xml.replace(second, '<error message="mixed"/>'), "multiple outcome markers"),
            (xml.replace(second, '<skipped/>'), "multiple outcome markers"),
            (xml.replace(second, '<failure message="untyped"/>'), "multiple outcome markers"),
            (xml.replace(failed_case, failed_case * 2), "duplicate test identity"),
        ):
            with self.subTest(message=message):
                self.assertIn(message, self.cli(2, self.put(invalid), expected=reviewed))
                self.assertFalse(self.receipt.exists())

    def test_node_assertion_todo_allows_trimmed_terminal_newline(self):
        xml = self.node_expected_failure_xml().replace(
            'failure="synthetic"', 'failure="Expected a&#10;&#10;1 !== 2&#10;"').replace(
            'message="synthetic"', 'message="Expected a&#10;&#10;1 !== 2"').replace(
            'message="pending cleanup"', 'message="true"')
        expected = self.put(
            '[["cart","cart","passes"],["cart","cart","todo"],'
            '["cart","cart","hard failure"]]', "expected.json")
        path = self.put(xml)
        for action in ("create", "verify"):
            self.assertIn("failures=1 errors=0 skipped=1", self.cli(
                1, path, action=action, expected=expected))
        edited = xml.replace('message="Expected a&#10;&#10;1 !== 2"',
                             'message="Expected a&#10;&#10;2 !== 1"')
        self.assertIn("multiple outcome markers", self.cli(
            2, self.put(edited), action="verify", expected=expected))

    def test_only_explicit_node_todo_overlap_is_accepted(self):
        xml = self.node_expected_failure_xml()
        for old, new, diagnostic in [
            ('type="todo"', 'type="skipped"', "multiple outcome markers"),
            ('type="testCodeFailure"', 'type="other"', "multiple outcome markers"),
            ('message="synthetic"', 'message="other"', "multiple outcome markers"),
            (' failure="synthetic"', '', "multiple outcome markers"),
            ('<skipped type="todo" message="pending cleanup"/>',
             '<skipped type="todo"/>', "multiple outcome markers"),
            ('failures="2"', 'failures="1"', "inconsistent failures count"),
            ('tests="3"', 'tests="4"', "inconsistent tests count"),
            ('skipped="1"', 'skipped="0"', "inconsistent skipped count"),
        ]:
            with self.subTest(old=old, new=new):
                self.assertIn(diagnostic, self.cli(2, self.put(xml.replace(old, new, 1))))
                self.assertFalse(self.receipt.exists())
        wrong_suite = xml.rsplit('failures="2"', 1)
        self.assertIn("inconsistent failures count",
                      self.cli(2, self.put('failures="1"'.join(wrong_suite))))

    def test_pytest_collection_failure_never_satisfies_coverage_or_passes(self):
        xml = ('<testsuites><testsuite name="pytest" tests="2" errors="1">'
               '<testcase classname="" name="test_broken" time="0.0">'
               '<error message="collection failure">synthetic import error</error></testcase>'
               '<testcase classname="test_good" name="test_same"/>'
               '</testsuite></testsuites>')
        expected = self.put('[["pytest","test_good","test_same"]]', "expected.json")
        path = self.put(xml)
        for action in ("create", "verify"):
            self.assertIn(
                "BLOCK passed=1 failures=0 errors=1 skipped=0 missing=0 unexpected=0",
                self.cli(1, path, action=action, expected=expected),
            )
        self.assertNotIn("synthetic import error", self.receipt.read_text())
        self.receipt.unlink()
        expected.write_text('[["pytest","test_broken","test_same"]]', encoding="utf-8")
        only_collection = xml.replace('tests="2"', 'tests="1"').replace(
            '<testcase classname="test_good" name="test_same"/>', '')
        self.assertIn("errors=1 skipped=0 missing=1 unexpected=0",
                      self.cli(1, self.put(only_collection), expected=expected))

    def test_pytest_collection_skip_blocks_without_granting_test_coverage(self):
        collection = ('<testcase classname="" name="test_optional" time="0.0">'
                      '<skipped message="collection skipped">synthetic optional dependency</skipped>'
                      '</testcase>')
        passing = '<testcase classname="test_cart" name="test_good"/>'
        xml = ('<testsuites><testsuite name="pytest" tests="2" skipped="1">'
               + collection + passing + '</testsuite></testsuites>')
        path = self.put(xml)
        expected = self.put('[["pytest","test_cart","test_good"]]', "expected.json")
        for action in ("create", "verify"):
            self.assertIn("BLOCK passed=1 failures=0 errors=0 skipped=1 missing=0 unexpected=0",
                          self.cli(1, path, action=action, expected=expected))
        self.assertNotIn("synthetic optional dependency", self.receipt.read_text())
        self.receipt.unlink()
        expected.write_text('[["pytest","test_cart","test_good"],["pytest","test_optional","test_extra"]]',
                            encoding="utf-8")
        self.assertIn("skipped=1 missing=1 unexpected=0", self.cli(1, path, expected=expected))
        self.receipt.unlink()
        for invalid in (
            xml.replace("collection skipped", "regular skip"),
            xml.replace('classname="" ', ""),
            xml.replace('skipped="1"', 'skipped="0"'),
            xml.replace(passing, collection).replace('skipped="1"', 'skipped="2"'),
        ):
            self.cli(2, self.put(invalid), expected=expected)
            self.assertFalse(self.receipt.exists())

    def test_pytest_prefixed_collection_is_not_test_coverage(self):
        # Minimized pytest 9.2 xunit1 and xunit2 with --junit-prefix=qa
        # --continue-on-collection-errors.
        collection_error = (
            '<testcase classname="qa" name="test_broken" time="0.000" FILE>'
            '<error message="collection failure">fictional error</error></testcase>'
        )
        template = (
            '<testsuites name="pytest tests"><testsuite name="custom" '
            'tests="6" errors="2" failures="1" skipped="2">'
            + collection_error
            + '<testcase classname="qa" name="test_optional" time="0.000" FILE>'
            '<skipped message="collection skipped">fictional skip</skipped></testcase>'
            '<testcase classname="qa.test_good" name="test_pass" time="0.000"/>'
            '<testcase classname="qa.test_good" name="test_skip" time="0.000">'
            '<skipped message="collection skipped" type="pytest.skip"/></testcase>'
            '<testcase classname="qa.test_good" name="test_setup" time="0.000">'
            '<error message="failed on setup with collection failure"/></testcase>'
            '<testcase classname="qa.test_good" name="test_fail" time="0.000">'
            '<failure message="collection failure"/></testcase>'
            '</testsuite></testsuites>'
        )
        reviewed = [
            ["custom", "qa.test_good", name]
            for name in ("test_pass", "test_skip", "test_setup", "test_fail")
        ]
        policy = self.put(json.dumps(reviewed), "policy.json")
        for file_metadata in ('', 'file="fictional.py"'):
            with self.subTest(file_metadata=file_metadata):
                path = self.put(template.replace("FILE", file_metadata))
                self.assertIn("errors=2 skipped=2 missing=0 unexpected=0",
                              self.cli(1, path, expected=policy))
                verified = self.verify_json(path, expected=policy)
                self.assertEqual((verified.returncode, verified.stderr), (1, ""))
                report = json.loads(verified.stdout)
                self.assertEqual(
                    (report["outcome"], report["missing"], report["unexpected"]),
                    ("verified_block", 0, 0),
                )
                self.assertNotIn("fictional", self.receipt.read_text(encoding="utf-8"))
                self.receipt.unlink()
        mistaken_policy = self.put(json.dumps(reviewed + [
            ["custom", "qa", "test_broken"], ["custom", "qa", "test_optional"],
        ]), "mistaken-policy.json")
        self.assertIn("errors=2 skipped=2 missing=2 unexpected=0",
                      self.cli(1, path, expected=mistaken_policy))
        self.receipt.unlink()
        different_wrapper = template.replace("pytest tests", "another producer")
        self.assertIn("errors=2 skipped=2 missing=0 unexpected=2",
                      self.cli(1, self.put(different_wrapper.replace("FILE", "")),
                               expected=policy))
        self.receipt.unlink()
        duplicate = template.replace('tests="6" errors="2"', 'tests="7" errors="3"')
        duplicate = duplicate.replace(collection_error, collection_error * 2).replace("FILE", "")
        self.assertIn("duplicate test identity", self.cli(2, self.put(duplicate), expected=policy))
        self.assertFalse(self.receipt.exists())

    def test_collection_error_does_not_relax_duplicates_or_counts(self):
        case = ('<testcase classname="" name="test_broken">'
                '<error message="collection failure"/></testcase>')
        duplicate = '<testsuite name="pytest" errors="2">' + case * 2 + '</testsuite>'
        self.assertIn("duplicate test identity", self.cli(2, self.put(duplicate)))
        bad_count = '<testsuite name="pytest" errors="0">' + case + '</testsuite>'
        self.assertIn("inconsistent errors count", self.cli(2, self.put(bad_count)))
        blank_policy = self.put('[["pytest","","test_broken"]]', "expected.json")
        self.assertIn("blank identity field", self.cli(2, expected=blank_policy))
        self.assertFalse(self.receipt.exists())

    def test_arbitrary_missing_or_blank_classname_remains_invalid(self):
        template = ('<testsuite name="pytest"><testcase CLASS name="test_broken">'
                    'MARKER</testcase></testsuite>')
        for attribute, marker in (
            ("", '<error message="collection failure"/>'),
            ('classname=" "', '<error message="collection failure"/>'),
            ('classname=""', '<error message="unrelated"/>'),
            ('classname=""', '<failure message="collection failure"/>'),
            ('classname=""', ''),
        ):
            with self.subTest(attribute=attribute, marker=marker):
                xml = template.replace("CLASS", attribute).replace("MARKER", marker)
                self.assertIn("blank identity field", self.cli(2, self.put(xml)))
                self.assertFalse(self.receipt.exists())

    def test_no_implicit_suite(self):
        xml = '<testsuites><testcase classname="test" name="top"/></testsuites>'
        self.assertIn("group tests in a suite", self.cli(2, self.put(xml)))
        self.assertFalse(self.receipt.exists())

    def test_node_failed_file_wrapper_is_blocked_without_identity(self):
        # Minimized Node 24 output, after a module import failed before tests ran.
        marker = ('<testcase name="fixture.cjs" time="0.01" classname="test" '
                  'file="fixture.cjs" failure="test failed">'
                  '<failure type="testCodeFailure" message="test failed">'
                  "[Error: test failed] { code: 'ERR_TEST_FAILURE', failureType: 'testCodeFailure', "
                  "cause: 'test failed', exitCode: 1, signal: null }</failure></testcase>")
        suite = ('<testsuite name="cart"><testcase classname="cart" name="total"/>'
                 '</testsuite>')
        expected = self.put('[["cart","cart","total"]]', "policy.json")
        report = self.put('<testsuites tests="2" failures="1">' + marker + suite + '</testsuites>')
        self.assertIn("passed=1 failures=1 errors=0 skipped=0 missing=0 unexpected=0",
                      self.cli(1, report, expected=expected))
        self.cli(1, report, expected=expected, action="verify")
        self.receipt.unlink()
        # Relative Node arguments can produce a relative name and absolute file.
        for name, file in (("checks/fixture.cjs", "/local/checks/fixture.cjs"),
                           ("fixture.cjs", r"C:\local\fixture.cjs")):
            with self.subTest(name=name, file=file):
                wrapper = marker.replace('name="fixture.cjs"', f'name="{name}"')
                wrapper = wrapper.replace('file="fixture.cjs"', f'file="{file}"')
                relative = self.put("<testsuites>" + wrapper + suite + "</testsuites>")
                output = self.cli(1, relative, expected=expected)
                self.assertIn("failures=1", output)
                self.assertNotIn(file, output)
                self.cli(1, relative, expected=expected, action="verify")
                self.receipt.unlink()
        self.assertIn("duplicate failed-file record",
                      self.cli(2, self.put("<testsuites>" + marker + marker + suite + "</testsuites>"),
                               expected=expected))
        relative = marker.replace('file="fixture.cjs"', 'file="/local/checks/fixture.cjs"')
        for unsupported in (marker.replace('name="fixture.cjs"', 'name="top"'),
                            relative.replace('name="fixture.cjs"', 'name="other/fixture.cjs"'),
                            relative.replace('name="fixture.cjs"', 'name="../fixture.cjs"'),
                            relative.replace('name="fixture.cjs"', 'name="/other/fixture.cjs"'),
                            marker.replace('type="testCodeFailure"', 'type="other"'),
                            marker.replace('exitCode: 1', 'exitCode: 0'),
                            marker.replace('exitCode: 1, signal: null', 'stack: fictional'),
                            marker.replace('message="test failed"', 'message="another failure"')):
            with self.subTest(unsupported=unsupported):
                self.cli(2, self.put("<testsuites>" + unsupported + suite + "</testsuites>"),
                         expected=expected)
                self.assertFalse(self.receipt.exists())

    def test_node_unscoped_skip_is_blocked_without_identity_coverage(self):
        # Minimized Node 24 output from a passing describe and a skipped describe.
        suite = ('<testsuite name="cart"><testcase classname="cart" name="total"/>'
                 '</testsuite>')
        marker = ('<testcase name="extras" time="0.000070" classname="test" '
                  'file="/fixture/cart.test.cjs"><skipped type="skipped" message="true"/>'
                  '</testcase>')
        for included in (True, False):
            with self.subTest(included=included):
                xml = ('<testsuites tests="%d" skipped="1">' % (2 if included else 1)
                       + (suite if included else "") + marker + "</testsuites>")
                expected = self.put(json.dumps([
                    ["cart", "cart", "total"],
                    ["extras", "extras", "optional"],
                    ["extras", "test", "extras"],
                ]), "policy.json")
                report = self.put(xml)
                kwargs = ("--revision", REV, "--runner-exit", "0", "--expected", expected)
                self.raw_cli(1, "create", self.receipt, report, *kwargs)
                saved = json.loads(self.receipt.read_text(encoding="utf-8"))
                self.assertFalse(saved["pass"])
                self.assertEqual(saved["missing"], 2 if included else 3)
                self.assertEqual(saved["unexpected"], 0)
                self.assertEqual(saved["counts"]["skipped"], 1)
                self.assertNotIn("extras", json.dumps(saved))
                output = self.raw_cli(1, "verify", self.receipt, report, *kwargs)
                self.assertIn("skipped=1", output)
                self.receipt.unlink()

    def test_node_unscoped_todos_block_without_identity_coverage(self):
        # Minimized Node 24 output: an ordinary TODO and an expected failure.
        report = self.put(
            '<testsuites tests="3" skipped="2" failures="1">'
            '<testsuite name="cart"><testcase classname="cart" name="total"/></testsuite>'
            '<testcase name="pending" time="0" classname="test" file="cart.cjs">'
            '<skipped type="todo" message="true"/></testcase>'
            '<testcase name="expected failure" time="0" classname="test" file="cart.cjs" failure="fixture">'
            '<skipped type="todo" message="known"/>'
            '<failure type="testCodeFailure" message="fixture"/></testcase>'
            '</testsuites>'
        )
        expected = self.put('[["cart","cart","total"]]', "policy.json")
        self.assertIn("passed=1 failures=0 errors=0 skipped=2",
                      self.cli(1, report, expected=expected))
        result = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual((result["missing"], result["unexpected"]), (0, 0))
        self.cli(1, report, expected=expected, action="verify")

    def test_only_exact_unscoped_skip_shape_is_accepted(self):
        marker = ('<testcase name="extras" time="0.000070" classname="test" '
                  'file="/fixture/cart.test.cjs"><skipped type="skipped" message="true"/>'
                  '</testcase>')
        for xml in (
            marker.replace(' message="true"', ""),
            marker.replace('type="skipped"', 'type="unknown"'),
            marker.replace('classname="test"', 'classname="extras"'),
            marker.replace('<skipped type="skipped" message="true"/>', '<failure/>'),
            marker.replace('</testcase>', '<error/></testcase>'),
            marker.replace('<skipped type="skipped" message="true"/>',
                           '<skipped type="skipped" message="true"><x/></skipped>'),
        ):
            with self.subTest(xml=xml):
                self.assertIn("INVALID:", self.cli(2, self.put(f"<testsuites>{xml}</testsuites>")))
                self.assertFalse(self.receipt.exists())
        report = self.put(f'<testsuites skipped="0">{marker}</testsuites>')
        self.assertIn("inconsistent skipped count", self.cli(2, report))
        self.assertFalse(self.receipt.exists())

    def test_partition_and_order(self):
        first = EXAMPLES / "partial.xml"
        second = self.put("<testsuites>" + first.read_text().replace("empty", "total")
                          + "</testsuites>")
        self.cli(0, first, second, rev="d" * 64)
        self.cli(0, second, first, action="verify", rev="d" * 64)
        self.cli(1, first, action="verify", rev="d" * 64)

    def test_identity_not_count(self):
        path = self.put(FULL.read_text().replace("test_total", "test_other"))
        self.assertIn("missing=1 unexpected=1", self.cli(1, path))

    def test_duplicate_identity_points_to_both_xml_records(self):
        xml = ('<testsuite name="cart"><properties/><system-out/>'
               '<testcase classname="Checkout" name="test_empty"/>'
               '</testsuite>')
        output = self.cli(2, EXAMPLES / "partial.xml", self.put(xml))
        self.assertIn("report 2, suite 1, testcase 1", output)
        self.assertIn("first seen at report 1, suite 1, testcase 1", output)
        self.assertNotIn("pytest", output)
        self.assertFalse(self.receipt.exists())

    def test_pytest_split_failure_is_diagnosed_but_still_invalid(self):
        xml = ('<testsuites><testsuite name="pytest" errors="1" failures="1" tests="2">'
               '<testcase classname="test_cart" name="test_total"><failure/></testcase>'
               '<testcase classname="test_cart" name="test_total">'
               '<error message="failed on teardown with synthetic error"/></testcase>'
               '</testsuite></testsuites>')
        output = self.cli(2, self.put(xml))
        self.assertIn("report 1, suite 1, testcase 2", output)
        self.assertIn("first seen at report 1, suite 1, testcase 1", output)
        self.assertIn("looks like pytest split", output)
        self.assertNotIn("synthetic error", output)
        self.assertFalse(self.receipt.exists())
        ordinary = xml.replace("failed on teardown with synthetic error", "unrelated error")
        self.assertNotIn("pytest", self.cli(2, self.put(ordinary)))

    def test_bad_reports(self):
        xml = FULL.read_text()
        for bad in ["", "<testsuites/>", "<testsuite/>", "<testsuite>",
                    "<!DOCTYPE testsuite>" + xml,
                    xml.replace('tests="2"', 'tests="3"'),
                    xml.replace("test_total", "test_empty"),
                    xml.replace("classname", "status"),
                    xml.replace("/>", "><skipped/><failure/></testcase>"),
                    xml.replace("/>", "><other/></testcase>")]:
            with self.subTest(prefix=bad[:50]):
                self.cli(2, self.put(bad))
                self.assertFalse(self.receipt.exists())
        self.cli(2, FULL, FULL)
        self.cli(2, FULL, EXAMPLES / "partial.xml")
        self.cli(2, self.tmp / "absent.xml")
        self.cli(2, self.put(" " * (4 * 1024 * 1024) + xml))

    def test_bad_policy_and_revision(self):
        for data in ["[]", "{}", "[1]", '[["a","b","c"],["a","b","c"]]']:
            self.cli(2, expected=self.put(data))
        self.cli(2, rev="main")
        self.cli(2, rev="deadbee")

    def test_tampered_pass_flag(self):
        self.cli(0)
        original = self.receipt.read_text()
        self.receipt.write_text(original.replace("true", "1"))
        self.assertIn("pass", self.cli(1, action="verify"))
        self.receipt.write_text("{}")
        self.cli(2, action="verify")


if __name__ == "__main__":
    unittest.main()
