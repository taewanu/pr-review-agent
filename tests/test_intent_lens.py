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


def _pack_source(source: str) -> str:
    end = source.index("# Wall-clock backstop")
    start = source.rindex('if [[ -z "${BOUNDED_STATE:-}" ]]', 0, end)
    return source[start:end]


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
    git -C "$SCRATCH" init -q
    git -C "$SCRATCH" -c user.name=Tester -c user.email=test@example.com \
      commit --allow-empty -m private-commit-message >/dev/null
    printf '%s\n' 'diff --git a/src/auth.py b/src/auth.py' '+source-only-text' >"$DIFF_FILE"
    INTENT_DIR=""
    INTENT_FILE=""
    GUIDANCE_BASENAME=""
    REVIEW_AGENT_TIMEOUT=10
    REVIEW_HARNESS=claude REVIEW_MODEL=test CODE_FINDER_COUNCIL_MODELS=first,second
    PRA_APP_ID=1
    PRA_INSTALLATION_ID=2
    meta='{{"body":"private-pr-description","title":"private-pr-title",
      "commits":[{{"oid":"1234567890","messageHeadline":"private-commit-message"}}],
      "closingIssuesReferences":[
      {{"number":123,"repository":{{"name":"repo","owner":{{"login":"owner"}}}}}}
    ]}}'
    run_with_app_token() {{ printf '%s' '{{"body":"private-linked-issue"}}'; }}
    run_agent() {{
      [[ ! -e .git && -f .pr-review-context.txt ]] || return 1
      grep -qF .pr-review-context.txt "$3" || return 1
      grep -q 'copy the exact quote from diff without its diff marker' "$3" || return 1
      grep -q '2 a/src/auth.py b/src/auth.py' "$3" || return 1
      if grep -q 'source-only-text' "$3"; then return 1; fi
      grep -q 'Do not run tests or builds' "$3" || return 1
      case "$6" in
        review-agent-code)
          [[ "$4" == "$CODE_DIR/"* && "$3" == "$PWD/"* ]] || return 1
          [[ "$5:$REVIEW_MODEL" == code:first || "$5:$REVIEW_MODEL" == code-2:second ]] || return 1
          if grep -rqE 'private-(pr-title|commit-message|pr-description|linked-issue)' .; then
            return 1
          fi
          printf '%s' "$5" >"$4"
          ;;
        review-agent-security)
          [[ "$5:$REVIEW_MODEL" == security:test && "$4" == "$CODE_DIR/"* ]] || return 1
          if grep -rqE 'private-(pr-title|commit-message|pr-description|linked-issue)' .; then
            return 1
          fi
          printf '%s' "$5" >"$4"
          ;;
        review-agent-intent)
          if [[ "$3" == "$PWD/"* ]]; then
            return 1
          fi
          grep -q private-pr-description "$3" && grep -q private-linked-issue "$3" || return 1
          grep -q private-pr-title "$3" && grep -q private-commit-message "$3" || return 1
          printf '%s' intent >"$4"
          ;;
      esac
    }}
    {intent}
    {_pack_source(source)}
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


