"""Validate an operator-supplied replay snapshot and derive its Git commit evidence."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
REPO = re.compile(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+")


def load_snapshot(path: Path, repo: str, pr: int, head: str) -> dict:
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(snapshot, dict)
        or type(snapshot.get("version")) is not int
        or snapshot["version"] != 1
    ):
        raise ValueError("expected a version 1 replay snapshot")
    if (
        not isinstance(snapshot.get("repo"), str)
        or snapshot["repo"].casefold() != repo.casefold()
        or type(snapshot.get("pr")) is not int
        or snapshot["pr"] != pr
        or snapshot.get("head_sha") != head
    ):
        raise ValueError("snapshot repository, PR or head does not match the requested replay")
    base = snapshot.get("base_sha")
    if not isinstance(base, str) or not SHA.fullmatch(base):
        raise ValueError("snapshot requires the full historical base_sha")
    if not all(isinstance(snapshot.get(key), str) for key in ("title", "body", "source")):
        raise ValueError("snapshot requires string title, body and source fields")
    if not snapshot["source"].strip():
        raise ValueError("snapshot source must identify the archived evidence")
    issues = snapshot.get("linked_issues")
    if not isinstance(issues, list):
        raise ValueError("snapshot requires a linked_issues list (use [] for no issues)")
    normalized_issues = []
    for issue in issues:
        if (
            not isinstance(issue, dict)
            or not isinstance(issue.get("repo"), str)
            or not REPO.fullmatch(issue["repo"])
            or type(issue.get("number")) is not int
            or issue["number"] < 1
            or not all(isinstance(issue.get(key), str) for key in ("title", "body"))
        ):
            raise ValueError("each linked issue requires repo, positive number, title and body")
        owner, name = issue["repo"].split("/")
        normalized_issues.append(
            {
                "number": issue["number"],
                "repository": {"owner": {"login": owner}, "name": name},
                "title": issue["title"],
                "body": issue["body"],
            }
        )
    return {
        "source": snapshot["source"],
        "base_sha": base,
        "title": snapshot["title"],
        "body": snapshot["body"],
        "closingIssuesReferences": normalized_issues,
    }


def pinned_commits(repo: str, base: str, head: str) -> list[dict]:
    git = ["git", "--no-replace-objects", "-C", repo]
    if subprocess.check_output([*git, "rev-parse", "--is-shallow-repository"]).strip() != b"false":
        raise ValueError("frozen Intent replay requires complete history for the pinned head")
    if subprocess.run([*git, "merge-base", "--is-ancestor", base, head], check=False).returncode:
        raise ValueError("frozen Intent replay base must be an ancestor of the pinned head")
    messages = subprocess.check_output(
        [
            *git,
            "log",
            "--reverse",
            "--no-show-signature",
            "--encoding=UTF-8",
            "-z",
            "--format=%H%x00%s%x00%b",
            f"{base}..{head}",
            "--",
        ],
        encoding="utf-8",
        errors="replace",
    )
    return (
        [
            {"oid": oid, "messageHeadline": subject, "messageBody": body}
            for oid, subject, body in zip(
                *[iter(messages.removesuffix("\0").split("\0"))] * 3, strict=True
            )
        ]
        if messages
        else []
    )


def main() -> int:
    operation, *args = sys.argv[1:]
    try:
        if operation == "snapshot":
            path, repo, pr, head = args
            result = load_snapshot(Path(path), repo, int(pr), head)
        elif operation == "commits":
            result = pinned_commits(*args)
        else:
            raise ValueError("unknown replay input operation")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Historical replay incomplete: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
