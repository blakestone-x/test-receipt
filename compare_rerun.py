"""Reverify two v2 test receipts and count paired outcomes. Only the after run gates."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import test_receipt as tr


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Argument errors can otherwise quote private paths or values.
        self.exit(2, "INVALID: check required arguments and repeated flags; see --help\n")


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error(f"repeated {option_string}")
        setattr(namespace, self.dest, values)


def verify(receipt, reports, runner_exit, revision, expected):
    args = argparse.Namespace(reports=reports, runner_exit=runner_exit, revision=revision)
    result, _, _, outcomes = tr.evaluate_with_outcomes(args, expected)
    changes = tr.receipt_changes(tr.load_json(receipt), result)
    if changes:
        raise ValueError("receipt mismatch")
    summary = {key: result[key] for key in ("pass", "counts", "missing", "unexpected", "runner_exit")}
    return summary, outcomes


def markdown(report):
    gate = "PASS" if report["after"]["pass"] else "BLOCK"
    failing = {"failures", "errors"}
    followup = Counter()
    regressed = total = 0
    rows = []
    for row in report["transitions"]:
        before, after, count = row["before"], row["after"], row["count"]
        total += count
        if before in failing:
            followup[after] += count
        if before == "passed" and after in failing:
            regressed += count
        rows.append(f"| {before} | {after} | {count} |")

    lines = [
        f"## Rerun result: {gate}",
        "",
        f"**Expected tests with a failure or error before: {followup.total()}.** "
        f"After: {followup['passed']} passed, {followup['failures'] + followup['errors']} still failed or errored, "
        f"{followup['skipped']} skipped, {followup['missing']} missing.",
        "",
        f"**Previously passed, now failed or errored: {regressed}.**",
        "",
        f"### Expected tests ({total})",
        "",
        "| Before | After | Tests |",
        "| --- | --- | ---: |",
        *rows,
        "",
        "### All reported outcomes",
        "",
        "| Measure | Before | After |",
        "| --- | ---: | ---: |",
    ]
    first, last = report["before"], report["after"]
    lines.append(f"| Runner exit | {first['runner_exit']} | {last['runner_exit']} |")
    for key in tr.TOTALS:
        lines.append(f"| {key.title()} | {first['counts'][key]} | {last['counts'][key]} |")
    for key in ("missing", "unexpected"):
        lines.append(f"| {key.title()} | {first[key]} | {last[key]} |")
    lines.extend([
        "",
        "Reported outcomes can include unexpected tests and collection or unscoped results.",
        "",
        "**Missing** counts expected tests absent from the run. "
        "**Unexpected** counts tests outside the expected list.",
    ])
    return "\n".join(lines)


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--expected", action=Once, required=True, type=Path, help="shared JSON identity list")
    parser.add_argument("--revision", action=Once, required=True, help="shared full Git object ID")
    for side in ("before", "after"):
        parser.add_argument(f"--{side}", action=Once, required=True, type=Path, help="saved v2 receipt")
        parser.add_argument(f"--{side}-report", action="append", required=True, type=Path,
                            help="JUnit XML (repeatable)")
        parser.add_argument(f"--{side}-exit", action=Once, required=True, type=int,
                            help="captured runner exit")
    parser.add_argument("--markdown", action="count", default=0,
                        help="print a counts-only Markdown summary instead of JSON")
    args = parser.parse_args()
    if args.markdown > 1:
        parser.error("repeated --markdown")

    stage = "expected policy"
    try:
        expected = tr.policy(args.expected)
        stage = "before run"
        before, old = verify(args.before, args.before_report, args.before_exit, args.revision, expected)
        stage = "after run"
        after, new = verify(args.after, args.after_report, args.after_exit, args.revision, expected)
    except (OSError, ValueError, ET.ParseError, LookupError, RecursionError):
        print(f"INVALID: could not verify {stage}", file=sys.stderr)
        return 2

    pairs = Counter((old.get(key, "missing"), new.get(key, "missing")) for key in expected)
    report = {
        "schema": "test-receipt-rerun/v1",
        "before": before,
        "after": after,
        "transitions": [
            {"before": a, "after": b, "count": count} for (a, b), count in sorted(pairs.items())
        ],
    }
    print(markdown(report) if args.markdown else json.dumps(report, sort_keys=True))
    return 0 if after["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
