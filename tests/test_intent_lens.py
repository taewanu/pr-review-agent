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
import os
import re
import subprocess
from pathlib import Path

import pytest
from review_script_fixture import review_script_text

REPO_ROOT = Path(__file__).resolve().parent.parent
REVIEW_PR = REPO_ROOT / "daemon" / "review-pr.sh"
LIB = REPO_ROOT / "daemon" / "lib.sh"
AGENTS = REPO_ROOT / ".claude" / "agents"


def _array(name: str) -> list[str]:
    """The first `NAME=(...)` literal in review-pr.sh, split into elements."""
    body = review_script_text(REVIEW_PR)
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


def _routing_source() -> str:
    routing = review_script_text(REVIEW_PR).split("# Line-numbered diff for the agents", 1)[1]
    return routing.split("\n", 1)[1].split("GUIDANCE_BASENAME=", 1)[0]


def _intent_setup_source(source: str) -> str:
    return source[source.index("build_intent_file()") : source.index("PAYLOAD_FILE=")] + (
        _routing_source()
    )


def test_code_and_security_finder_working_tree_does_not_contain_pr_claims(tmp_path):
    source = review_script_text(REVIEW_PR)
    intent = _intent_setup_source(source)
    dispatch = source[
        source.index('role_count="${#LENS_LABELS[@]}"') : source.index(
            "# Confidence gate threshold"
        )
    ]
    script = f"""
    set -euo pipefail
    source "{LIB}"
    SCRIPT_DIR="{LIB.parent}"
    SCRATCH="$(make_clone_dir pr-review-test)"
    CODE_DIR="$(mktemp -d /tmp/pr-review-test-code.XXXXXX)"
    trap 'rm -rf "$(dirname "$SCRATCH")" "$CODE_DIR" "${{INTENT_DIR:-}}"' EXIT
    RAW_FILE="$CODE_DIR/.pr-review-raw.txt"
    NUMBERED_BASENAME=diff.txt
    NUMBERED_FILE="$SCRATCH/$NUMBERED_BASENAME"
    DIFF_FILE="$SCRATCH/diff"
    printf '%s\n' 'diff --git a/src/auth.py b/src/auth.py' >"$DIFF_FILE"
    INTENT_DIR=""
    INTENT_FILE=""
    GUIDANCE_BASENAME=""
    REVIEW_AGENT_TIMEOUT=10
    REVIEW_HARNESS=claude REVIEW_MODEL=test CODE_FINDER_COUNCIL_MODELS=first,second
    PRA_APP_ID=1
    PRA_INSTALLATION_ID=2
    meta='{{"body":"private-pr-description","closingIssuesReferences":[
      {{"number":123,"repository":{{"name":"repo","owner":{{"login":"owner"}}}}}}
    ]}}'
    run_with_app_token() {{ printf '%s' '{{"body":"private-linked-issue"}}'; }}
    run_agent() {{
      case "$6" in
        review-agent-code)
          [[ "$4" == "$CODE_DIR/"* && "$3" == "$PWD/"* ]] || return 1
          [[ "$5:$REVIEW_MODEL" == code:first || "$5:$REVIEW_MODEL" == code-2:second ]] || return 1
          if grep -rqE 'private-pr-description|private-linked-issue' .; then
            return 1
          fi
          printf '%s' "$5" >"$4"
          ;;
        review-agent-security)
          [[ "$5:$REVIEW_MODEL" == security:test && "$4" == "$CODE_DIR/"* ]] || return 1
          if grep -rqE 'private-pr-description|private-linked-issue' .; then
            return 1
          fi
          printf '%s' "$5" >"$4"
          ;;
        review-agent-intent)
          if [[ "$3" == "$PWD/"* ]]; then
            return 1
          fi
          grep -q private-pr-description "$3" && grep -q private-linked-issue "$3" || return 1
          printf '%s' intent >"$4"
          ;;
      esac
    }}
    {intent}
    {dispatch}
    [[ "$(<"$RAW_FILE")" == code && "$(<"${{LENS_RAW_FILES[1]}}")" == intent ]]
    [[ "$(<"$CODE_DIR/.pr-review-raw-security.txt")" == security ]]
    [[ "$(<"$CODE_DIR/.pr-review-raw-code-2.txt")" == code-2 ]]
    """
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=15,
        env={**os.environ, "PR_REVIEW_STATE_DIR": str(tmp_path / "state")},
    )
    assert result.returncode == 0, result.stderr


