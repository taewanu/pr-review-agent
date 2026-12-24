"""Classify a diff and select Finders before review (#354).

`route_diff.py route <diff-file> [--meta-stdin] [--repo-dir DIR]` prints
routing decisions as JSON. The optional stdin input is GitHub PR metadata.

Usage: `python3 route_diff.py <unified-diff-file>` exits 0 when the diff carries
behaviour, 1 when every changed path is prose.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from diff_paths import paths_in_diff  # noqa: E402

# An allowlist of prose, not a denylist of code: a file type nobody classified
# has to fall through to behaviour so it still reaches the code role. `.txt` is
# deliberately absent, since `requirements.txt` and `CMakeLists.txt` wear it;
# so is `.lock`, since a dependency bump changes what runs.
PROSE_SUFFIXES = (".md", ".rst", ".adoc")

# Agent definitions and project instructions are review behaviour written in
# markdown, so the suffix does not decide for them. Matched on any path segment,
# because a bundled checkout can carry them below the root.
BEHAVIOUR_NAMES = ("CLAUDE.md", "AGENTS.md")
BEHAVIOUR_DIRS = (".claude",)

RISKY_PATH_WORDS = frozenset(
    {
        "acl",
        "auth",
        "cert",
        "certificate",
        "cred",
        "credential",
        "crypto",
        "dockerfile",
        "haproxy",
        "helm",
        "jwt",
        "k8s",
        "login",
        "migration",
        "nginx",
        "oauth",
        "pam",
        "password",
        "permission",
        "policies",
        "policy",
        "rbac",
        "secret",
        "security",
        "session",
        "ssl",
        "sudoers",
        "tls",
        "token",
    }
)
RISKY_PATH_NAMES = frozenset({"schema.sql", "docker-compose"})

DEFAULT_SEMGREP_CONFIG = "p/security-audit"


def path_is_prose(path: str) -> bool:
    """True when the path carries no behaviour."""
    parts = Path(path).parts
    if any(part in BEHAVIOUR_DIRS for part in parts):
        return False
    if parts and parts[-1] in BEHAVIOUR_NAMES:
        return False
    return path.endswith(PROSE_SUFFIXES)


def has_executable_change(text: str) -> bool:
    """True unless every path the diff touches is prose.

    An empty or unparseable diff is behaviour: nothing to be confident about
    means nothing to skip on.
    """
    return classify_pr_kind(text) != "tidying"


def _classify_paths(paths: list[str]) -> str:
    has_prose = any(path_is_prose(path) for path in paths)
    if not has_prose:
        return "behavior_change"
    return "tidying" if all(path_is_prose(path) for path in paths) else "mixed"


def classify_pr_kind(diff_text: str) -> str:
    return _classify_paths(paths_in_diff(diff_text))


def find_risky_paths(paths: list[str]) -> list[str]:
    risky = []
    for path in paths:
        normalized = path.lower()
        filename = normalized.rsplit("/", 1)[-1]
        segments = re.split(r"[/._ -]+", path)
        words = {segment.lower() for segment in segments}
        for segment in segments:
            words.update(
                word.lower()
                for word in re.split(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", segment)
            )
        if (
            "/.github/workflows/" in f"/{normalized}"
            or filename in RISKY_PATH_NAMES
            or filename.endswith((".tf", ".tfvars", ".tf.json"))
            or filename.startswith(("dockerfile.", "docker-compose."))
            or re.fullmatch(r"compose(?:\..+)?\.ya?ml", filename)
            or any(
                word in RISKY_PATH_WORDS or word.removesuffix("s") in RISKY_PATH_WORDS
                for word in words
            )
        ):
            risky.append(path)
    return risky


def _resolve_semgrep_binary() -> str | None:
    checkout = Path(__file__).resolve().parent.parent
    candidates = [checkout / ".venv" / "bin" / "semgrep"]
    if sys.executable:
        candidates.insert(0, Path(sys.executable).absolute().with_name("semgrep"))
    for candidate in candidates:
        if binary := shutil.which(str(candidate)):
            return binary
    if binary := shutil.which("semgrep"):
        return str(Path(binary).absolute())
    return None


def _write_semgrep_locations(root: Path, diff: str, targets: list[str], results: list) -> None:
    from anchor_findings import Diff

    allowed = {target.removeprefix("./") for target in targets}
    changed = defaultdict(list)
    for path, side, line in sorted(Diff.parse(diff).changed_lines):
        if side == "new" and path in allowed:
            changed[path].append(line)
    matches = set()
    for result in results:
        if not isinstance(result, dict):
            continue
        path, rule = result.get("path"), result.get("check_id")
        start, end = result.get("start"), result.get("end")
        if not isinstance(path, str) or not isinstance(rule, str):
            continue
        path = path.removeprefix("./")
        if path not in changed or not re.fullmatch(r"[\w./-]{1,160}", rule):
            continue
        if not isinstance(start, dict) or not isinstance(end, dict):
            continue
        first, last = start.get("line"), end.get("line")
        if type(first) is not int or type(last) is not int or not 0 < first <= last:
            continue
        lines = changed[path]
        index = bisect_left(lines, first)
        if index < len(lines) and lines[index] <= last:
            matches.add((path, lines[index], rule))
    records = []
    for path, line, rule in sorted(matches):
        item = {"rule": rule, "path": path, "line": line}
        if len(json.dumps([*records, item])) <= 2048:
            records.append(item)
    if records:
        with (root / ".pr-review-semgrep.json").open("x") as output:
            json.dump(records, output)


def find_semgrep_risks(
    paths: list[str],
    repo_dir: Path,
    config: str = DEFAULT_SEMGREP_CONFIG,
    timeout: int = 60,
    *,
    context_diff: str | None = None,
) -> list[str]:
    """Return rule IDs for findings on surviving changed files."""
    targets = []
    try:
        root = repo_dir.resolve()
        for path in paths:
            relative = Path(path)
            if relative.is_absolute() or ".." in relative.parts or "\x00" in path:
                continue
            target = root / relative
            if target.is_file() and target.resolve() == target:
                targets.append(f"./{relative}")
        if not targets:
            return []
        binary = _resolve_semgrep_binary()
        if binary is None:
            print("Semgrep routing check unavailable: executable not found", file=sys.stderr)
            return []
        local_config = config != "auto" and not config.startswith(
            ("p/", "r/", "s/", "https://", "http://")
        )
        if local_config:
            config = str(Path(config).absolute())
        scan = subprocess.run(
            [
                binary,
                "--config",
                config,
                "--json",
                "--quiet",
                "--metrics=off",
                "--disable-version-check",
                "--disable-nosem",
                # Local rule IDs would otherwise include the operator's directory names.
                *(["--no-rewrite-rule-ids"] if local_config else []),
                "--",
                *targets,
            ],
            cwd=root,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        print("Semgrep routing check unavailable: executable or checkout missing", file=sys.stderr)
        return []
    except subprocess.TimeoutExpired:
        print(f"Semgrep routing check timed out after {timeout}s", file=sys.stderr)
        return []
    except OSError as exc:
        print(f"Semgrep routing check could not run: {exc.strerror}", file=sys.stderr)
        return []

    try:
        report = json.loads(scan.stdout)
    except ValueError:
        report = None
    results = report.get("results") if isinstance(report, dict) else None
    if not isinstance(results, list):
        print(
            f"Semgrep routing check returned invalid JSON (exit {scan.returncode})", file=sys.stderr
        )
        return []
    if scan.returncode or report.get("errors"):
        print(f"Semgrep routing check reported errors (exit {scan.returncode})", file=sys.stderr)
    elif context_diff and results:
        try:
            _write_semgrep_locations(root, context_diff, targets, results)
        except (OSError, ValueError):
            print("Semgrep locations unavailable", file=sys.stderr)
    return sorted(
        {
            result["check_id"]
            for result in results
            if isinstance(result, dict) and isinstance(result.get("check_id"), str)
        }
    )


_TEMPLATE_HEADINGS = frozenset(
    {
        "intent",
        "why",
        "summary",
        "description",
        "overview",
        "motivation",
        "context",
        "background",
        "changes",
        "what changed",
        "how",
        "test plan",
        "testing",
        "verification",
        "not verified",
        "notes",
        "additional notes",
        "breaking changes",
        "review notes",
        "type of change",
        "details",
    }
)
_CHECKLIST_HEADINGS = frozenset(
    {
        "checklist",
        "pre-merge checklist",
        "pr checklist",
        "review checklist",
        "self-review",
        "screenshots",
        "screen recordings",
    }
)
_REFS_HEADINGS = frozenset(
    {
        "referenced issues and prs",
        "related issues",
        "related prs",
        "references",
        "links",
        "issues",
        "linked issues",
    }
)
_NON_ACTIONABLE_STUBS = frozenset(
    {
        "",
        "none",
        "n/a",
        "na",
        "tbd",
        "todo",
        "wip",
        "nil",
        "null",
        "nothing",
        "(empty)",
        "(none)",
        "empty",
        "no",
        "yes",
        "done",
        "ok",
        "lgtm",
        "-",
        "--",
        "...",
        "fix",
        "bugfix",
        "update",
        "bump",
        "chore",
        "cleanup",
        "clean up",
        "lint",
        "format",
        "formatting",
        "typo",
        "typos",
        "nit",
        "nits",
        "minor",
        "test",
        "tests",
        "refactor",
        "refactoring",
        "style",
        "docs",
        "doc",
        "ci",
        "build",
        "deps",
        "dependencies",
        "version bump",
        "bump version",
        "release",
        "merge",
        "revert",
        "misc",
        "small fix",
        "minor fix",
        "quick fix",
        "minor cleanup",
        "minor update",
        "work in progress",
    }
)
_BOILERPLATE_CHECKLIST_ITEMS = frozenset(
    {
        "tests added",
        "added tests",
        "unit tests",
        "unit tests added",
        "tests pass",
        "tests passing",
        "all tests pass",
        "ran tests",
        "docs updated",
        "updated docs",
        "documentation updated",
        "lint passes",
        "lint pass",
        "linting passes",
        "lint clean",
        "ran lint",
        "pre-commit passes",
        "self-reviewed",
        "self reviewed",
        "changelog updated",
        "ready for review",
        "breaking change",
        "no breaking changes",
    }
)
_HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$")
_RULE_RE = re.compile(r"^[-*_]{3,}$")
_FENCE_RE = re.compile(r"^(?:```|~~~)")
_TASK_ITEM_RE = re.compile(r"^[-*+]\s+\[[ xX]\](?:\s+|$)")
_LIST_PREFIX_RE = re.compile(r"^(?:>\s*)*(?:(?:[-*+]|\d+\.)\s+)?(?:\[[ xX]\]\s*)?")
_DOOR_RE = re.compile(
    r"^door\s*:\s*(?:two-way|one-way)(?:\s*\|\s*(?:two-way|one-way))?$",
    re.IGNORECASE,
)
_TRAILER_RE = re.compile(
    r"^(?:co-authored-by|signed-off-by|reviewed-by|acked-by|tested-by|reported-by|change-id)\s*:",
    re.IGNORECASE,
)
_ISSUE_REF_PREFIX_RE = re.compile(
    r"^(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|related(?:\s+to)?|refs?|part\s+of|see|tracking)\s*:?\s*",
    re.IGNORECASE,
)
_ISSUE_REF_TOKEN_RE = re.compile(
    r"^(?:(?:[a-z0-9_.-]+/[a-z0-9_.-]+)?#\d*|https?://[^\s,;]+)$",
    re.IGNORECASE,
)
_ISSUE_REF_SEP_RE = re.compile(r"[\s,;]+")
_BARE_LINK_OR_IMAGE_RE = re.compile(
    r"^(?:!?\[[^\]]*\]\([^)]+\)|\[!\[[^\]]*\]\([^)]+\)\]\([^)]+\)|https?://\S+)$"
)


def _is_bare_issue_ref_line(content: str) -> bool:
    """Linear-time check for lines containing only issue references or bare URLs."""
    rest = _ISSUE_REF_PREFIX_RE.sub("", content).rstrip(".").strip()
    if not rest:
        return False
    tokens = [tok for tok in _ISSUE_REF_SEP_RE.split(rest) if tok]
    return bool(tokens) and all(_ISSUE_REF_TOKEN_RE.fullmatch(tok) for tok in tokens)


def _strip_html_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def _has_actionable_text(text: str) -> bool:
    """True when prose carries a concrete claim or requirement beyond boilerplate."""
    cleaned = _strip_html_comments(text)
    in_checklist = False
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line or _RULE_RE.fullmatch(line) or _FENCE_RE.match(line):
            continue
        heading = _HEADING_RE.match(line)
        is_checklist_task = False
        if heading:
            normalized_heading = heading.group(1).strip().rstrip(":").lower()
            if normalized_heading in _CHECKLIST_HEADINGS:
                in_checklist = True
                continue
            if normalized_heading in _TEMPLATE_HEADINGS or normalized_heading in _REFS_HEADINGS:
                in_checklist = False
                continue
            in_checklist = False
            line = heading.group(1).strip()
        elif in_checklist and _TASK_ITEM_RE.match(line):
            is_checklist_task = True
        content = _LIST_PREFIX_RE.sub("", line).strip()
        if (
            not content
            or _DOOR_RE.fullmatch(content)
            or _TRAILER_RE.match(content)
            or _is_bare_issue_ref_line(content)
            or _BARE_LINK_OR_IMAGE_RE.fullmatch(content)
        ):
            continue
        normalized = re.sub(r"[*_`]", "", content).strip(" .!:-").lower()
        normalized = " ".join(normalized.split())
        if normalized in _NON_ACTIONABLE_STUBS or (
            is_checklist_task and normalized in _BOILERPLATE_CHECKLIST_ITEMS
        ):
            continue
        return True
    return False


def _has_actionable_linked_issues(
    linked_issue_count: int,
    linked_issues: list[dict] | None = None,
) -> bool:
    if linked_issues is not None:
        for issue in linked_issues:
            if not isinstance(issue, dict):
                continue
            # Live `gh pr view` metadata only carries number/repository until
            # build_intent_file fetches the issue body; treat unfetched refs as actionable.
            if "body" not in issue and "title" not in issue:
                return True
            title = issue.get("title") if isinstance(issue.get("title"), str) else ""
            body = issue.get("body") if isinstance(issue.get("body"), str) else ""
            if _has_actionable_text(title) or _has_actionable_text(body):
                return True
        return False
    return linked_issue_count > 0


def classify_intent_input(
    body: str,
    linked_issue_count: int = 0,
    linked_issues: list[dict] | None = None,
) -> tuple[bool, str]:
    """Deterministically decide whether Intent Finder has an actionable requirement."""
    has_body = _has_actionable_text(body)
    has_issue = _has_actionable_linked_issues(linked_issue_count, linked_issues)
    if has_body and has_issue:
        return True, "description_and_linked_issue"
    if has_issue:
        return True, "linked_issue"
    if has_body:
        return True, "actionable_description"
    has_any_raw_input = bool(_strip_html_comments(body).strip()) or (
        bool(linked_issues) if linked_issues is not None else linked_issue_count > 0
    )
    if not has_any_raw_input:
        return False, "no_description_or_linked_issue"
    return False, "no_actionable_requirement"


def has_intent_input(
    body: str,
    linked_issue_count: int,
    linked_issues: list[dict] | None = None,
) -> bool:
    return classify_intent_input(body, linked_issue_count, linked_issues)[0]


def route_pr(
    diff_text: str,
    body: str = "",
    linked_issue_count: int = 0,
    *,
    linked_issues: list[dict] | None = None,
    semgrep_findings: list[str] | None = None,
    model_risky: bool = False,
    repo_dir: Path | None = None,
    semgrep_config: str = DEFAULT_SEMGREP_CONFIG,
    context: bool = False,
) -> dict:
    paths = paths_in_diff(diff_text)
    pr_kind = _classify_paths(paths)
    risky_paths = find_risky_paths(paths)
    if (
        semgrep_findings is None
        and repo_dir is not None
        and paths
        and not risky_paths
        and pr_kind != "tidying"
    ):
        semgrep_findings = find_semgrep_risks(
            paths, repo_dir, semgrep_config, context_diff=diff_text if context else None
        )
    risky = bool(risky_paths or semgrep_findings or model_risky)
    run_intent, intent_reason = classify_intent_input(body, linked_issue_count, linked_issues)
    return {
        "pr_kind": pr_kind,
        "risky": risky,
        "risky_paths": risky_paths,
        "semgrep_findings": semgrep_findings or [],
        "model_risky": model_risky,
        "code_finder_models": 2 if risky else 1,
        "run_intent_finder": run_intent,
        "intent_reason": intent_reason,
        "run_security_finder": risky,
    }


def _route_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="route_diff.py route")
    parser.add_argument("diff_file", type=Path)
    parser.add_argument("--meta-stdin", action="store_true")
    parser.add_argument("--model-risky", action="store_true")
    parser.add_argument("--repo-dir", type=Path)
    parser.add_argument("--context", action="store_true")
    parser.add_argument(
        "--semgrep-config", default=os.environ.get("SEMGREP_CONFIG") or DEFAULT_SEMGREP_CONFIG
    )
    args = parser.parse_args(argv)
    try:
        text = args.diff_file.read_text(errors="replace")
    except OSError:
        text = ""
    metadata = {}
    if args.meta_stdin:
        try:
            metadata = json.load(sys.stdin)
        except (ValueError, OSError):
            metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    body = metadata.get("body")
    issues = metadata.get("closingIssuesReferences")
    issue_list = issues if isinstance(issues, list) else None
    result = route_pr(
        text,
        body if isinstance(body, str) else "",
        len(issue_list) if issue_list is not None else 0,
        linked_issues=issue_list,
        model_risky=args.model_risky,
        repo_dir=args.repo_dir,
        semgrep_config=args.semgrep_config,
        context=args.context,
    )
    print(json.dumps(result))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) > 1 and argv[0] == "route":
        return _route_cli(argv[1:])
    if len(argv) != 1:
        print("usage: route_diff.py <unified-diff-file>", file=sys.stderr)
        return 2
    try:
        text = Path(argv[0]).read_text(errors="replace")
    except OSError:
        return 0  # unreadable diff: behaviour, like every other unknown
    return 0 if has_executable_change(text) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
