# Test Receipt

A test runner reports **1 passed, 0 failed**. Your checkout suite has two tests.
The runner is right about the one it ran. Should you accept the build?

Test Receipt checks existing JUnit XML against an independently reviewed list of
test identities. It records the exact report bytes by SHA-256 and a revision
you supply. Later, verification recomputes the result from the reports, list
and current revision. No test execution, Git access, network or dependencies.
Use Python 3.10+.

[Four passes, two failures, both times. What changed?](examples/rerun-review/summary.md)
One failing test passed, the other disappeared, and two passing tests
failed. An unexpected pass kept the totals identical.

## Try it

From the repo root in a POSIX shell, run these individually. The last three
checks deliberately exit 1. The sample revisions are fictional.

```sh
out=$(mktemp -d)
a=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
b=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
check() { python3 test_receipt.py "$@" --expected examples/expected.json; }

check create "$out/full.json" examples/full.xml --revision "$a"
check verify "$out/full.json" examples/full.xml --revision "$a"
# PASS passed=2 failures=0 errors=0 skipped=0 missing=0 unexpected=0

check verify "$out/full.json" examples/full.xml --revision "$b"
# MISMATCH: revision

check create "$out/partial.json" examples/partial.xml --revision "$a"
# BLOCK passed=1 failures=0 errors=0 skipped=0 missing=1 unexpected=0

check create "$out/skipped.json" examples/skipped.xml --revision "$a"
# BLOCK passed=1 failures=0 errors=0 skipped=1 missing=0 unexpected=0
```

## Did the failing test pass or disappear?

The runner reports **two passes** and exits zero on both reruns.
In [replaced.xml](examples/replaced.xml),
`test_discount` ran instead of the failing `test_total`. In [full.xml](examples/full.xml),
`test_total` passed. Compare each against [failed.xml](examples/failed.xml).

From the repo root, run these individually in a POSIX shell. The sample
revision and runner exits are fictional. The first two `record` calls
exit 1 but still write receipts.

```sh
out=$(mktemp -d)
rev=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
record() {
  python3 test_receipt.py create "$out/$1.json" "examples/$1.xml" \
    --expected examples/expected.json --revision "$rev" --runner-exit "$2"
}
compare() {
  python3 compare_rerun.py --expected examples/expected.json --revision "$rev" \
    --before "$out/failed.json" --after "$out/$1.json" \
    --before-report examples/failed.xml --after-report "examples/$1.xml" \
    --before-exit 1 --after-exit 0
}
record failed 1
record replaced 0
record full 0
compare replaced  # exit 1: failures → missing; one unexpected test
compare full      # exit 0: failures → passed
```

The comparison rechecks **both v2 receipts** against the same declared
revision and expected list. Supply both independently captured runner exits;
repeat `--before-report` or `--after-report` for additional XML files.
Invalid input or a mismatch exits **2** with no stdout. Otherwise the
**after** run determines the exit: **0** for pass, **1** for block.

