"""Tests for the intent role's wiring into review-pr.sh (ADR 0035, ADR 0038).

The role itself is a prompt, so what is checkable here is the plumbing around
it: that the two parallel arrays stay index-aligned on the fixed role set, that
intent is the only role handed the intent file, and that a PR describing
nothing skips it instead of paying for a comparison with nothing on one side.

Array alignment is the one that would fail silently. LENS_LABELS and
LENS_RAW_FILES are matched by index (bash 3.2 has no associative arrays, ADR
0013), so an entry added to one of the two sends one role's output to the
other's raw file.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
REVIEW_PR = REPO_ROOT / "daemon" / "review-pr.sh"
AGENTS = REPO_ROOT / ".claude" / "agents"


def _array(name: str) -> list[str]:
    """The first `NAME=(...)` literal in review-pr.sh, split into elements."""
    body = REVIEW_PR.read_text()
    m = re.search(rf"(?ms)^{name}=\((.*?)\)$", body)
    assert m, f"{name} array not found in review-pr.sh"
    return m.group(1).split()


def test_role_arrays_stay_index_aligned():
    labels = _array("LENS_LABELS")
    raws = _array("LENS_RAW_FILES")
    assert len(labels) == len(raws), (
        f"role arrays diverged: {len(labels)} labels, {len(raws)} raw files"
    )
    assert labels == ["code", "intent"]


def test_every_role_label_has_an_agent():
    for label in _array("LENS_LABELS"):
        assert (AGENTS / f"review-agent-{label}.md").is_file(), (
            f"{label} role has no agent definition"
        )


def test_intent_is_the_only_role_given_the_intent_file():
    body = REVIEW_PR.read_text()
    for match in re.finditer(r'INTENT_BASENAME"?\s*$', body, re.M):
        window = body[: match.start()].rsplit("\n", 6)[-6:]
        assert any("intent" in line for line in window), (
            "the intent file is passed outside an intent-only branch"
        )


def _run_routing(
    tmp_path: Path, body: str, issue_count: int, *, path: str = "main.py", security_agent=False
) -> list[str]:
    """Run the actual dispatch block with the metadata and diff of a single PR."""
    scripts = tmp_path / "daemon"
    scripts.mkdir(parents=True)
    for name in ("route_diff.py", "anchor_findings.py"):
        (scripts / name).symlink_to(REPO_ROOT / "daemon" / name)
    if security_agent:
        agents = tmp_path / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "review-agent-security.md").touch()
    diff_file = tmp_path / "pr.diff"
    diff_file.write_text(
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"
    )
    routing = REVIEW_PR.read_text().split("# Line-numbered diff for the agents", 1)[1]
    routing = routing.split("\n", 1)[1].split("GUIDANCE_BASENAME=", 1)[0]
    script = (
        r"""
    set -euo pipefail
    SCRIPT_DIR="$1"
    SCRATCH="$2"
    DIFF_FILE="$3"
    NUMBERED_FILE="$SCRATCH/numbered"
    RAW_FILE="$SCRATCH/.pr-review-raw.txt"
    meta="$4"
    build_intent_file() { echo run; }
    log_info() { printf '%s\n' "$*"; }
    """
        + routing
        + r"""
    printf 'roles=%s\n' "${LENS_LABELS[*]}"
    printf 'payloads=%s\n' "${LENS_RAW_FILES[*]##*/}"
    printf 'verdict=%s\n' "$ROUTE_VERDICT"
    """
    )
    result = subprocess.run(
        [
            "bash",
            "-c",
            script,
            "routing-test",
            str(scripts),
            str(tmp_path),
            str(diff_file),
            json.dumps({"body": body, "closingIssuesReferences": [{}] * issue_count}),
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return result.stdout.splitlines()


def _skip_decision(tmp_path: Path, body: str, issue_count: int) -> str:
    return "run" if "run" in _run_routing(tmp_path, body, issue_count) else "skip"


def test_a_described_pr_runs_the_role(tmp_path):
    assert _skip_decision(tmp_path, "Moves the voice rules to the editor.", 0) == "run"


def test_an_undescribed_pr_skips_the_role(tmp_path):
    assert _skip_decision(tmp_path, "", 0) == "skip"
    assert _skip_decision(tmp_path / "whitespace", "   \n\n  ", 0) == "skip"


def test_template_boilerplate_alone_skips_the_role(tmp_path):
    # A PR template's HTML comments are text the author never wrote, so counting
    # them would run the role on every PR of every templated repo and find
    # nothing to compare the diff against.
    boilerplate = "<!-- Describe your change -->\n\n<!-- Tests? -->"
    assert _skip_decision(tmp_path, boilerplate, 0) == "skip"


def test_a_linked_issue_alone_runs_the_role(tmp_path):
    # An empty body still leaves something to check when the PR closes an issue:
    # the issue's own ask against the diff.
    assert _skip_decision(tmp_path, "", 1) == "run"


def test_the_skip_leaves_the_code_role(tmp_path):
    output = _run_routing(tmp_path, "", 0, path="README.md", security_agent=True)
    assert "intent role skipped: no description and no linked issue" in output
    assert output[-3:] == ["roles=code", "payloads=.pr-review-raw.txt", "verdict=prose-only"]


@pytest.mark.parametrize("security_agent", [False, True])
def test_security_dispatch_requires_risky_path_and_installed_agent(tmp_path, security_agent):
    output = _run_routing(
        tmp_path, "Test the login change.", 0, path="src/auth.py", security_agent=security_agent
    )
    roles = "roles=code intent"
    payloads = "payloads=.pr-review-raw.txt .pr-review-raw-intent.txt"
    if security_agent:
        roles += " security"
        payloads += " .pr-review-raw-security.txt"
    else:
        assert any("Security finder selected by router but skipped" in line for line in output)
    assert output[-3:] == [roles, payloads, "verdict=behaviour"]


def test_intent_agent_forbids_the_other_types():
    agent = (AGENTS / "review-agent-intent.md").read_text()
    assert 'type="intent"' in agent, "the intent agent does not pin its type"
    assert 'severity="pre_existing"' in agent, (
        "the intent agent does not forbid pre_existing, which the pipeline drops"
    )


def test_intent_file_carries_the_commit_messages_rung():
    # ADR 0038: commit messages joined the intent ladder for the refactor-claim
    # check. The builder must emit the section even when the fetch came back
    # empty, so the role reads a named gap instead of guessing.
    body = REVIEW_PR.read_text()
    assert "## Commit messages" in body, (
        "build_intent_file no longer writes the commit-messages section"
    )


def test_editor_verifies_intent_findings_against_the_intent_file():
    editor = (AGENTS / "review-agent-editor.md").read_text()
    assert "intent" in editor and ".pr-review-intent.md" in editor, (
        "the editor's drop rule would delete every intent finding (ADR 0035)"
    )
