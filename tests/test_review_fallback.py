"""Exercise real dispatch and cooldowns with local stand-ins for both CLIs."""

import os
import subprocess
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[1] / "daemon" / "lib.sh"
SHELL = r"""
set -euo pipefail
source "$1"
PR_REVIEW_STATE_DIR="$PWD"
REVIEW_HARNESS=agy REVIEW_MODEL=claude-test REVIEW_EFFORT=low
REVIEW_FALLBACK_MODELS=codex:backup,agy:gemini-test
REVIEW_FALLBACK_TARGETS="$(resolve_review_fallbacks /dev/null)"
require_real_codex() { :; }
codex() { exit 99; }
agy() { exit 99; }
fake() {
  echo "$REVIEW_HARNESS:$REVIEW_MODEL $4" >>calls
  echo "$REVIEW_EFFORT" >>efforts
  echo 5 >"$3.tokens"
  if [[ "$REVIEW_MODEL" == bad ]]; then echo broken >"$3"; return 0; fi
  if [[ "$REVIEW_MODEL" == ordinary ]]; then return 3; fi
  if [[ "$REVIEW_MODEL" == claude-* || "$REVIEW_MODEL" == gemini-blocked ]]; then
    echo 'AGY_ERROR: {"error_code":429,"short_error":"Resets in 4h."}' >"$3.stderr"
    return 9
  fi
  if [[ "$REVIEW_MODEL" == blocked ]]; then echo 0 >"$3.codex-quota"; return 1; fi
  printf '%s\n' '```json' '{"summary":"OK","comments":[]}' '```' >"$3"
}
run_agent_agy() { fake "$@"; }
run_agent_codex() { fake "$@"; }
"""


