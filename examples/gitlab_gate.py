"""Run a fictional pytest release gate and keep evidence for this attempt only."""

import argparse
from importlib.util import find_spec
import json
import sys
from pathlib import Path
import tempfile

from pytest_release_check import CHECKER, EXPECTED, TESTS, run, run_pytest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, help="independent tested commit ID")
    parser.add_argument("--out", type=Path, default=Path("test-receipt-artifacts"),
                        help="a new output directory, whose parent already exists")
    parser.add_argument("--scenario", choices=("complete", "deselected", "missing-xml",
                                                "collection-error"), default="complete")
    args = parser.parse_args()
    if find_spec("pytest") is None:
        parser.exit(2, "This example requires pytest in the current environment.\n")
    output = args.out.absolute()
    try:
        output.mkdir()
    except OSError:
        parser.exit(2, "Cannot exclusively create a fresh artifact directory.\n")

    xml = output / "run.xml"
    expected = output / "expected.json"
    expected.write_text(json.dumps(EXPECTED) + "\n", encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="test-receipt-gitlab-") as directory:
        work = Path(directory)
        (work / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        tests = ('raise RuntimeError("fictional collection failure")\n'
                 if args.scenario == "collection-error" else TESTS)
        (work / "test_checkout.py").write_text(tests, encoding="utf-8")
        options = [] if args.scenario == "missing-xml" else [f"--junitxml={xml}"]
        if args.scenario == "deselected":
            options += ["-k", "test_empty"]
        runner = run_pytest(work, *options)
        (output / "runner-exit.txt").write_text(f"{runner.returncode}\n", encoding="ascii")
        print(f"pytest exit: {runner.returncode}", flush=True)
        if not xml.is_file():
            parser.exit(2, "NO CURRENT XML; no receipt.\n")

        gate = run(work, [CHECKER, "create", output / "run.json", xml,
                          "--expected", expected, "--revision", args.revision,
                          "--runner-exit", str(runner.returncode)])
    if gate.stdout:
        print(gate.stdout, end="")
    if gate.stderr:
        print(gate.stderr, end="", file=sys.stderr)
    return gate.returncode


if __name__ == "__main__":
    raise SystemExit(main())