The counts-only `test-receipt-rerun/v1` JSON summarizes `before` and `after`.
Each `transitions` row counts expected tests with the same pair of outcomes.
Unexpected tests count only in the run totals.
This cannot prove run order, authenticity or a fix. For job lists rather
than test results, see the [GitHub Actions attempt handoff](#offline-github-actions-attempt-handoff).

### Regenerate the Markdown review

`--markdown` prints a [GitHub-friendly report](examples/rerun-review/summary.md)
instead of JSON. Both receipts still have to verify, and exit codes are
unchanged. The table pairs only the six expected tests; the unexpected
pass counts in the reported totals.

Run from the repo root in a POSIX shell. Both fictional runners exited 1.
The two `create` commands and the comparison each exit **1** (blocked).
The example checks all three statuses and compares the temporary report
byte for byte. A match verifies the example, not a fix.

```sh
(
  set -e
  out=$(mktemp -d)
  demo=examples/rerun-review
  rev=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
  expect_block() {
    code=0
    "$@" || code=$?
    if [ "$code" -eq 0 ]; then echo "Expected a block" >&2; exit 1; fi
    [ "$code" -eq 1 ] || exit "$code"
  }
  for run in before after; do
    expect_block python3 -B test_receipt.py create "$out/$run.json" "$demo/$run.xml" \
      --expected "$demo/expected.json" --revision "$rev" --runner-exit 1
  done
  expect_block python3 -B compare_rerun.py --markdown \
    --expected "$demo/expected.json" --revision "$rev" \
    --before "$out/before.json" --before-report "$demo/before.xml" --before-exit 1 \
    --after "$out/after.json" --after-report "$demo/after.xml" --after-exit 1 > "$out/summary.md"
  cmp "$demo/summary.md" "$out/summary.md"
  cat "$out/summary.md"
)
```

## Use with your own reports

1. Commit a policy like [examples/expected.json](examples/expected.json). Each
   entry is an exact, case-sensitive `[suite name, classname, testcase name]`
   triple. All fields must be nonblank strings. Review changes independently;
   generating the list from today's XML defeats the missing-test check.
2. [Capture fresh reports](#capture-each-run-in-a-fresh-directory) for each
   invocation and record the full tested commit ID from a trusted source.
   Supply one or more report files. Options may appear between report paths;
   use `--` before any report paths that start with a hyphen. For example:
   ```sh
   python3 test_receipt.py create run.json first.xml second.xml --revision "$TESTED_SHA" --expected expected.json
   ```
3. Preserve the receipt separately from the reports. At review time supply the
   current **target** revision, not the ID copied out of the receipt. Resolve
   tags to full commit IDs before calling.
   ```sh
   python3 test_receipt.py verify run.json first.xml second.xml --revision "$TARGET_SHA" --expected expected.json
   ```

| Exit | Meaning |
| --- | --- |
| 0 | Every expected identity passed exactly once. On verify, all receipt fields also matched. |
| 1 | Valid reports but blocked results, or a receipt value changed. Create still writes blocked receipts; verifying one never passes. |
| 2 | Usage, input, unsupported format, wrong receipt field set or I/O error. Create never overwrites a file. |

Report order and filenames do not matter; even a whitespace edit inside a file
changes its digest. Policy order and JSON formatting do not matter. The policy
digest is SHA-256 of sorted triples serialized with Python's ASCII-escaped
compact JSON. Receipts contain counts and digests, not paths, test names or logs.

## Find which identities changed

When a receipt blocks because a test was missing or unexpected, add
`--show-identities` to the same command. This appends one sorted JSON triple
per missing or unexpected identity, without changing the receipt or exit code.
Verification prints those details only if the receipt matches the supplied
reports and policy. Invalid inputs and receipt mismatches do not print them.

This view is off by default. Use it locally if suite names, classnames or
parameterized test names could be sensitive; console output can be captured
in CI logs. Failed and skipped tests that match the expected list are still
blocked, but are not reported as missing.


## Consume a verified result locally

Use `verify --json` instead of parsing the human-readable verdict:

```sh
python3 test_receipt.py verify run.json first.xml second.xml --revision "$TARGET_SHA" --expected expected.json --json
```

If the receipt records a runner exit code, supply the original externally
captured value with `--runner-exit` as usual. Only an exact verification emits
one JSON object on stdout. Its schema is `test-receipt-verification/v1`, its
`outcome` is `verified_pass` (exit **0**) or `verified_block` (exit **1**), and
it includes the `counts` object (`passed`, `failures`, `errors`, `skipped`),
`missing` and `unexpected` totals, and `runner_exit` (an integer, or `null`
when unrecorded). A mismatch (exit **1**) or invalid input (exit **2**) produces
no stdout and keeps the usual stderr diagnostic. Consumers must not treat
an empty stdout or an absent runner exit as proof of success.

JSON mode does not include testcase identities, paths, XML text, revision, or
digests. It cannot be combined with `--show-identities`. Default output and
saved receipt files are unchanged. Verification confirms that the receipt
matches the supplied reports, policy, declared revision, and any supplied
runner exit; it does not authenticate their origin or associate them with
a run, job, or attempt.

## Capture each run in a fresh directory

A runner can leave existing XML untouched if it stops early or reporting is
disabled. An old full report plus a new zero exit (for example, a deselected
pytest run without XML output enabled) can verify as PASS. The receipt checks
the values supplied; it doesn't know which invocation produced the XML.

In a POSIX shell, give each invocation a new output directory. Never fall back
to an earlier report if the current destination is empty or missing:

```sh
out=$(mktemp -d) || exit 2
runner=0
python3 -m pytest --junitxml="$out/run.xml" || runner=$?
if [ ! -s "$out/run.xml" ]; then
  printf 'No current JUnit XML; no receipt (runner_exit=%s)\n' "$runner" >&2
  exit 2
fi
python3 test_receipt.py create "$out/run.json" "$out/run.xml" \
  --revision "$TESTED_SHA" --expected expected.json --runner-exit "$runner"
```

Keep the original report, receipt, and runner exit together. A fresh path
prevents accidental reuse; it doesn't authenticate run or attempt identity.

## Exercise the release check with pytest

If you already have pytest installed, run the fictional end-to-end example:

```sh
python3 examples/pytest_release_check.py
```

It uses an independently written expected list and captures the real runner
exit. A complete match passes. A deselected test with fresh XML blocks
although pytest exits 0. A collection failure records the error but supplies
neither expected identity. Both blocked receipts still verify as blocked.
A separate usage error and a zero exit without XML produce no receipt, even
though an earlier passing report still exists in the checkout.

The example uses temporary files, prints counts rather than test identities,
and makes no network calls. It was checked with pytest 9.2.0. Test Receipt
itself does not require pytest.

## GitLab CI copy-in example

[examples/gitlab-ci.yml](examples/gitlab-ci.yml) is a manual copy-in recipe,
not enabled in this repository. Use a runner that already has Python 3.10+
and pytest. Copy the job to your project's `.gitlab-ci.yml` with the
example scripts and checker available at their repository paths. For a real
release, replace the fictional tests and independently review the expected
identities.

The [GitLab JUnit report](https://docs.gitlab.com/ci/testing/unit_test_reports/)
is for display. The job status comes from the script, which propagates the
gate exit code; the recorded pytest exit is also printed and saved separately.
[Always-upload artifacts](https://docs.gitlab.com/ci/yaml/#artifactswhen)
retain the generated XML, receipt (even when blocked), expected list and
runner status on pass or failure, subject to runner upload/timeout limits.
If there's no current XML, the job fails without a receipt or a JUnit view.
Do not cache or reuse the output directory.

Run the same script locally from the repository root with pytest already
available. Run the commands individually; the last three deliberately fail.

```sh
sha=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  # fictional local revision
out=$(mktemp -d)
python3 examples/gitlab_gate.py --revision "$sha" --out "$out/full"
python3 examples/gitlab_gate.py --revision "$sha" --out "$out/partial" --scenario deselected
python3 examples/gitlab_gate.py --revision "$sha" --out "$out/no-xml" --scenario missing-xml
python3 examples/gitlab_gate.py --revision "$sha" --out "$out/collection" --scenario collection-error
```

| Scenario | pytest exit | Gate exit | Evidence |
| --- | ---: | ---: | --- |
| Complete | 0 | 0 | XML and passing receipt |
| Deselected | 0 | 1 | XML and blocked receipt |
| Missing XML | 0 | 2 | Runner status saved; no XML or receipt |
| Collection failed | 2 | 1 | XML and blocked receipt |

To verify a retained receipt, use the original XML, an independently
reviewed expected list and target revision, and the runner exit retained in
`runner-exit.txt`. Artifact retention and the supplied exit/revision are
not proof of what ran. The script was smoke-tested locally, not on a hosted
GitLab runner.

## Node's built-in JUnit reporter

Tested with Node 24.24.0. Put cases inside one level of named `describe`
blocks. Top-level tests produce cases without a suite; nested suites aren't
supported either. As an exception, an explicit Node-style unscoped skip or TODO can produce a blocked receipt.
A skipped `describe` and a skipped top-level test can look identical in XML.
Each marker adds one skip and supplies no test identity or coverage. A failing
TODO must also match the overlapping outcome rule below. Node can report a
failed file outside any suite, as in a module import or syntax failure.
An explicit failed-file wrapper adds one reported failure and no coverage;
the wrapper does not establish the cause. This narrow form requires explicit Node process-exit details and either
identical name/file fields or a relative name matching the final path
components of the absolute file field. This is a format check, not proof
of path identity. Signalled worker endings are not covered. File record strings
are compared exactly (not normalized or printed), separately from test
identities; relative and absolute aliases cannot be deduplicated. For example,
save this as `cart.test.cjs`:

```js
const { describe, test } = require('node:test');
const assert = require('node:assert/strict');
describe('cart', () => {
  test('empty', () => assert.equal([].length, 0));
  test('total', () => assert.equal(2 + 3, 5));
});
```

Node uses the suite name as the classname here. Save the reviewed policy
`[["cart","cart","empty"],["cart","cart","total"]]` as `cart.json`.
With `TESTED_SHA` set as above, run in a fresh output directory:

```sh
out=$(mktemp -d) || exit 2
runner=0
node --test --test-reporter=junit cart.test.cjs > "$out/cart.xml" || runner=$?
python3 test_receipt.py create "$out/run.json" "$out/cart.xml" \
  --revision "$TESTED_SHA" --expected cart.json --runner-exit "$runner"
```

A runner can fail outside the cases it wrote to XML. For example, Node can
report a passing test yet exit nonzero when a suite teardown fails. Conversely,
a skipped or TODO test may leave Node's exit code at zero. Pass
`--runner-exit` to require **both** a zero exit and passing XML evidence.
A nonzero exit creates a blocked receipt (exit 1) even if its case counts look
good. For several reports, supply the aggregate status of the actual run or
CI step; zero must mean that every producer command succeeded.

This opt-in adds `runner_exit` to the saved receipt (schema `test-receipt/v2`).
Repeat `--runner-exit` with the independently retained status at verification.
Without the flag, behavior, output, and the v1 schema stay unchanged. A v1
pass describes only the provided XML, not the runner's success. This tool
neither captures nor authenticates the runner exit itself. Verify against the
original XML, not a rerun: timing alone changes the digest.

Create serializes the receipt before opening the destination, then creates
the file exclusively. It does not need hard-link support. A disk error or
interruption during the write can still leave an incomplete file. Verify a
suspect receipt against its reports and policy, or retry with a new filename.
Create never overwrites or removes that file for you.

## Scope

- Flat `testsuite` or `testsuites` with direct suites and the unscoped Node
  skip/TODO and failed-file exceptions above. Every suite must have cases. No namespaces, DOCTYPE, duplicate report digests or repeated identities
  (including retries across shards). Duplicate identities show both locations
  using 1-based report, suite and testcase positions. Pytest may emit two XML
  cases for one test when both the test body and teardown fail; this remains
  invalid here. Review both outcomes directly in the pytest log rather than
  deleting one record to make the report pass. Maximum 32 reports, 4 MiB combined,
  50,000 elements per file, depth 5. Policy and receipt each limited to 4 MiB.
- Testcases support `name`, `classname`, optional `time`, `file`, `line`, and
  at most one of `failure`, `error`, `skipped` as a child. No marker means
  pass. A redundant `failure` attribute is allowed only with a `failure`
  child and never counts as a second failure. One exception to the single
  marker rule: Node's JUnit reporter can emit both a TODO skip and a test-code
  failure for an expected-failing TODO. The failure messages must match, with
  terminal CR/LF in the case attribute allowed. The receipt counts that identity once
  as skipped (never passed) and still checks Node's overlapping XML failure
  count. Vitest 4.1.12's default `vitest tests` JUnit wrapper can also report
  multiple failure details for one case (for example, with `expect.soft()`).
  With matching root and suite counters, that counts as one failed testcase,
  not multiple testcases or failures. This is a format check, not producer
  authentication. Other multi-marker shapes remain invalid. Text logs and suite
  properties are ignored. A testcase may also have one `properties` element containing only
  empty `property` elements with `name` and `value` attributes, as emitted by
  pytest's `record_property` in xunit1. This metadata does not affect identity
  or outcome and is covered by the report digest. Pytest may also record a
  collection failure or skip before it knows any testcase identity. An explicit
  empty classname with an error marked `collection failure` or a skip marked
  `collection skipped` counts toward errors or skips and blocks the gate, but
  does not satisfy any reviewed testcase identity. This also applies to those
  exact markers in pytest's `<testsuites name="pytest tests">` wrapper when
  `--junit-prefix` fills the collection classname (xunit1 or xunit2).
  A prior BLOCK receipt that counted a prefixed collection row as a testcase
  may mismatch; create a new receipt from the original XML and policy.
  Other missing or blank classnames remain invalid. If supplied, suite/root
  tests, failures, errors and skipped counters must agree; disabled must be
  zero. Other suite metadata is ignored. Use only producers with these
  conventions; this is not a universal JUnit schema validator.
- Revision is a **declaration**, checked for 40 or 64 hex characters and
  compared case-insensitively. An old receipt for a moved tag will mismatch;
  old XML relabeled at creation will not. This cannot prove what ran, detect
  a dirty checkout, measure code coverage or authenticate a receipt. Protect
  the original receipt and policy from replacement. Use patched Python and
  trusted local files; size limits are not a sandbox.

Run the CLI regression suite with `python3 -m unittest -v`.

[MIT](LICENSE)

## Offline GitHub Actions attempt handoff

A green rerun and a partial log archive do not show which jobs were listed in
each attempt. GitHub may rerun dependent jobs, and a partial rerun's archive
contains only rerun jobs. Use separately saved JSON from the
[attempt-specific jobs endpoint](https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run-attempt):
`GET /repos/{owner}/{repo}/actions/runs/{run_id}/attempts/{attempt_number}/jobs?per_page=100`.
Use a complete, nonempty single page for each supplied attempt (at most 100
jobs, 4 MiB per file). Don't use the generic run jobs endpoint or a logs
archive. The tool reads local JSON only; it makes no requests and never
downloads logs or runs jobs.

```sh
python3 actions_attempt_receipt.py examples/actions-attempt/older.json \
  examples/actions-attempt/latest.json --older-attempt 1 --latest-attempt 2 --show-jobs
```

In this fictional example, one Windows label was listed in each attempt,
first with a failure and later a success. The earlier Linux success wasn't
listed in the latest supplied snapshot. Two records share the later
`Package` label, so neither is selected as a match. The new `Artifact check`
is still queued. These are recorded observations, not an inherited result or
a claim about what executed. The input header must contain `total_count` and
`jobs`; each job needs an ID, run ID, head SHA, name, status and conclusion
(which can be null). The lists must agree on run ID and revision, and any
`run_attempt` present must agree with the caller's declared attempt number.
The output shows how many rows had that field. This does not authenticate
the snapshots or establish which attempt is actually latest.

The default handoff shows only counts. Add `--json` for the deterministic
`test-receipt-actions-attempt/v1` result; include exact job names and recorded
statuses/conclusions only with `--show-jobs`. Counts are by exact display
label, not job ID. A unique exact label on each side is not proof of the same
logical job (for example, reusable workflows can share display names).
Different labels are not guessed to be renames. Older-only means not
observed in the newer supplied response, not confirmed skipped, retained
or rerun. A valid comparison exits 0 even when labels are ambiguous, jobs
fail, or the newest supplied snapshot is still in progress. Invalid inputs
exit 2 with no report. This helper does not issue or verify a JUnit test
receipt; use the test gate above for test coverage and outcomes.

GitHub documents [rerunning jobs](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)
and [partial log archives](https://docs.github.com/en/actions/how-tos/monitor-workflows/use-workflow-run-logs)
separately.
