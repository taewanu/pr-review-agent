"""Single-PR workflow must fail closed before posting against a different commit."""

import os
import subprocess
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parents[1] / "daemon"
URL = "https://github.com/owner/repo/pull/1"
HEAD = "a" * 40
LIVE = ["--workflow-live", HEAD]


@pytest.mark.parametrize(
    "args",
    [
        ["--workflow-live"],
        ["--workflow-live", "abcdef"],
        ["--workflow-live", HEAD.upper()],
        [*LIVE, "--dry-run"],
        ["--dry-run", *LIVE],
        ["--at-sha", HEAD, "--base-sha", HEAD, *LIVE],
        [*LIVE, "--at-sha", HEAD, "--base-sha", HEAD],
        ["--at-sha", HEAD],
        ["--base-sha", HEAD],
        ["--at-sha", HEAD, "--base-sha", "main"],
        ["--at-sha", HEAD, "--base-sha", HEAD, "--replay-snapshot", "input.json"],
        ["--at-sha", HEAD, "--base-sha", HEAD, "--last-sha", HEAD],
        ["--workflow-test", *LIVE],
        [*LIVE, "--workflow-test"],
        ["--workflow-test", "--last-sha", HEAD],
        ["--last-sha", "--workflow-test"],
        ["--app-id", "--workflow-test"],
    ],
)
def test_conflicting_flags_stop_before_preflight(args):
    result = subprocess.run(
        ["bash", DAEMON / "review-pr.sh", *args, URL],
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert "harness:" not in result.stderr