def test_editor_gets_pr_claims_only_through_its_prompt_for_intent_findings(tmp_path):
    source = review_script_text(REVIEW_PR)
    intent = _intent_setup_source(source)
    dispatch = source[
        source.index('role_count="${#LENS_LABELS[@]}"') : source.index(
            "# Confidence gate threshold"
        )
    ]
    editor = source[source.index("EDIT_ARGS=(") : source.index('log_step "applying edits"')]
    script = f"""
    set -euo pipefail
    source "{LIB}"
    SCRIPT_DIR="{LIB.parent}"
    SCRATCH="$(make_clone_dir pr-review-test)"
    trap 'rm -rf "$(dirname "$SCRATCH")" "${{INTENT_DIR:-}}"' EXIT
    RAW_FILE="$SCRATCH/.pr-review-raw.txt"
    NUMBERED_BASENAME=diff.txt
    NUMBERED_FILE="$SCRATCH/$NUMBERED_BASENAME"
    DIFF_FILE="$SCRATCH/diff"
    touch "$DIFF_FILE"
    GUIDANCE_BASENAME=""
    REVIEW_AGENT_TIMEOUT=10
    REVIEW_HARNESS=claude REVIEW_MODEL=test CODE_FINDER_COUNCIL_MODELS=first,second
    TRUNCATED_COUNT=0
    meta='{{"body":"private-pr-description"}}'
    INTENT_DIR=""
    INTENT_FILE=""
    run_agent() {{
      case "$6" in
        review-agent-code) printf '%s' code >"$4" ;;
        review-agent-intent)
          printf '%s' private-pr-description >"$4"
          printf '%s' private-pr-description >"$4.events"
          printf '%s' 0.25 >"$4.cost"
          ;;
        review-agent-editor)
          [[ "$3" != "$PWD/"* && "$3" == /tmp/* ]] || return 1
          [[ "$4" != "$PWD/"* && "$4" == /tmp/* ]] || return 1
          if grep -rF private-pr-description .; then
            return 1
          elif [[ "$?" -ne 1 ]]; then
            return 1
          fi
          case "$finding_type" in
            intent)
              grep -qF 'WHAT THE CHANGE SAYS IT DOES' "$3" || return 1
              grep -qF private-pr-description "$3" || return 1
              ;;
            *)
              if grep -qF private-pr-description "$3"; then return 1; fi
              ;;
          esac
          printf '%s' decisions >"$4"
          ;;
      esac
    }}
    {intent}
    {dispatch}
    [[ -f "$SCRATCH/.pr-review-raw-intent.txt.cost" ]]
    for finding_type in bug intent; do
      jq -n --arg type "$finding_type" \
        '{{summary: "private-pr-description", comments: [{{type: $type}}]}}' >"$AUTHOR_FILE"
      {editor}
      [[ "$(<"$INTENT_DIR/.pr-review-edit-raw-0.txt")" == decisions ]]
    done
    """
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=15,
        env={**os.environ, "PR_REVIEW_STATE_DIR": str(tmp_path / "state")},
    )
    assert result.returncode == 0, result.stderr


def _run_routing(
    tmp_path: Path,
    body: str,
    issue_count: int,
    *,
    path: str = "main.py",
    extra_path: str | None = None,
) -> list[str]:
    """Run the actual dispatch block with the metadata and diff of a single PR."""
    scripts = tmp_path / "daemon"
    scripts.mkdir(parents=True)
    for name in ("route_diff.py", "anchor_findings.py"):
        (scripts / name).symlink_to(REPO_ROOT / "daemon" / name)
    diff_file = tmp_path / "pr.diff"
    diff_file.write_text(
        "".join(
            f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-old\n+new\n"
            for p in (path, extra_path)
            if p
        )
    )
    script = (
        r"""
    set -euo pipefail
    SCRIPT_DIR="$1"
    SCRATCH="$2"
    DIFF_FILE="$3"
    NUMBERED_FILE="$SCRATCH/numbered"
    CODE_DIR="$SCRATCH/code-output"
    RAW_FILE="$CODE_DIR/.pr-review-raw.txt"
    INTENT_DIR=""
    INTENT_FILE=""
    trap '[[ -z "$INTENT_DIR" ]] || rm -rf -- "$INTENT_DIR"' EXIT
    meta="$4"
    build_intent_file() { echo run; }
    log_info() { printf '%s\n' "$*"; }
    """
        + _routing_source()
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
    output = _run_routing(tmp_path, "", 0, path="README.md")
    assert "intent role skipped: no description and no linked issue" in output
    assert output[-3:] == ["roles=code", "payloads=.pr-review-raw.txt", "verdict=prose-only"]


@pytest.mark.parametrize(
    ("path", "extra_path", "kind", "risky", "count"),
    [
        ("README.md", None, "tidying", False, 1),
        ("main.py", None, "behavior_change", False, 2),
        ("src/auth.py", None, "behavior_change", True, 2),
        ("main.py", "README.md", "mixed", False, 2),
    ],
)
def test_routing_selects_council_size_by_pr_kind(tmp_path, path, extra_path, kind, risky, count):
    output = _run_routing(tmp_path, "", 0, path=path, extra_path=extra_path)
    assert any(
        f"kind={kind} risky={str(risky).lower()} code_models={count} " in line for line in output
    )


@pytest.mark.parametrize("body", ["", "Test the login change."])
def test_security_dispatch_follows_risky_paths_independent_of_intent(tmp_path, body):
    risky = _run_routing(tmp_path / "risky", body, 0, path="src/auth.py")
    ordinary = _run_routing(tmp_path / "ordinary", body, 0, path="src/main.py")
    roles = "roles=code intent" if body else "roles=code"
    payloads = "payloads=.pr-review-raw.txt"
    if body:
        payloads += " .pr-review-raw-intent.txt"
    assert risky[-3:] == [
        roles + " security",
        payloads + " .pr-review-raw-security.txt",
        "verdict=behaviour",
    ]
    assert ordinary[-3:] == [roles, payloads, "verdict=behaviour"]
    assert "code_models=2" in risky[0] and "code_models=2" in ordinary[0]


def test_shared_contract_restricts_intent_type_and_severity():
    contract = (REPO_ROOT / "docs" / "finder-output.md").read_text()
    assert "| Intent | `intent` | `important`, `nit` |" in contract


def test_intent_file_carries_the_commit_messages_rung():
    # ADR 0038: commit messages joined the intent ladder for the refactor-claim
    # check. The builder must emit the section even when the fetch came back
    # empty, so the role reads a named gap instead of guessing.
    body = review_script_text(REVIEW_PR)
    assert "## Commit messages" in body, (
        "build_intent_file no longer writes the commit-messages section"
    )


def test_editor_verifies_intent_findings_against_the_intent_file():
    editor = (AGENTS / "review-agent-editor.md").read_text()
    assert "intent" in editor and "WHAT THE CHANGE SAYS IT DOES" in editor, (
        "the Verifier's drop rule would delete every intent finding (ADR 0035)"
    )