@pytest.mark.parametrize("bounded", [False, True])
def test_editor_receives_pr_claims_only_for_bounded_intent_findings(tmp_path, bounded):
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
    CODE_DIR="$(mktemp -d /tmp/pr-review-test-code.XXXXXX)"
    trap 'rm -rf "$(dirname "$SCRATCH")" "$CODE_DIR" "${{INTENT_DIR:-}}"' EXIT
    NUMBERED_BASENAME=diff.txt
    NUMBERED_FILE="$SCRATCH/$NUMBERED_BASENAME"
    DIFF_FILE="$SCRATCH/diff"
    printf '%s\n' '--- a/main.py' '+++ b/main.py' '@@ -1 +1 @@' '-old()' '+new()' >"$DIFF_FILE"
    cp "$DIFF_FILE" "$NUMBERED_FILE"
    BOUNDED_STATE="{"state" if bounded else ""}"
    check_review_budget() {{ :; }}
    GUIDANCE_BASENAME=""
    REVIEW_AGENT_TIMEOUT=10
    REVIEW_HARNESS=claude REVIEW_MODEL=test CODE_FINDER_COUNCIL_MODELS=first,second
    TRUNCATED_COUNT=0
    meta='{{"body":"private-pr-description"}}'
    INTENT_DIR=""
    INTENT_FILE=""
    run_agent() {{
      case "$6" in
        review-agent-risk-check) printf '%s' '{{"risky":false}}' >"$4" ;;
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
          if [[ -n "$BOUNDED_STATE" && "$finding_type" == intent ]]; then
            grep -qF 'WHAT THE CHANGE SAYS IT DOES' "$3" || return 1
            grep -qF private-pr-description "$3" || return 1
          elif grep -qF private-pr-description "$3"; then
            return 1
          fi
          if [[ -z "$BOUNDED_STATE" ]]; then
            grep -qF .pr-review-context.txt "$3" || return 1
          fi
          if [[ -z "$BOUNDED_STATE" && "$finding_type" == intent ]]; then
            grep -qF '"source": "new()"' "$3" || return 1
          fi
          printf '%s' decisions >"$4"
          ;;
      esac
    }}
    {intent}
    {"" if bounded else _pack_source(source)}
    {dispatch}
    [[ -f "$SCRATCH/.pr-review-raw-intent.txt.cost" ]]
    for finding_type in bug intent; do
      jq -n --arg type "$finding_type" \
        '{{summary: "private-pr-description", comments: [{{type: $type, path: "main.py",
          line: 1, intent_claim: "private-pr-description"}}]}}' \
        >"$AUTHOR_FILE"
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
    risk_response: str = '{"risky":false}',
    added: str = "new",
    risk_model: str = "",
) -> list[str]:
    """Run the actual dispatch block with the metadata and diff of a single PR."""
    scripts = tmp_path / "daemon"
    scripts.mkdir(parents=True)
    for name in ("route_diff.py", "anchor_findings.py", "review_context.py", "ui_events.py"):
        (scripts / name).symlink_to(REPO_ROOT / "daemon" / name)
    diff_file = tmp_path / "pr.diff"
    diff_file.write_text(
        "".join(
            f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-old\n+{added}\n"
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
    NUMBERED_BASENAME=numbered
    NUMBERED_FILE="$SCRATCH/$NUMBERED_BASENAME"
    CODE_DIR="$SCRATCH/code-output"
    RAW_FILE="$CODE_DIR/.pr-review-raw.txt"
    mkdir "$CODE_DIR"
    INTENT_DIR=""
    INTENT_FILE=""
    trap '[[ -z "$INTENT_DIR" ]] || rm -rf -- "$INTENT_DIR"' EXIT
    meta="$4"
    export PR_REVIEW_STATE_DIR="$SCRATCH/state"
    export PRA_UI_EVENTS="$SCRATCH/events"
    touch "$PRA_UI_EVENTS"
    source "$5"
    REVIEW_HARNESS=claude REVIEW_MODEL=default REVIEW_EFFORT=high
    RISK_CHECK_MODEL="$7"
    require_review_harness() { touch "$CODE_DIR/cli-checked"; return 1; }
    risk_response="$6"
    run_agent() {
      [[ "$1:$5:$6:$REVIEW_MODEL" == read-only:risk-check:review-agent-risk-check:haiku &&
         "$PWD" != "$SCRATCH" && -z "$(ls -A)" ]] || return 99
      cmp "$NUMBERED_FILE" "$3" || return 99
      touch "$CODE_DIR/risk-check-called"
      if [[ "$risk_response" == exit-error ]]; then
        return 1
      fi
      printf '%s\n' "$risk_response" >"$4"
    }
    build_intent_file() { echo run; }
    log_info() { printf '%s\n' "$*"; }
    """
        + _routing_source()
        + _pack_source(review_script_text(REVIEW_PR))
        + r"""
    printf 'roles=%s\n' "${LENS_LABELS[*]}"
    printf 'payloads=%s\n' "${LENS_RAW_FILES[*]##*/}"
    printf 'verdict=%s\n' "$ROUTE_VERDICT"
    STATIC_HINTS=static-signal
    print_role_task code "$CONTEXT_BASENAME" "" >"$SCRATCH/finder-prompt"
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
            json.dumps(
                {
                    "title": "private-pr-title",
                    "body": body,
                    "closingIssuesReferences": [{"body": "private-issue"}] * issue_count,
                    "commits": [{"messageHeadline": "private-commit-message"}],
                }
            ),
            str(LIB),
            risk_response,
            risk_model,
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return result.stdout.splitlines()


@pytest.mark.parametrize("key", ["CODE_FINDER_COUNCIL_MODELS", "INTENT_FINDER_MODEL"])
def test_blocked_mandatory_finder_stops_before_risk_check(tmp_path, monkeypatch, key):
    monkeypatch.setenv(key, "codex:unavailable")
    with pytest.raises(subprocess.CalledProcessError):
        _run_routing(tmp_path, "a claim", 0)
    assert (tmp_path / "code-output/cli-checked").exists()
    assert not (tmp_path / "code-output/risk-check-called").exists()


def test_conditional_finder_does_not_block_a_standard_review(tmp_path, monkeypatch):
    monkeypatch.setenv("CODE_FINDER_COUNCIL_MODELS", "first,codex:unavailable")
    _run_routing(tmp_path, "", 0)
    assert (tmp_path / "code-output/risk-check-called").exists()
    assert not (tmp_path / "code-output/cli-checked").exists()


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
        ("main.py", None, "behavior_change", False, 1),
        ("src/auth.py", None, "behavior_change", True, 2),
        ("main.py", "README.md", "mixed", False, 1),
    ],
)
def test_routing_selects_council_size_by_risk(tmp_path, path, extra_path, kind, risky, count):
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
    assert "code_models=2" in risky[0] and "code_models=1" in ordinary[0]


