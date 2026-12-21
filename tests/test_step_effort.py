import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "daemon" / "lib.sh"


def bash(script, tmp_path, env=None):
    return subprocess.run(
        ["bash", "-euc", script, "bash", str(LIB), str(tmp_path)],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    )


@pytest.mark.parametrize(
    ("step", "key"),
    [
        ("risk-check", "RISK_CHECK_EFFORT"),
        ("code", "CODE_FINDER_EFFORT"),
        ("code-1", "CODE_FINDER_EFFORT"),
        ("code-2", "CODE_FINDER_2_EFFORT"),
        ("intent", "INTENT_FINDER_EFFORT"),
        ("security", "SECURITY_FINDER_EFFORT"),
        ("verifier-code", "CODE_VERIFIER_EFFORT"),
        ("verifier-intent", "INTENT_VERIFIER_EFFORT"),
        ("verifier-security", "SECURITY_VERIFIER_EFFORT"),
    ],
)
def test_step_effort_keys(step, key, tmp_path):
    result = bash('source "$1"; step_effort_key "$STEP"', tmp_path, {"STEP": step})
    assert result.returncode == 0, result.stderr
    assert result.stdout == key


def test_empty_override_preserves_implicit_effort_and_environment_wins(tmp_path):
    script = r"""
source "$1"
printf '%s\n' \
  "$(resolve_step_effort risk-check /dev/null '' claude:haiku strong high)" \
  "$(resolve_step_effort code /dev/null '' codex:strong strong high)" \
  "$(resolve_step_effort verifier-code /dev/null '' codex:small strong high)"
RISK_CHECK_EFFORT=max
printf '%s\n' "$(resolve_step_effort risk-check /dev/null '' claude:haiku strong high)"
RISK_CHECK_EFFORT="low medium"
! resolve_step_effort risk-check /dev/null '' claude:haiku strong high
"""
    result = bash(script, tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["low", "high", "low", "max"]
    assert "RISK_CHECK_EFFORT must be one of" in result.stderr


def test_risk_check_settings_include_its_explicit_effort(tmp_path):
    result = bash(
        'source "$1"; resolve_step_settings risk-check /dev/null claude strong high',
        tmp_path,
        {"RISK_CHECK_MODEL": "claude:small", "RISK_CHECK_EFFORT": "xhigh"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "claude:xhigh:small\n"


@pytest.mark.parametrize(
    ("step", "key"),
    [
        ("code", "CODE_FINDER_EFFORT"),
        ("code-1", "CODE_FINDER_EFFORT"),
        ("code-2", "CODE_FINDER_2_EFFORT"),
        ("intent", "INTENT_FINDER_EFFORT"),
        ("security", "SECURITY_FINDER_EFFORT"),
        ("verifier-code", "CODE_VERIFIER_EFFORT"),
        ("verifier-intent", "INTENT_VERIFIER_EFFORT"),
        ("verifier-security", "SECURITY_VERIFIER_EFFORT"),
    ],
)
def test_run_agent_dispatches_each_step_effort_without_leaking_review_effort(step, key, tmp_path):
    script = r"""
source "$1"
ui_event() { :; }
record_usage_observation() { :; }
run_agent_codex() {
  printf '%s|%s|%s|%s\n' "$PRA_UI_AGENT_NAME" "$REVIEW_EFFORT" "$REVIEW_HARNESS" "$REVIEW_MODEL"
  : >"$3"
}
export REVIEW_HARNESS=codex REVIEW_MODEL=strong REVIEW_EFFORT=high
export PRA_UI_AGENT_NAME="$STEP"
export "$KEY=medium"
export INTENT_FINDER_MODEL=codex:strong SECURITY_FINDER_MODEL=codex:strong
export CODE_VERIFIER_MODEL=codex:strong INTENT_VERIFIER_MODEL=codex:strong
export SECURITY_VERIFIER_MODEL=codex:strong
run_agent read-only 1 prompt "$2/raw" "$STEP"
printf 'parent|%s\n' "$REVIEW_EFFORT"
"""
    result = bash(script, tmp_path, {"STEP": step, "KEY": key})
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"{step}|medium|codex|strong", "parent|high"]


def test_retry_resolves_the_same_council_slot_effort(tmp_path):
    script = r"""
source "$1"
ui_event() { :; }
record_usage_observation() { :; }
run_agent_codex() { printf '%s\n' "$REVIEW_EFFORT"; : >"$3"; }
export REVIEW_HARNESS=codex REVIEW_MODEL=strong REVIEW_EFFORT=high
export CODE_FINDER_2_EFFORT=xhigh PRA_UI_AGENT_NAME=code-2
run_agent read-only 1 prompt "$2/first" code-2
retry_council=1 run_agent read-only 1 prompt "$2/retry" code-2
"""
    result = bash(script, tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["xhigh", "xhigh"]
