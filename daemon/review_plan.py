"""Select a review plan for the exact diff the daemon is about to review."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Literal

from diff_paths import changed_files
from route_diff import has_executable_change

WIDE_FILE_COUNT = 10
WIDE_LINE_COUNT = 400


def changed_line_count(diff: str) -> int:
    count = 0
    in_hunk = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@ "):
            in_hunk = True
        elif in_hunk and line.startswith(("+", "-")):
            count += 1
    return count


def select_plan(
    diff: str,
    *,
    scope: Literal["full", "increment"],
    has_claims: bool,
    prior_review: bool = False,
    dry_run: bool = False,
) -> dict:
    files = len(changed_files(diff))
    lines = changed_line_count(diff)
    verdict = "behaviour" if has_executable_change(diff) else "prose-only"
    if not files or files != sum(line.startswith("diff --git ") for line in diff.splitlines()):
        depth, depth_reason = "deep", "not all file changes could be classified"
    elif files >= WIDE_FILE_COUNT or lines >= WIDE_LINE_COUNT:
        depth, depth_reason = "deep", "diff meets the file or changed-line breadth threshold"
    elif verdict == "prose-only":
        depth, depth_reason = "prose", "all classified paths are prose"
    else:
        depth, depth_reason = "standard", "behaviour-bearing diff below the breadth thresholds"

    roles = ["code", "intent"] if has_claims else ["code"]
    if dry_run:
        later_mode, later_reason = "none", "dry-run does not act on existing findings"
    elif scope == "increment":
        later_mode, later_reason = "targeted", "old-side increment coordinates are available"
    elif prior_review:
        later_mode, later_reason = "all-open", "no usable increment for prior findings"
    else:
        later_mode, later_reason = "none", "first review has no prior findings to verify"

    return {
        "scope": scope,
        "diff": {"classification": verdict, "files": files, "changed_lines": lines},
        "review": {
            "pattern": "specialist-parallel-lanes" if has_claims else "single-code-reviewer",
            "roles": roles,
            "depth": depth,
            "reasons": [
                depth_reason,
                "a description or linked issue warrants a separate claim comparison"
                if has_claims
                else "no substantive description or linked issue",
            ],
        },
        "filter_edit": {
            "pattern": "builder-verifier",
            "when": "findings survive the deterministic gate and the editor is enabled",
            "otherwise": "no-op",
            "reason": "a fresh editor independently verifies surviving findings",
        },
        "replies": {
            "pattern": "batch-judge",
            "when": "eligible replies remain after dedup and deferral",
            "otherwise": "no-op",
            "reason": "one judge verifies the eligible threads at HEAD",
        },
        "later_commits": {
            "pattern": "fix-check" if later_mode != "none" else "no-op",
            "mode": later_mode,
            "reason": later_reason,
        },
        "status": {
            "pattern": "deterministic",
            "reason": "derive the check and comment verdict from finding thread state",
        },
        "not_selected": {
            "best-of-n": "no deterministic score ranks the correctness of competing reviews",
            "council": "no blind multi-model judging contract justifies the extra calls",
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("diff", type=Path)
    parser.add_argument("--scope", choices=("full", "increment"), required=True)
    parser.add_argument("--has-claims", action="store_true")
    parser.add_argument("--prior-review", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    plan = select_plan(
        args.diff.read_text(errors="replace"),
        scope=args.scope,
        has_claims=args.has_claims,
        prior_review=args.prior_review,
        dry_run=args.dry_run,
    )
    print(json.dumps(plan, separators=(",", ":")))


if __name__ == "__main__":
    main()