def test_only_risk_check_receives_the_full_diff_up_to_the_byte_limit(tmp_path):
    baseline = tmp_path / "baseline"
    _run_routing(baseline, "", 0, added="")
    overhead = (baseline / "numbered").stat().st_size
    last_line = "x" * (64 * 1024 - overhead - 3) + "끝"
    exact = tmp_path / "exact"
    output = _run_routing(exact, "", 0, added=last_line)
    numbered = (exact / "numbered").read_bytes()
    assert len(numbered) == 64 * 1024
    assert "model_risky=false" in output[0]
    prompt = (exact / "finder-prompt").read_text()
    assert "static-signal" in prompt and "2 a/main.py b/main.py" in prompt
    assert last_line not in prompt

    large = tmp_path / "large"
    output = _run_routing(large, "", 0, added=last_line + "!", risk_model="codex:unavailable")
    assert not (large / "code-output" / "cli-checked").exists()
    assert not (large / "code-output" / "risk-check-called").exists()
    assert "model_risky=oversized" in output[0]
    assert "code_models=1" in output[0]
    assert output[-3] == "roles=code security"
    assert (large / "finder-prompt").read_text() == prompt
    assert (large / "numbered").read_text().endswith("끝!\n")


def test_finder_index_uses_diff_rows_and_omits_over_budget_lists_entirely(tmp_path):
    _run_routing(tmp_path, "", 0, extra_path="src/새 파일.py", added="diff --git fake header")
    prompt = (tmp_path / "finder-prompt").read_text()
    assert "2 a/main.py b/main.py\n8 a/src/새 파일.py b/src/새 파일.py" in prompt
    assert "fake header" not in prompt

    large = tmp_path / "large"
    _run_routing(large, "", 0, extra_path="가" * 180 + ".py")
    prompt = (large / "finder-prompt").read_text()
    assert ".pr-review-context.txt" in prompt and "searching for the diff --git headers" in prompt
    assert "main.py" not in prompt


def test_diff_only_model_dispatches_security_finder_independently_of_pr_claims(tmp_path):
    output = _run_routing(
        tmp_path,
        "private-pr-description",
        1,
        risk_response='{"risky":true,"reason":"trust boundary"}',
    )
    assert (tmp_path / "code-output" / "risk-check-called").exists()
    assert "risky_paths=0 semgrep_rules=0 model_risky=true" in output[0]
    assert "code_models=2" in output[0]
    assert output[-3] == "roles=code intent security"
    events = [json.loads(line) for line in (tmp_path / "events").read_text().splitlines()]
    route = next(event["route"] for event in events if event["event"] == "route")
    assert route["risky"] and route["run_security_finder"]
    assert route["code_finder_models"] == 2


@pytest.mark.parametrize("response", ["", '{"risky":"true"}', "invalid JSON", "exit-error"])
def test_invalid_or_failed_risk_check_does_not_abort_review(tmp_path, response):
    output = _run_routing(tmp_path, "", 0, risk_response=response)
    assert (tmp_path / "code-output" / "risk-check-called").exists()
    assert "warning: diff-only risk check failed" in output[0]
    assert "model_risky=unavailable" in output[1]
    assert output[-3] == "roles=code"


