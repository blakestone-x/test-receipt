"""Record and recheck a strict subset of JUnit XML, entirely offline."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import sys
import xml.etree.ElementTree as ET

MAX_BYTES = 4 * 1024 * 1024
MAX_REPORTS = 32
MAX_NODES = 50000
OUTCOMES = {"failure": "failures", "error": "errors", "skipped": "skipped"}
LOGS = {"system-out", "system-err"}
TOTALS = ("passed", "failures", "errors", "skipped")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path, limit=MAX_BYTES):
    require(path.is_file(), f"not a regular file: {path}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, f"input exceeds byte budget: {path}")
    return data


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def unique_object(pairs):
    require(len(dict(pairs)) == len(pairs), "duplicate JSON key")
    return dict(pairs)


def load_json(path):
    return json.loads(read(path).decode("utf-8"), object_pairs_hook=unique_object)


def identity(row, *, collection_outcome=False):
    require(isinstance(row, list) and len(row) == 3, "expected a triple")
    fields = (row[0], row[2]) if collection_outcome and row[1] == "" else row
    require(all(isinstance(s, str) and s.strip() for s in fields), "blank identity field")
    for field in row:
        field.encode("utf-8")
    return tuple(row)


def policy(path):
    rows = load_json(path)
    require(isinstance(rows, list) and rows, "expected a nonempty list of triples")
    expected = {identity(row) for row in rows}
    require(len(rows) == len(expected), "duplicate expected test")
    return expected


class LimitedTree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.depth = self.nodes = 0

    def doctype(self, *args):
        raise ValueError("DOCTYPE not supported")

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        require(self.depth <= 5 and self.nodes <= MAX_NODES, "XML structure too large")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def container(node, allowed):
    require(not (node.text or "").strip(), f"unexpected text in {node.tag}")
    for child in node:
        require(child.tag in allowed, f"unsupported element in {node.tag}")
        require(not (child.tail or "").strip(), f"unexpected text in {node.tag}")


def check_counts(node, counts, todo_failures):
    for key in ("tests", "failures", "errors", "skipped", "disabled"):
        if key in node.attrib:
            raw = node.get(key)
            actual = sum(counts.values()) if key == "tests" else counts[key]
            if key == "failures":
                actual += todo_failures
            require(re.fullmatch("[0-9]{1,10}", raw) and int(raw) == actual,
                    f"inconsistent {key} count")


def outcome(case, *, vitest_failure_details=False):
    container(case, LOGS | OUTCOMES.keys() | {"properties"})
    allowed = {"name", "classname", "time", "file", "line"}
    # Node's JUnit reporter also puts the failure message on the case.
    # Only allow this metadata if the child already guarantees a failure.
    if case.find("failure") is not None:
        allowed.add("failure")
    require(case.attrib.keys() <= allowed,
            "unsupported testcase attribute")
    properties = case.findall("properties")
    require(len(properties) <= 1, "multiple testcase properties containers")
    for item in case:
        if item.tag == "properties":
            # pytest record_property emits inert name/value pairs here.
            container(item, {"property"})
            require(not item.attrib and all(
                not len(prop)
                and not (prop.text or "").strip()
                and prop.attrib.keys() == {"name", "value"}
                for prop in item
            ), "unsupported testcase property")
        else:
            require(not len(item), "nested testcase details")
    marks = [OUTCOMES[item.tag] for item in case if item.tag in OUTCOMES]
    if len(marks) == 2 and set(marks) == {"skipped", "failures"}:
        skipped, failure = case.find("skipped"), case.find("failure")
        # Node emits both markers and counts both in XML for an expected-failing
        # TODO. The receipt counts the identity only once, as skipped.
        if (
            skipped.get("type") == "todo"
            and "message" in skipped.attrib
            and failure.get("type") == "testCodeFailure"
            and "failure" in case.attrib
            # For example, Node strips a final newline from the assertion
            # message in the child attribute but leaves it in the case.
            and failure.get("message") in (
                case.get("failure"), case.get("failure").rstrip("\r\n")
            )
        ):
            return "skipped", 1
    # Vitest records each soft assertion separately, but its counters
    # count the failed testcase only once. Never coalesce mixed outcomes.
    if (
        vitest_failure_details
        and len(marks) > 1
        and set(marks) == {"failures"}
        and case.attrib.keys() - {"file"} == {"name", "classname", "time"}
        and all(
            detail.attrib.keys() == {"message", "type"} and detail.get("type").strip()
            for detail in case.findall("failure")
        )
    ):
        return "failures", 0
    require(len(marks) <= 1, "multiple outcome markers")
    return (marks[0] if marks else "passed"), 0


def position(report, suite, case):
    return f"report {report}, suite {suite}, testcase {case}"


def node_file_label(name, file):
    if name == file:
        return True
    # Relative Node invocations keep the supplied label in "name" but use
    # an absolute "file". This is a shape check, not path identity proof.
    path_type = PurePosixPath if file.startswith("/") else PureWindowsPath
    label, full = path_type(name), path_type(file)
    parts = label.parts
    return (
        full.is_absolute() and not label.anchor and bool(parts)
        and ".." not in parts and ".." not in full.parts
        and len(parts) < len(full.parts)
        and full.parts[-len(parts):] == parts
    )


def unscoped_node_outcome(case):
    # Explicit unscoped markers block without supplying a reviewed identity.
    require(
        case.attrib.keys() - {"failure"} == {"name", "classname", "time", "file"}
        and case.get("classname") == "test"
        and all(case.get(field).strip() for field in ("name", "time", "file")),
        "testcase outside a named testsuite; group tests in a suite",
    )
    # A failed module (for example, an import or syntax error) can be
    # represented by a filename-shaped wrapper. Do not guess the cause.
    failure = case.find("failure")
    if (len(case) == 1 and failure is not None
            and node_file_label(case.get("name"), case.get("file"))
            and case.get("failure") == "test failed"
            and failure.attrib == {"type": "testCodeFailure", "message": "test failed"}
            and re.fullmatch(
                r"\[Error: test failed\] \{ code: 'ERR_TEST_FAILURE', failureType: 'testCodeFailure', "
                r"cause: 'test failed', exitCode: [1-9][0-9]{0,9}, signal: null \}",
                (failure.text or "").strip(),
            )):
        result, todos = outcome(case)
        return result, todos, case.get("file")
    skipped = case.find("skipped")
    require(
        len(case) in (1, 2)
        and skipped is not None
        and skipped.attrib.keys() == {"type", "message"}
        and skipped.get("type") in {"skipped", "todo"},
        "testcase outside a named testsuite; group tests in a suite",
    )
    result, todo_failure = outcome(case)
    require(result == "skipped" and len(case) == 1 + todo_failure,
            "unsupported unscoped skip or TODO details")
    return result, todo_failure, None


def inspect_report(data, seen, seen_failed_files, report_number):
    root = ET.fromstring(data, parser=ET.XMLParser(target=LimitedTree()))
    require(root.tag in {"testsuite", "testsuites"}, "unsupported JUnit root")
    total = Counter()
    all_todo_failures = 0
    if root.tag == "testsuites":
        container(root, {"testsuite", "testcase"})
        require(len(root), "empty report")
        for case in root.findall("testcase"):
            result, todo_failures, failed_file = unscoped_node_outcome(case)
            if failed_file is not None:
                require(failed_file not in seen_failed_files, "duplicate failed-file record")
                seen_failed_files.add(failed_file)
            all_todo_failures += todo_failures
            total[result] += 1
    pytest_report = root.tag == "testsuites" and root.get("name") == "pytest tests"
    vitest_report = (
        root.tag == "testsuites" and root.get("name") == "vitest tests"
        and {"tests", "failures", "errors"} <= root.attrib.keys()
    )
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    for suite_number, suite in enumerate(suites, 1):
        container(suite, LOGS | {"properties", "testcase"})
        counts = Counter()
        todo_failures = 0
        case_number = 0
        vitest_failure_details = (
            vitest_report and {"tests", "failures", "errors", "skipped"} <= suite.attrib.keys()
        )
        for child in suite:
            if child.tag == "properties":
                container(child, {"property"})
                require(all(not len(prop) for prop in child), "nested property")
            elif child.tag in LOGS:
                require(not len(child), "nested log")
            else:
                case_number += 1
                result, todo_failure = outcome(child, vitest_failure_details=vitest_failure_details)
                # pytest records exact collection markers before it has a
                # testcase identity. Its CLI prefix can fill the classname.
                collection_marker = (
                    result == "errors"
                    and child.find("error").attrib == {"message": "collection failure"}
                ) or (
                    result == "skipped"
                    and child.find("skipped").attrib == {"message": "collection skipped"}
                )
                classname = child.get("classname")
                collection_outcome = collection_marker and (
                    classname == "" or (
                        pytest_report and child.attrib.keys() - {"file"} == {
                            "classname", "name", "time"
                        }
                    )
                )
                # Deduplicate raw collection records apart from actual tests.
                key = collection_outcome, identity(
                    [suite.get("name"), classname, child.get("name")],
                    collection_outcome=collection_outcome,
                )
                location = report_number, suite_number, case_number
                previous = seen.get(key)
                if previous is not None:
                    first, earlier_result = previous
                    message = (
                        f"duplicate test identity ({position(*location)}; "
                        f"first seen at {position(*first)})"
                    )
                    error = child.find("error")
                    if (
                        first[:2] == location[:2]
                        and earlier_result == "failures"
                        and error is not None
                        and error.get("message", "").startswith("failed on teardown with ")
                    ):
                        message += (
                            "; looks like pytest split a test failure and teardown error. "
                            "Check both outcomes in the producer log; this report shape "
                            "cannot produce a receipt"
                        )
                    raise ValueError(message)
                seen[key] = location, result
                counts[result] += 1
                todo_failures += todo_failure
        require(counts, "empty suite")
        check_counts(suite, counts, todo_failures)
        total.update(counts)
        all_todo_failures += todo_failures
    check_counts(root, total, all_todo_failures)
    return total


def evaluate(args):
    result, missing, unexpected, _ = evaluate_with_outcomes(args, None)
    return result, missing, unexpected


def evaluate_with_outcomes(args, expected):
    """Reuse a loaded policy across runs, or load it after checking the CLI inputs."""
    require(re.fullmatch(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", args.revision),
            "revision must be 40 or 64 hexadecimal digits")
    require(len(args.reports) <= MAX_REPORTS, "too many reports")
    if expected is None:
        expected = policy(args.expected)
    seen, seen_failed_files, hashes, counts = {}, set(), set(), Counter()
    remaining = MAX_BYTES
    for report_number, path in enumerate(args.reports, 1):
        data = read(path, remaining)
        remaining -= len(data)
        digest = sha256(data).hexdigest()
        require(digest not in hashes, "duplicate report")
        hashes.add(digest)
        counts.update(inspect_report(data, seen, seen_failed_files, report_number))
    # Collection records and unscoped Node results count toward the receipt,
    # but neither is a test identity that can be paired across runs.
    outcomes = {key: status for (collection, key), (_, status) in seen.items() if not collection}
    missing, unexpected = expected - outcomes.keys(), outcomes.keys() - expected
    result = {
        "schema": "test-receipt/v1",
        "revision": args.revision.lower(),
        "reports_sha256": sorted(hashes),
        "expected_sha256": sha256(canonical(sorted(expected)).encode()).hexdigest(),
        "counts": {key: counts[key] for key in TOTALS},
        "missing": len(missing),
        "unexpected": len(unexpected),
        "pass": not (missing or unexpected)
        and counts["passed"] == len(expected)
        and not any(counts[key] for key in ("failures", "errors", "skipped")),
    }
    if args.runner_exit is not None:
        result["schema"] = "test-receipt/v2"
        result["runner_exit"] = args.runner_exit
        result["pass"] = result["pass"] and args.runner_exit == 0
    return result, missing, unexpected, outcomes


def receipt_changes(saved, result):
    require(isinstance(saved, dict), "invalid receipt fields")
    if saved.get("schema") == "test-receipt/v2":
        require("runner_exit" in result,
                "this receipt requires --runner-exit from the original run")
    elif saved.get("schema") == "test-receipt/v1":
        require("runner_exit" not in result,
                "this receipt did not record --runner-exit")
    require(saved.keys() == result.keys(), "invalid receipt fields")
    return [key for key in result if canonical(saved[key]) != canonical(result[key])]


def write_receipt(path, result):
    # Serializing first avoids creating the destination if the data cannot
    # be serialized. Exclusive create still works without rename/link support.
    content = json.dumps(result, sort_keys=True, indent=2) + "\n"
    out = path.open("x", encoding="utf-8")
    try:
        with out:
            out.write(content)
    except OSError as exc:
        # Don't remove the name: a complete file might already be visible,
        # or another process might now own that name.
        raise OSError(
            f"receipt write did not complete: {exc}; {path} may be incomplete. "
            "Check it with verify, or retry create with a new filename."
        ) from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "verify"))
    parser.add_argument("receipt", type=Path)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--revision", required=True, help="full Git object ID")
    parser.add_argument("--expected", required=True, type=Path, help="JSON identity list")
    parser.add_argument("--runner-exit", type=int,
                        help="externally captured runner exit code (zero is required to pass)")
    parser.add_argument("--show-identities", action="store_true",
                        help="print exact missing and unexpected identities (may contain private names)")
    parser.add_argument("--json", action="store_true",
                        help="print a counts-only outcome for an exactly verified receipt")
    args = parser.parse_intermixed_args()
    if args.json and (args.action != "verify" or args.show_identities):
        parser.error("--json is only available on verify without --show-identities")
    try:
        result, missing, unexpected = evaluate(args)
        if args.action == "create":
            write_receipt(args.receipt, result)
        else:
            changes = receipt_changes(load_json(args.receipt), result)
            if changes:
                print("MISMATCH: " + ", ".join(changes), file=sys.stderr)
                return 1
        if args.json:
            print(json.dumps({
                "schema": "test-receipt-verification/v1",
                "outcome": "verified_pass" if result["pass"] else "verified_block",
                "counts": result["counts"],
                "missing": result["missing"],
                "unexpected": result["unexpected"],
                "runner_exit": result.get("runner_exit"),
            }, sort_keys=True))
            return 0 if result["pass"] else 1
        runner_summary = [] if args.runner_exit is None else [f"runner_exit={args.runner_exit}"]
        print("PASS" if result["pass"] else "BLOCK",
              *(f"{k}={v}" for k, v in result["counts"].items()),
              f"missing={result['missing']} unexpected={result['unexpected']}",
              *runner_summary)
        if args.show_identities:
            for label, identities in (("MISSING", missing), ("UNEXPECTED", unexpected)):
                for identity in sorted(identities):
                    print(label, json.dumps(identity))
        return 0 if result["pass"] else 1
    except (OSError, ValueError, ET.ParseError, LookupError, RecursionError) as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
