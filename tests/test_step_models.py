"""Workflow choices reach the actual agent boundary without relaxing isolation."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "step,key,agent",
    [
        ("intent", "INTENT_FINDER_MODEL", "review-agent-intent"),
        ("security", "SECURITY_FINDER_MODEL", "review-agent-security"),
        ("verifier-code", "CODE_VERIFIER_MODEL", "review-agent-editor"),
        ("verifier-intent", "INTENT_VERIFIER_MODEL", "review-agent-editor"),
        ("verifier-security", "SECURITY_VERIFIER_MODEL", "review-agent-editor"),
    ],
)
def test_step_target_reaches_agent_and_event_without_leaking_token(tmp_path, step, key, agent):
    result = subprocess.run(
        [
            "bash",
            "-c",
            """
source "$1/daemon/lib.sh"
require_review_harness() { :; }
ui_event() { printf 'event:%s\\n' "$*"; }
run_agent_codex() {
  printf 'call:%s:%s:' "$REVIEW_HARNESS" "$REVIEW_MODEL"
  printf '%s:%s\\n' "$REVIEW_EFFORT" "${GH_TOKEN:-absent}"
}
PRA_UI_AGENT_NAME="$2"
run_agent read-only 10 prompt "$4/raw" "$2" "$3"
printf 'parent:%s:%s:%s\\n' "$REVIEW_HARNESS" "$REVIEW_MODEL" "$GH_TOKEN"
""",
            "test",
            str(ROOT),
            step,
            agent,
            str(tmp_path),
        ],
        env={
            **os.environ,
            key: "codex:selected",
            "REVIEW_HARNESS": "claude",
            "REVIEW_MODEL": "original",
            "REVIEW_EFFORT": "high",
            "GH_TOKEN": "test-only",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    token = "test-only" if step == "intent" else "absent"
    assert f"call:codex:selected:high:{token}" in result.stdout
    assert "--model selected --harness codex" in result.stdout
    assert "parent:claude:original:test-only" in result.stdout


def test_risk_target_resolves_from_saved_data_but_environment_wins(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("RISK_CHECK_MODEL=codex:saved\n")
    for override, expected in [("", "codex:saved"), ("claude:exported", "claude:exported")]:
        result = subprocess.run(
            [
                "bash",
                "-c",
                'source "$1/daemon/lib.sh"; resolve_step_target risk-check "$2" claude haiku',
                "test",
                str(ROOT),
                str(dotenv),
            ],
            env={**os.environ, "RISK_CHECK_MODEL": override},
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected
