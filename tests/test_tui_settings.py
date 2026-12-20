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
        "maxParallel": "1",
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
        "stepEfforts": dict.fromkeys(
            [
                "risk-check",
                "code",
                "code-2",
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


def test_max_parallel_reads_dotenv_only(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("MAX_PARALLEL=4\n")
    for effective in ("0", "1"):
        result = subprocess.run(
            ["bash", str(ROOT / "bin/tui-settings.sh"), str(dotenv)],
            env={**os.environ, "MAX_PARALLEL": "9", "PRA_TUI_EFFECTIVE": effective},
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(result.stdout)["settings"]["maxParallel"] == "4"


def test_setup_model_rejects_out_of_range_max_parallel(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("REVIEW_HARNESS=claude\nREVIEW_MODEL=sonnet\nMAX_PARALLEL=2\n")
    for bad in ("0", "17", "abc"):
        result = subprocess.run(
            [
                "bash",
                str(ROOT / "bin/setup-model.sh"),
                "--max-parallel",
                bad,
                "--no-test-call",
                str(dotenv),
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1
        assert "1 to 16" in result.stderr
        assert "MAX_PARALLEL=2" in dotenv.read_text()


def test_max_parallel_matches_load_config_parsing_and_deduplicates_writes(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_bytes(
        b"REPOS=owner/repo\nGITHUB_APP_ID=12345\n"
        b"REVIEW_HARNESS = codex\r\nREVIEW_HARNESS=claude\nREVIEW_MODEL=sonnet\n"
        b"MAX_PARALLEL=2\r\nMAX_PARALLEL = 04\n"
    )
    tui = subprocess.run(
        ["bash", str(ROOT / "bin/tui-settings.sh"), str(dotenv)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(tui.stdout)["settings"]["maxParallel"] == "4"

    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    claude = stub_bin / "claude"
    claude.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == auth ]]; then\n'
        "  echo '{\"loggedIn\": true}'\n"
        "else\n"
        '  echo "2.1.281 (Claude Code)"\n'
        "fi\n"
    )
    claude.chmod(0o755)
    subprocess.run(
        [
            "bash",
            str(ROOT / "bin/setup-model.sh"),
            "--max-parallel",
            "6",
            "--no-test-call",
            str(dotenv),
        ],
        env={**os.environ, "PATH": f"{stub_bin}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=True,
    )
    cfg = subprocess.run(
        ["python3", str(ROOT / "daemon/load_config.py"), str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(cfg.stdout)["max_parallel"] == 6
    tui_after = subprocess.run(
        ["bash", str(ROOT / "bin/tui-settings.sh"), str(dotenv)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(tui_after.stdout)["settings"]["maxParallel"] == "6"


def test_max_parallel_reads_template_default_when_dotenv_missing(tmp_path):
    missing = tmp_path / ".env"
    result = subprocess.run(
        ["bash", str(ROOT / "bin/tui-settings.sh"), str(missing)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["settings"]["maxParallel"] == "3"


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


def test_step_efforts_read_saved_or_effective_values(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("CODE_FINDER_EFFORT=medium\nCODE_FINDER_2_EFFORT=xhigh\n")
    env = {**os.environ, "CODE_FINDER_2_EFFORT": "low"}
    for effective, expected in [("0", "xhigh"), ("1", "low")]:
        result = subprocess.run(
            ["bash", str(ROOT / "bin/tui-settings.sh"), str(dotenv)],
            env={**env, "PRA_TUI_EFFECTIVE": effective},
            capture_output=True,
            text=True,
            check=True,
        )
        efforts = json.loads(result.stdout)["settings"]["stepEfforts"]
        assert efforts["code"] == "medium"
        assert efforts["code-2"] == expected