@pytest.mark.parametrize("path", ["", "README.md", "src/auth.py"])
def test_risk_check_skips_empty_prose_and_already_risky_diffs(tmp_path, path):
    output = _run_routing(tmp_path, "", 0, path=path, risk_response='{"risky":true}')
    assert not (tmp_path / "code-output" / "risk-check-called").exists()
    assert "model_risky=skipped" in output[0]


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


def test_editor_verifies_source_evidence_without_access_to_intent_file():
    editor = (AGENTS / "review-agent-editor.md").read_text()
    assert "validated HEAD locations" in editor
    assert "cannot check whether a hidden requirement was omitted" in editor
    assert "WHAT THE CHANGE SAYS IT DOES" not in editor


def test_bounded_editor_uses_the_original_intent_instructions():
    editor = subprocess.check_output(
        [
            "bash",
            "-euc",
            'source "$1"; BOUNDED_STATE=state agent_definition "$2" | jq -r ".[].prompt"',
            "_",
            LIB,
            AGENTS / "review-agent-editor.md",
        ],
        text=True,
    )
    assert "WHAT THE CHANGE SAYS IT DOES" in editor
    assert "missing_requirement" in editor


@pytest.mark.parametrize("role", ["code", "intent", "security"])
def test_bounded_code_finder_gets_selected_callers_once(tmp_path, role):
    result = subprocess.run(
        [
            "bash",
            "-euc",
            """
            source "$1"
            SCRATCH="$2" BOUNDED_STATE="$2/state.sqlite" NUMBERED_FILE=/dev/null
            SELECTED_CALLERS=caller-location
            print_role_task "$3" numbered /dev/null
            """,
            "_",
            LIB,
            tmp_path,
            role,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.count("caller-location") == int(role == "code")


@pytest.mark.parametrize("role", ["code", "code-2", "verifier-code"])
def test_bounded_code_roles_distinguish_local_defects_from_product_impact(role):
    instruction = subprocess.check_output(
        [
            "bash",
            "-euc",
            """
            source "$1"
            BOUNDED_STATE=state
            if [[ "$2" == code* ]]; then
                agent_definition "$3/review-agent-code.md" | jq -r ".[].prompt"
            fi
            bounded_instructions "$2" inline
            """,
            "_",
            LIB,
            role,
            AGENTS,
        ],
        text=True,
    )
    assert "local behavior" in instruction
    assert "contract" in instruction
    assert "caller" in instruction and "product impact" in instruction


@pytest.mark.parametrize("role", ["code", "intent"])
def test_bounded_finders_use_one_source_policy_and_the_shared_contract(role):
    def definition(state):
        return subprocess.check_output(
            [
                "bash",
                "-euc",
                'source "$1"; BOUNDED_STATE="$2"; agent_definition "$3" | jq -r ".[].prompt"',
                "_",
                LIB,
                state,
                AGENTS / f"review-agent-{role}.md",
            ],
            text=True,
        )

    bounded = definition("state")
    normal = definition("")
    assert "shared review context pack" in normal
    assert "shallow clone" not in bounded
    assert "shared review context pack" not in bounded
    assert "without tools" in bounded
    assert "## Finder output contract" in bounded
    assert f"## {role.title()}\n" in bounded
    if role == "code":
        assert "verification_gap" in bounded
        assert "Never request the PR description" in bounded
        assert "read every" not in bounded
    else:
        assert "exact statement" in bounded
        assert "The diff view alone is not enough" not in bounded


@pytest.mark.parametrize("has_guide", [False, True])
def test_bounded_security_finder_knows_whether_guidance_exists(tmp_path, has_guide):
    guide = tmp_path / "guide.json"
    guide.write_text('{"REVIEW.md":"scoped security guidance"}')
    task = subprocess.check_output(
        [
            "bash",
            "-euc",
            """
            source "$1"
            SCRATCH="$2" BOUNDED_STATE="$2/state.sqlite" NUMBERED_FILE=/dev/null
            bounded_instructions security per-file
            print_role_task security numbered /dev/null "$3"
            """,
            "_",
            LIB,
            tmp_path,
            guide.name if has_guide else "",
        ],
        text=True,
    )
    assert "Never use tools to look up repository instructions" in task
    assert ("no applicable base REVIEW.md" in task) == (not has_guide)
    assert ("scoped security guidance" in task) == has_guide
