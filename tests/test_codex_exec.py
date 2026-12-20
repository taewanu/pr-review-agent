import json
import subprocess
import sys
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parents[1] / "daemon"
sys.path.insert(0, str(DAEMON))
import codex_exec  # noqa: E402


@pytest.mark.parametrize(
    "message",
    [
        "You've hit your usage limit.",
        "You’ve hit your usage limit for this model. Switch to another model now.",
    ],
)
def test_terminal_usage_limit_marks_the_attempt(tmp_path, message):
    quota = tmp_path / "quota"
    event = {"type": "turn.failed", "error": {"message": message}}
    assert (
        codex_exec.format_stream([json.dumps(event)], "", tmp_path / "tokens", quota_out=quota) == 1
    )
    assert quota.read_text() == "0"


@pytest.mark.parametrize(
    "event",
    [
        {"type": "turn.failed", "error": {"message": "HTTP 429"}},
        {"type": "error", "message": "You've hit your usage limit."},
        {"type": "turn.failed", "error": {"message": "tool said You've hit your usage limit."}},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "You've hit your usage limit."},
        },
    ],
)
def test_transient_errors_and_untrusted_content_do_not_pause_reviews(tmp_path, event):
    quota = tmp_path / "quota"
    quota.write_text("stale")
    codex_exec.format_stream([json.dumps(event)], "", tmp_path / "tokens", quota_out=quota)
    assert not quota.exists()


@pytest.mark.parametrize(
    "kind,code,output,expected",
    [
        ("command_execution", 71, codex_exec.SANDBOX_DENIED, 1),
        ("command_execution", 0, codex_exec.SANDBOX_DENIED, 0),
        ("command_execution", 1, "file not found", 0),
        ("agent_message", 71, codex_exec.SANDBOX_DENIED, 0),
    ],
)
def test_sandbox_launch_failure_survives_a_completed_turn(tmp_path, kind, code, output, expected):
    item = {"type": kind, "exit_code": code, "aggregated_output": output + "\n"}
    events = [
        {"type": "item.completed", "item": item},
        {"type": "turn.completed", "usage": {"input_tokens": 123}},
    ]
    tokens = tmp_path / "tokens"
    assert codex_exec.format_stream(map(json.dumps, events), "", tokens) == expected
    assert tokens.read_text() == "123"


def test_format_subcommand_accepts_quota_output(tmp_path):
    events = tmp_path / "events"
    events.write_text(
        json.dumps(
            {
                "type": "turn.failed",
                "error": {"message": "You've hit your usage limit."},
            }
        )
        + "\n"
    )
    quota = tmp_path / "quota"
    result = subprocess.run(
        [
            sys.executable,
            str(DAEMON / "codex_exec.py"),
            "format",
            "--events",
            str(events),
            "--while-pid",
            str(2**22 + 1),
            "--tokens-out",
            str(tmp_path / "tokens"),
            "--quota-out",
            str(quota),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert quota.read_text() == "0"
