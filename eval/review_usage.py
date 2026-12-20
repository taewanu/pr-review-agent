#!/usr/bin/env python3
"""Show locally recorded model and tool usage for one pull request."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

TOOL_METRICS = ("read", "search", "shell", "other", "repeat", "reread", "context")


def nonnegative_int(value: object) -> str:
    valid = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return str(value) if valid else "unavailable"


def token_total(record: dict[str, object], name: str) -> str:
    usage = record.get("usage")
    if not isinstance(usage, list) or not usage:
        return "unavailable"
    values = [entry.get(name) for entry in usage if isinstance(entry, dict)]
    if len(values) != len(usage) or any(
        not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in values
    ):
        return "unavailable"
    return str(sum(values))


def text(record: dict[str, object], name: str) -> str:
    value = record.get(name)
    return value if isinstance(value, str) and value and value.isprintable() else "unavailable"


def render(record: dict[str, object]) -> str:
    dry_run = record.get("dry_run")
    mode = "dry-run" if dry_run is True else "live" if dry_run is False else "unavailable"
    tools = record.get("tools")
    tool_values = {
        name: nonnegative_int(tools.get(name)) if isinstance(tools, dict) else "unavailable"
        for name in TOOL_METRICS
    }
    fields = {
        "time": text(record, "ts"),
        "sha": text(record, "sha"),
        "role": text(record, "role"),
        "mode": mode,
        "harness": text(record, "harness"),
        "model": text(record, "model"),
        "tool_calls": nonnegative_int(record.get("tool_calls")),
        "input": token_total(record, "input_tokens"),
        "output": token_total(record, "output_tokens"),
        **tool_values,
    }
    return " ".join(f"{name}={value}" for name, value in fields.items())


def pr_key(url: object) -> tuple[str, str] | None:
    if not isinstance(url, str):
        return None
    match = re.match(
        r"https://github\.com/([a-z0-9-]+/[a-z0-9_.-]+)/pull/([1-9][0-9]*)(?=[/?#]|$)",
        url.lower(),
    )
    return match.groups() if match else None


def matching_records(ledger: Path, pr: tuple[str, str], sha: str | None):
    if not ledger.is_file():
        return
    with ledger.open("rb") as stream:
        for line in stream:
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(record, dict) or pr_key(record.get("pr")) != pr:
                continue
            if sha is not None and record.get("sha") != sha:
                continue
            yield record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr_url")
    parser.add_argument("--sha")
    args = parser.parse_args()
    pr = pr_key(args.pr_url)
    if pr is None:
        parser.error("expected a GitHub pull request URL")
    state_dir = Path(os.environ.get("PR_REVIEW_STATE_DIR") or "~/.pr-review-agent").expanduser()
    found = False
    for record in matching_records(state_dir / "usage-observations.jsonl", pr, args.sha):
        print(render(record))
        found = True
    if not found:
        print("No matching local usage records.", file=sys.stderr)


if __name__ == "__main__":
    main()
