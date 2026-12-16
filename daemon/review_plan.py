"""Select a review plan for the exact diff the daemon is about to review."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Literal

from diff_paths import _file_blocks, changed_files, paths_in_diff
from route_diff import has_executable_change

WIDE_FILE_COUNT = 10
WIDE_LINE_COUNT = 400
DEFAULT_GENERATOR_CAP = 6
DEFAULT_BEST_OF_N = 2
_AUTH_PATH = re.compile(
    r"(?:^|[/_.-])(?:auth|oauth|secrets?|credentials?|permissions?)(?:$|[/_.-])"
)
_CONTRACT_TEXT = re.compile(
    r"pr-review-agent:|PR_REVIEW_STATE_DIR|app_installation_id|checks:\s*write|"
    r"contents:\s*write|pull.requests:\s*write|\.pr-review-agent\b|"
    r"Status: (?:pass|block)|GITHUB_APP_(?:ID|PRIVATE_KEY)",
)
_REFERENCE = re.compile(r"[\w]+(?:[./-][\w]+)*")


def _risk_signals(diff: str) -> tuple[list[str], bool]:
    paths = [p.lower() for p in paths_in_diff(diff)]
    design = any(p.startswith(("docs/adr/", ".claude/agents/")) for p in paths)
    changed = "\n".join(
        line[1:]
        for line in diff.splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++ ", "--- "))
    )
    reasons = [
        reason
        for reason, matches in (
            (
                "authentication, secrets, or permission paths",
                any(_AUTH_PATH.search(p) for p in paths),
            ),
            ("GitHub workflow paths", any(p.startswith(".github/workflows/") for p in paths)),
            (
                "persisted state or review status contracts",
                any(
                    Path(p).stem
                    in {"resolution", "status_trail", "findings_index", "index_findings"}
                    or p.startswith((".pr-review-agent/", "state/"))
                    or p in {"docs/github-app.md", "daemon/create-review.sh"}
                    for p in paths
                )
                or bool(_CONTRACT_TEXT.search(changed)),
            ),
            ("architecture decisions or daemon agent definitions", design),
        )
        if matches
    ]
    return reasons, design


def independent_components(diff: str) -> list[list[str]]:
    """Coarse directory groups, joined by renames and visible references.

    Return no split when a root file, opaque block, or unmatched block could
    couple the groups. The diff cannot prove independence outside its context.
    """
    paths = changed_files(diff)
    blocks = _file_blocks(diff)
    if not paths or len(paths) != len(blocks) or any("/" not in p for p in paths):
        return []
    roots = {p.split("/", 1)[0] for p in paths}
    parent = dict(zip(roots, roots, strict=True))

    def root_of(group: str) -> str:
        while group != parent[group]:
            group = parent[group]
        return group

    def join(a: str, b: str) -> None:
        parent[root_of(b)] = root_of(a)

    aliases: dict[str, set[str]] = {}
    for p in paths:
        root = p.split("/", 1)[0]
        for name in (root, Path(p).name, Path(p).stem):
            aliases.setdefault(name.lower(), set()).add(root)
    for block in blocks:
        block_text = "\n".join(block)
        names = paths_in_diff(block_text)
        if (
            not names
            or any("/" not in p for p in names)
            or not any(line.startswith("@@ ") for line in block)
        ):
            return []
        block_roots = [p.split("/", 1)[0] for p in names]
        owner = block_roots[0]
        if any(root not in roots for root in block_roots):
            return []
        for root in block_roots[1:]:
            join(owner, root)
        for token in _REFERENCE.findall("\n".join(block[1:]).lower()):
            for part in re.split(r"[./]", token):
                for other in aliases.get(part, ()):
                    join(owner, other)
    groups: dict[str, list[str]] = {}
    for path in paths:
        groups.setdefault(root_of(path.split("/", 1)[0]), []).append(path)
    return list(groups.values())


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
    generator_cap: int = DEFAULT_GENERATOR_CAP,
    best_of_n: int = DEFAULT_BEST_OF_N,
    slot_cap: int | None = None,
    baseline: bool = False,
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

    risk, design = _risk_signals(diff)
    components = independent_components(diff)
    roots = {p.split("/", 1)[0] for p in changed_files(diff) if "/" in p}
    wide = files >= WIDE_FILE_COUNT or lines >= WIDE_LINE_COUNT
    # Shared global contracts and design work need whole-diff reasoning.
    shard = wide and len(components) > 1 and not risk
    council = design or (has_claims and len(roots) > 1)
    high_risk = any(
        reason != "architecture decisions or daemon agent definitions" for reason in risk
    )
    high_risk |= any(p.lower().startswith(".claude/agents/") for p in paths_in_diff(diff))
    repeated = high_risk or (council and not has_claims)
    baseline_jobs = [{"id": "code", "agent": "code"}]
    if has_claims:
        baseline_jobs.append({"id": "intent", "agent": "intent"})
    jobs = baseline_jobs.copy()
    patterns = {"builder-verifier": "fresh context verifies surviving findings"}
    if has_claims:
        patterns["specialist-review"] = "separate claim comparison"
    optional: dict[str, str] = {}
    if shard:
        jobs = [
            {"id": f"code-lane-{i}", "agent": "code", "paths": paths}
            for i, paths in enumerate(components, 1)
        ] + jobs[1:]
        optional["parallel-lanes"] = (
            "broad diff split by separate directories and visible references"
        )
    if risk:
        jobs.append({"id": "contract", "agent": "contract"})
        optional["specialist-review"] = "risk signals warrant an independent contract check"
    if repeated:
        jobs.extend({"id": f"code-repeat-{i}", "agent": "code"} for i in range(2, best_of_n + 1))
        if high_risk:
            optional["best-of-n"] = (
                "repeat independent code review for possible high-impact findings"
            )
    if council:
        optional["council"] = "fresh editor judges architecture findings without generator labels"
    # Reserve a full baseline attempt for generation, merge or editor failure.
    fallback_reason = None
    if baseline:
        fallback_reason = "baseline forced"
    elif optional and (
        len(jobs) + len(baseline_jobs) > generator_cap
        or (slot_cap is not None and len(jobs) > slot_cap)
    ):
        fallback_reason = "generator or slot cap would be exceeded"
    if fallback_reason:
        jobs = baseline_jobs
    else:
        patterns.update(optional)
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
            "roles": list(dict.fromkeys(job["agent"] for job in jobs)),
            "jobs": jobs,
            "depth": depth,
            "advanced": bool(optional) and fallback_reason is None,
            "fallback_reason": fallback_reason,
            "reasons": [
                depth_reason,
                "a description or linked issue warrants a separate claim comparison"
                if has_claims
                else "no substantive description or linked issue",
            ],
        },
        "assessment": {
            "risk": risk,
            "components": len(components),
            "architecture": council,
            "has_claims": has_claims,
        },
        "patterns": patterns,
        "parameters": {
            "generator_cap": generator_cap,
            "best_of_n": best_of_n if "best-of-n" in patterns else 0,
            "code_lanes": len(components) if "parallel-lanes" in patterns else 1,
            "generator_runs": len(jobs),
            "fallback_reserve": len(baseline_jobs) if optional and not fallback_reason else 0,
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
            "reason": (
                "one judge verifies the eligible threads at HEAD"
                if baseline
                else "a fresh second judge must agree before withdrawing a threaded finding"
            ),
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
            name: fallback_reason or reason
            for name, reason in (
                ("parallel-lanes", "no safely separable broad diff"),
                ("best-of-n", "no high-risk signal justifies repeated review"),
                ("council", "no architectural decision warrants blind judging"),
            )
            if name not in patterns
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("diff", type=Path)
    parser.add_argument("--scope", choices=("full", "increment"), required=True)
    parser.add_argument("--has-claims", action="store_true")
    parser.add_argument("--prior-review", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--generator-cap", type=int, choices=range(2, 21), default=DEFAULT_GENERATOR_CAP
    )
    parser.add_argument("--best-of-n", type=int, choices=(2, 3), default=DEFAULT_BEST_OF_N)
    parser.add_argument("--slot-cap", type=int)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    plan = select_plan(
        args.diff.read_text(errors="replace"),
        scope=args.scope,
        has_claims=args.has_claims,
        prior_review=args.prior_review,
        dry_run=args.dry_run,
        generator_cap=args.generator_cap,
        best_of_n=args.best_of_n,
        slot_cap=args.slot_cap,
        baseline=args.baseline,
    )
    print(json.dumps(plan, separators=(",", ":")))


if __name__ == "__main__":
    main()