def dispatch(tmp_path, body, rc=0):
    result = subprocess.run(
        ["bash", "-c", SHELL + body, "_", str(LIB)],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == rc, result.stderr
    return (tmp_path / "calls").read_text().splitlines()


@pytest.mark.parametrize("step", ["intent", "security"])
def test_inherited_model_keeps_colons_without_changing_effort(tmp_path, step):
    calls = dispatch(
        tmp_path,
        "REVIEW_HARNESS=codex REVIEW_MODEL=family:variant REVIEW_EFFORT=high "
        f"run_agent read-only 1 prompt out {step}\n",
    )
    assert calls == [f"codex:family:variant {step}"]
    assert (tmp_path / "efforts").read_text().strip() == "high"


@pytest.mark.parametrize(
    "step",
    [
        "risk-check",
        "intent",
        "security",
        "verifier-code",
        "verifier-intent",
        "verifier-security",
        "code",
    ],
)
def test_only_the_blocked_pool_is_skipped_on_the_next_call(tmp_path, step):
    calls = dispatch(
        tmp_path,
        f"""
if [[ {step} == verifier-* ]]; then
  key="$(step_model_key "{step}")"
  printf -v "$key" '%s' agy:claude-test
fi
run_agent read-only 1 prompt first {step}
run_agent read-only 1 prompt next {step}
if [[ {step} == verifier-* ]]; then printf -v "$key" '%s' agy:gemini-test; fi
REVIEW_MODEL=gemini-test run_agent read-only 1 prompt unrelated {step}
""",
    )
    assert calls == [
        f"{target} {step}"
        for target in ("agy:claude-test", "codex:backup", "codex:backup", "agy:gemini-test")
    ]
    assert (tmp_path / "first.tokens").read_text().strip() == "10"
    assert (tmp_path / "next.tokens").read_text().strip() == "5"
    assert (tmp_path / "efforts").read_text().splitlines() == ["low", "", "", "low"]
    assert not (tmp_path / "session-pause.epoch").exists()
    assert not (tmp_path / "first.quota").exists()


@pytest.mark.parametrize("harness,model", [("codex", "gpt-5.6-luna"), ("agy", "gemini-4-neon")])
def test_default_verifier_uses_low_even_when_review_model_matches(tmp_path, harness, model):
    calls = dispatch(
        tmp_path,
        f"""
REVIEW_HARNESS={harness} REVIEW_MODEL={model} REVIEW_EFFORT=high
run_agent read-only 1 prompt first verifier-code
CODE_VERIFIER_MODEL={harness}:{model} run_agent read-only 1 prompt custom verifier-code
""",
    )
    assert calls == [f"{harness}:{model} verifier-code"] * 2
    assert (tmp_path / "efforts").read_text().splitlines() == ["low", "high"]


@pytest.mark.parametrize("target", ["implicit", "claude:other", "agy:other", "codex:"])
def test_fallback_requires_an_explicit_supported_target(tmp_path, target):
    calls = dispatch(
        tmp_path,
        f"""
touch calls
REVIEW_FALLBACK_MODELS={target} resolve_review_fallbacks /dev/null
""",
        rc=1,
    )
    assert not calls


def test_codex_quota_can_use_gemini_without_retrying_codex(tmp_path):
    assert dispatch(
        tmp_path,
        """
REVIEW_HARNESS=codex REVIEW_MODEL=blocked run_agent read-only 1 prompt out code
""",
    ) == ["codex:blocked code", "agy:gemini-test code"]


def test_non_quota_error_never_changes_provider(tmp_path):
    assert dispatch(
        tmp_path,
        """
REVIEW_MODEL=ordinary run_agent read-only 1 prompt out code
""",
        rc=3,
    ) == ["agy:ordinary code"]


@pytest.mark.parametrize("peer", ["gemini-test", "bad", "gemini-blocked"])
def test_only_an_unusable_council_needs_one_fallback(tmp_path, peer):
    calls = dispatch(
        tmp_path,
        f"""
code_member_count=2
run_role_agents 1 code prompt .pr-review-raw.txt review-agent-code agy claude-test \\
  code-2 prompt .pr-review-raw-code-2.txt review-agent-code agy {peer} || :
stop_on_review_quota_failure .pr-review-raw.txt .pr-review-raw-code-2.txt
""",
    )
    expected = ["agy:claude-test code", f"agy:{peer} code-2"]
    if peer != "gemini-test":
        expected.append("codex:backup code")
        assert (tmp_path / ".pr-review-raw.txt.tokens").read_text().strip() == "10"
    assert sorted(calls) == sorted(expected)


def test_paused_council_member_can_be_merged_without_a_new_call(tmp_path):
    calls = dispatch(
        tmp_path,
        """
REVIEW_FALLBACK_TARGETS=""
run_agent read-only 1 prompt first code || :
code_member_count=2
run_role_agents 1 code prompt .pr-review-raw.txt review-agent-code agy claude-test \\
  code-2 prompt .pr-review-raw-code-2.txt review-agent-code agy gemini-test || :
stop_on_review_quota_failure .pr-review-raw.txt .pr-review-raw-code-2.txt
python3 "$(dirname "$1")/merge_findings.py" --no-style --require-each-lens \\
  .pr-review-raw.txt .pr-review-raw-code-2.txt --failed-lens .pr-review-raw.txt
""",
    )
    assert calls == ["agy:claude-test code", "agy:gemini-test code-2"]


def test_previously_tried_model_does_not_consume_a_fallback_attempt(tmp_path):
    calls = dispatch(
        tmp_path,
        """
code_member_count=2
REVIEW_FALLBACK_TARGETS=$'codex:bad\ncodex:backup'
run_role_agents 1 code prompt .pr-review-raw.txt review-agent-code agy claude-test \\
  code-2 prompt .pr-review-raw-code-2.txt review-agent-code codex bad
""",
    )
    assert sorted(calls) == sorted(
        ["agy:claude-test code", "codex:bad code-2", "codex:backup code"]
    )


@pytest.mark.parametrize("other,expected", [(0, 4102444800), (4102444900, 4102444900)])
def test_retry_waits_for_one_code_finder_and_all_other_required_roles(tmp_path, other, expected):
    dispatch(
        tmp_path,
        f"""
touch calls
PR_REVIEW_FROM_POLL=1 DRY_RUN=0 BASE_OWNER=Org BASE_REPO=Repo PR_NUMBER=1 HEAD_OID=abc PR_URL=test
echo 4102445000 >.pr-review-raw.txt.quota
echo 4102444800 >.pr-review-raw-code-2.txt.quota
if (({other})); then echo {other} >.pr-review-raw-security.txt.quota; fi
stop_on_review_quota_failure .pr-review-raw.txt .pr-review-raw-security.txt \\
  .pr-review-raw-code-2.txt
""",
        rc=1,
    )
    assert [p.name for p in tmp_path.glob("*.epoch")] == [
        "session-pause-review-0-org+repo-1-abc.epoch"
    ]
    assert int((tmp_path / "session-pause-review-0-org+repo-1-abc.epoch").read_text()) == expected


def test_exhausted_targets_only_defer_the_current_poll_head(tmp_path):
    calls = dispatch(
        tmp_path,
        """
PR_REVIEW_FROM_POLL=1 DRY_RUN=1 BASE_OWNER=org BASE_REPO=repo PR_NUMBER=1 HEAD_OID=abc PR_URL=test
REVIEW_FALLBACK_TARGETS=$'codex:blocked\nagy:gemini-blocked'
run_agent read-only 1 prompt out code || stop_on_review_quota_failure out
""",
        rc=1,
    )
    assert len(calls) == 3
    assert (tmp_path / "session-pause-review-1-org+repo-1-abc.epoch").is_file()
    assert not (tmp_path / "session-pause.epoch").exists()


def test_bounded_review_never_retries_on_an_unrestricted_provider(tmp_path):
    assert dispatch(
        tmp_path,
        "BOUNDED_STATE=state REVIEW_HARNESS=codex REVIEW_MODEL=blocked "
        "run_agent read-only 1 prompt out code",
        rc=1,
    ) == ["codex:blocked code"]


def test_bounded_agy_review_can_retry_on_another_agy_model(tmp_path):
    assert dispatch(
        tmp_path,
        "BOUNDED_STATE=state REVIEW_FALLBACK_TARGETS=agy:gemini-test "
        "run_agent read-only 1 prompt out code",
    ) == ["agy:claude-test code", "agy:gemini-test code"]
