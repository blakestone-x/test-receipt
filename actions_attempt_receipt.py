"""Compare two saved, attempt-specific GitHub Actions job lists offline."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import sys

from test_receipt import read, require, unique_object


MAX_JOBS = 100
GROUPS = ("both_same_label", "older_only", "latest_only", "ambiguous")


def positive(value):
    return type(value) is int and value > 0


def token(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z_]{0,39}", value)


def load_attempt(path, attempt):
    try:
        body = json.loads(read(path).decode("utf-8"), object_pairs_hook=unique_object)
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("cannot read bounded UTF-8 job list JSON") from exc
    require(isinstance(body, dict), "expected a jobs object")
    jobs = body.get("jobs")
    count = body.get("total_count")
    require(type(count) is int and 1 <= count <= MAX_JOBS and
            isinstance(jobs, list) and len(jobs) == count,
            "expected one complete, nonempty job page (total_count must equal rows, maximum 100)")
    ids, labels = set(), defaultdict(list)
    context = None
    has_attempt = 0
    for job in jobs:
        require(isinstance(job, dict), "invalid job row")
        job_id, run_id, revision = job.get("id"), job.get("run_id"), job.get("head_sha")
        require(positive(job_id) and positive(run_id) and
                isinstance(revision, str) and re.fullmatch(r"[a-fA-F0-9]{40}", revision),
                "invalid job ID, run ID or head SHA")
        require(job_id not in ids, "duplicate job ID in a list")
        ids.add(job_id)
        item_context = (run_id, revision.lower())
        require(context is None or item_context == context, "mixed run IDs or head SHAs in a list")
        context = item_context
        if "run_attempt" in job:
            value = job["run_attempt"]
            require(positive(value) and value == attempt,
                    "job run_attempt disagrees with the declared attempt")
            has_attempt += 1
        name, status, conclusion = job.get("name"), job.get("status"), job.get("conclusion")
        require(isinstance(name, str) and name.strip() and len(name) <= 256,
                "invalid job display name")
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("invalid job display name") from None
        require(token(status) and "conclusion" in job and (conclusion is None or token(conclusion)),
                "invalid job status or conclusion")
        labels[name].append((job_id, {"status": status, "conclusion": conclusion}))
    return context, ids, labels, has_attempt


def reconcile(older_attempt, older, latest_attempt, latest, *, show_jobs):
    require(positive(older_attempt) and positive(latest_attempt) and older_attempt < latest_attempt,
            "attempt numbers must be positive and strictly increasing")
    op, oi, ol, ob = load_attempt(older, older_attempt)
    lp, li, ll, lb = load_attempt(latest, latest_attempt)
    require(op == lp, "lists disagree on run ID or head SHA")
    require(oi.isdisjoint(li), "the same job ID occurs in both supposed attempts")

    counts = dict.fromkeys(GROUPS, 0)
    rows = []
    for name in sorted(ol.keys() | ll.keys()):
        before, after = ol.get(name, []), ll.get(name, [])
        if len(before) > 1 or len(after) > 1:
            group = "ambiguous"
        elif before and after:
            group = "both_same_label"
        else:
            group = "older_only" if before else "latest_only"
        counts[group] += 1
        if show_jobs:
            rows.append({
                "label": name, "group": group,
                "older": [item for _, item in sorted(before)],
                "latest_supplied": [item for _, item in sorted(after)],
            })
    return {
        "schema": "test-receipt-actions-attempt/v1",
        "older": {"attempt": older_attempt, "jobs": len(oi), "job_attempt_fields": ob},
        "latest_supplied": {"attempt": latest_attempt, "jobs": len(li), "job_attempt_fields": lb},
        "display_label_counts": counts,
        "labels": rows if show_jobs else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("older_jobs", type=Path)
    parser.add_argument("latest_jobs", type=Path)
    parser.add_argument("--older-attempt", type=int, required=True)
    parser.add_argument("--latest-attempt", type=int, required=True, help="number of the latest supplied snapshot")
    parser.add_argument("--show-jobs", action="store_true", help="include exact display labels and recorded statuses")
    parser.add_argument("--json", action="store_true", help="print the versioned result instead of text")
    args = parser.parse_args()
    try:
        report = reconcile(
            args.older_attempt, args.older_jobs, args.latest_attempt, args.latest_jobs,
            show_jobs=args.show_jobs,
        )
    except ValueError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True))
        return 0
    for key in ("older", "latest_supplied"):
        item = report[key]
        print(f"{key.replace('_', ' ').capitalize()} attempt {item['attempt']}: "
              f"{item['jobs']} jobs listed; {item['job_attempt_fields']} with a matching run_attempt field.")
    counts = report["display_label_counts"]
    print(f"Display labels: {counts['both_same_label']} observed in both, "
          f"{counts['older_only']} older only, {counts['latest_only']} latest supplied only, "
          f"{counts['ambiguous']} ambiguous.")
    for row in report["labels"] or []:
        # Escape all displayed data including terminal control characters.
        print(f"  {row['group']}: {json.dumps(row['label'])}; "
              f"older={json.dumps(row['older'])}; latest={json.dumps(row['latest_supplied'])}")
    print("No job identity, carry-forward result, actual latest attempt, or test verdict is proven.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
