import json
import subprocess
import sys
import tomllib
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


@pytest.mark.parametrize(
    ("role", "server", "tool", "status", "rc"),
    [
        ("code", "review", "code_search", "completed", 0),
        ("verifier-code", "review", "file_read", "completed", 1),
        ("risk-check", "review", "file_read", "completed", 1),
        ("code", "review", "file_read", "failed", 1),
        ("intent", "other", "file_read", "completed", 1),
        ("security", "review", "write_file", "completed", 1),
    ],
)
def test_bounded_events_require_successful_review_tools(tmp_path, role, server, tool, status, rc):
    item = {"type": "mcp_tool_call", "server": server, "tool": tool, "status": status}
    lines = [
        json.dumps({"type": "item.completed", "item": item}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100}}),
    ]
    assert codex_exec.format_stream(lines, "", tmp_path / "tokens", bounded_role=role) == rc
    assert (tmp_path / "tokens").read_text() == "100"


def test_bounded_risk_check_has_no_source_access():
    flags = codex_exec.bounded_options("state", "repo", "diff", "head", "risk-check")
    assert "shell_tool" in flags and "shell_snapshot" in flags
    assert "mcp_servers" not in str(flags)


def test_caller_locations_requires_sidecar_role_and_explicit_audit_flag(tmp_path):
    state = tmp_path / "budget.sqlite"
    state.with_suffix(".callers").write_text("[]\n")
    code = codex_exec.bounded_options(str(state), "repo", "diff", "head", "code")
    intent = codex_exec.bounded_options(str(state), "repo", "diff", "head", "intent")

    def enabled(flags):
        return tomllib.loads(flags[-1])["mcp_servers"]["review"]["enabled_tools"]

    assert "caller_locations" in enabled(code)
    assert "caller_locations" not in enabled(intent)
    verifier = codex_exec.bounded_options(str(state), "repo", "diff", "head", "verifier-code")
    assert "mcp_servers" not in str(verifier)
    in_repo = tmp_path / "repo"
    in_repo.mkdir()
    in_repo_state = in_repo / "budget.sqlite"
    in_repo_state.with_suffix(".callers").write_text("[]\n")
    assert "caller_locations" not in enabled(
        codex_exec.bounded_options(str(in_repo_state), str(in_repo), "diff", "head", "code")
    )

    item = {
        "type": "mcp_tool_call",
        "server": "review",
        "tool": "caller_locations",
        "status": "completed",
    }
    assert not codex_exec.allowed_item(item, "code", True)
    assert codex_exec.allowed_item(item, "code", True, caller_locations=True)
    assert codex_exec.allowed_item(item, "code-2", True, caller_locations=True)
    assert not codex_exec.allowed_item(item, "verifier-code", True, caller_locations=True)
    assert not codex_exec.allowed_item(item, "intent", True, caller_locations=True)


def test_only_bare_exec_events_can_wrap_bounded_mcp_calls(tmp_path):
    wrapper = {"type": "tool_call", "id": "group", "tool": "exec"}
    call = {"type": "mcp_tool_call", "id": "read", "server": "review", "tool": "file_read"}
    events = [
        {"type": "item.started", "item": wrapper},
        {"type": "item.started", "item": call | {"status": "in_progress"}},
        {"type": "item.completed", "item": call | {"status": "completed"}},
        {"type": "item.completed", "item": wrapper},
        {"type": "turn.completed", "usage": {"input_tokens": 20}},
    ]
    assert (
        codex_exec.format_stream(
            map(json.dumps, events), "", tmp_path / "tokens", bounded_role="code"
        )
        == 0
    )
    assert not codex_exec.allowed_item(wrapper, "risk-check", True)
    for extra in (
        {"tool": "shell"},
        {"command": "test"},
        {"arguments": {}},
        {"type": "command_execution"},
        {"error": "failure"},
    ):
        assert not codex_exec.allowed_item(wrapper | extra, "code", True)


@pytest.mark.parametrize(
    ("mode", "tool", "status", "rc"),
    [
        ("lookup", "review_patch", "completed", 0),
        ("lookup", "review_patch", "failed", 1),
        ("lookup", "code_search", "completed", 1),
        ("inline", "file_read_diff", "completed", 1),
        ("inline", "review_patch", "completed", 1),
        ("inline", "file_read", "completed", 0),
    ],
)
def test_code_finder_must_receive_patch_by_selected_method(tmp_path, mode, tool, status, rc):
    item = {
        "type": "mcp_tool_call",
        "server": "review",
        "tool": tool,
        "status": status,
        "result": {"content": [{"type": "text", "text": "1│+change"}]},
    }
    events = [
        {"type": "item.completed", "item": item},
        {"type": "turn.completed", "usage": {"input_tokens": 5}},
    ]
    assert (
        codex_exec.format_stream(
            map(json.dumps, events), "", tmp_path / "tokens", bounded_role="code-2", patch_mode=mode
        )
        == rc
    )
    assert (tmp_path / "tokens").read_text() == "5"


@pytest.mark.parametrize(
    "result",
    [
        None,
        "error",
        {"content": []},
        {"content": [{"type": "text", "text": " "}]},
        {"isError": True, "content": [{"type": "text", "text": "error"}]},
    ],
)
def test_patch_lookup_requires_text(result):
    item = {
        "type": "mcp_tool_call",
        "server": "review",
        "tool": "review_patch",
        "status": "completed",
        "result": result,
    }
    assert not codex_exec.allowed_item(item, "code", True, "lookup")
