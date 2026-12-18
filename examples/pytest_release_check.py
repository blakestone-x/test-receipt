"""Run three fictional pytest release checks; requires pytest already installed."""

from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


CHECKER = Path(__file__).resolve().parents[1] / "test_receipt.py"
REVISION = "a" * 40
EXPECTED = [
    ["pytest", "test_checkout", "test_empty"],
    ["pytest", "test_checkout", "test_total"],
]
TESTS = """def test_empty():
    assert not []

def test_total():
    assert 2 + 3 == 5
"""


def run(cwd, args, env=None):
    return subprocess.run([sys.executable, *args], cwd=cwd, env=env,
                          capture_output=True, encoding="utf-8", timeout=20)


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def example(cwd, title, code, missing, errors, *, tests=TESTS, select=()):
    cwd.mkdir()
    (cwd / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (cwd / "test_checkout.py").write_text(tests, encoding="utf-8")
    (cwd / "expected.json").write_text(json.dumps(EXPECTED), encoding="utf-8")
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(key, None)
    runner = run(cwd, [
        "-m", "pytest", "-q", "-c", "pytest.ini", "-p", "no:cacheprovider",
        "-o", "junit_family=xunit2", "--junitxml=run.xml", "test_checkout.py", *select,
    ], env)
    require(runner.returncode == code and (cwd / "run.xml").is_file(),
            f"{title}: expected pytest exit {code} and a JUnit file.")

    inputs = ["run.json", "run.xml", "--expected", "expected.json", "--revision", REVISION,
              "--runner-exit", str(runner.returncode)]
    wanted = int(bool(missing or errors or code))
    created = run(cwd, [CHECKER, "create", *inputs])
    require(created.returncode == wanted and not created.stderr,
            f"{title}: unexpected receipt creation result.")
    receipt = json.loads((cwd / "run.json").read_text(encoding="utf-8"))
    require(receipt["schema"] == "test-receipt/v2" and receipt["runner_exit"] == code
            and receipt["pass"] is (not wanted) and receipt["missing"] == missing
            and receipt["unexpected"] == 0 and receipt["counts"]["errors"] == errors,
            f"{title}: unexpected counts in receipt.")
    verified = run(cwd, [CHECKER, "verify", *inputs])
    require(verified.returncode == wanted and verified.stdout == created.stdout
            and not verified.stderr, f"{title}: report did not verify as expected.")
    # Print only the ordinary summary, not pytest's case-level output.
    print(f"{title}: {verified.stdout.strip()}")


def main():
    require(find_spec("pytest") is not None, "This example requires pytest in the current environment.")
    with tempfile.TemporaryDirectory(prefix="test-receipt-pytest-") as directory:
        root = Path(directory)
        example(root / "complete", "Complete", 0, 0, 0)
        example(root / "deselected", "Deselected", 0, 1, 0, select=("-k", "test_empty"))
        example(root / "collection", "Collection failure", 2, 2, 1,
                tests='raise RuntimeError("fictional collection failure")\n')


if __name__ == "__main__":
    main()
