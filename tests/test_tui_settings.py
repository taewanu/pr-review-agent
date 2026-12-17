"""Setup edits stored values, not temporary shell overrides."""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_read_saved_settings_ignores_shell_overrides_without_evaluating_dotenv(tmp_path):
    marker = tmp_path / "not-created"
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "REVIEW_HARNESS=claude\nREVIEW_MODEL=saved-model\nREVIEW_EFFORT=medium\n"
        f"CODE_FINDER_COUNCIL_MODELS='$(touch {marker})'\nPRIVATE_TOKEN=not-returned\n"
    )
    result = subprocess.run(
        ["bash", str(ROOT / "bin/tui-settings.sh"), str(dotenv)],
        env={
            **os.environ,
            "REVIEW_HARNESS": "codex",
            "REVIEW_MODEL": "temporary-model",
            "REVIEW_EFFORT": "high",
            "CODE_FINDER_COUNCIL_MODELS": "temporary-council",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    settings = json.loads(result.stdout)["settings"]
    assert settings == {
        "harness": "claude",
        "model": "saved-model",
        "effort": "medium",
        "council": f"$(touch {marker})",
        "steps": dict.fromkeys(
            [
                "risk-check",
                "intent",
                "security",
                "verifier-code",
                "verifier-intent",
                "verifier-security",
            ],
            "",
        ),
    }
    assert not marker.exists()
    assert "not-returned" not in result.stdout


def test_step_settings_read_saved_or_effective_values(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("RISK_CHECK_MODEL=haiku\nINTENT_VERIFIER_MODEL=codex:saved\n")
    env = {**os.environ, "INTENT_VERIFIER_MODEL": "claude:exported"}
    for effective, expected in [("0", "codex:saved"), ("1", "claude:exported")]:
        result = subprocess.run(
            ["bash", str(ROOT / "bin/tui-settings.sh"), str(dotenv)],
            env={**env, "PRA_TUI_EFFECTIVE": effective},
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(result.stdout)["settings"]["steps"]["verifier-intent"] == expected
