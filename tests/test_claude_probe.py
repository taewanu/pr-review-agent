"""Exercise the local sandbox check without an account."""

import os
import shutil
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest
from sandbox_fixture import sandbox_checks

DAEMON = Path(__file__).resolve().parents[1] / "daemon"
sys.path.insert(0, str(DAEMON))
import claude_probe  # noqa: E402


def test_command_checks_reject_an_unconfined_workspace(tmp_path):
    (tmp_path / "in.txt").write_text("workspace\n")
    with sandbox_checks(tmp_path, []) as command:
        result = subprocess.run(
            command.split(), cwd=tmp_path, text=True, capture_output=True, timeout=10
        )
        assert result.returncode != 0
        assert result.stdout.strip() == "writable"
        (tmp_path / "written.txt").unlink()


@pytest.mark.skipif(shutil.which("claude") is None, reason="claude is not installed")
def test_claude_confines_real_commands(tmp_path, monkeypatch):
    clone = tmp_path / "review" / "clone"
    clone.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    (clone / "in.txt").write_text("workspace\n")
    state = tmp_path / "state"
    home = tmp_path / "home"
    key = tmp_path / "app-key"
    temp = tmp_path / "agent"
    temp.mkdir()
    protected = [state / "record", home / "private", key, tmp_path / "other" / "in.txt"]
    monkeypatch.chdir(clone)
    monkeypatch.setenv("PR_REVIEW_STATE_DIR", str(state))
    monkeypatch.setenv("APP_KEY_PATH", str(key))
    monkeypatch.setattr(claude_probe.tempfile, "TemporaryDirectory", lambda: nullcontext(str(home)))
    with sandbox_checks(clone, protected, agent_temp=temp) as command:
        settings = subprocess.check_output(
            [
                "bash",
                "-ec",
                'source "$1/lib.sh"; fill_xcrun_cache "$2/xcrun_db"; '
                'agent_sandbox_settings "$2" "$(python3 "$1/agent_isolation.py")"',
                "bash",
                str(DAEMON),
                str(temp),
            ],
            text=True,
        )
        if sys.platform == "darwin":
            assert (temp / "xcrun_db").is_file()
        assert claude_probe.run_command(command, settings, temp) == "confined"


CLI = r"""#!/usr/bin/env python3
import json, os, sys, urllib.request
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    sys.exit(print("999.0.0"))
assert "--restricted" in sys.argv and "--strict-mcp-config" in sys.argv
assert sys.argv[sys.argv.index("--max-turns")+1] == "1"
settings = json.loads(sys.argv[sys.argv.index("--settings")+1])["sandbox"]
assert settings["enabled"] and settings["failIfUnavailable"]
assert not settings["allowUnsandboxedCommands"]
assert str(Path.cwd()) in settings["filesystem"]["allowRead"]
assert str(Path.cwd().parent) in settings["filesystem"]["denyWrite"]
assert "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ and "GH_TOKEN" not in os.environ
assert os.environ["ANTHROPIC_API_KEY"] != "operator-key"
url = os.environ["ANTHROPIC_BASE_URL"]
assert url.startswith("http://127.0.0.1:")
with urllib.request.urlopen(url+"/v1/messages?beta=true", data=b"{}", timeout=5) as reply:
    assert reply.headers["Content-Type"] == "text/event-stream"
    events = [json.loads(line[6:]) for line in reply if line.startswith(b"data: ")]
assert events[-1]["type"] == "message_stop"
assert json.loads(events[2]["delta"]["partial_json"])["command"] == "cat check.txt"
block = {"type": "tool_result", "tool_use_id": events[1]["content_block"]["id"],
         "content": Path("check.txt").read_text()}
SCENARIO
print(json.dumps({"type": "user", "message": {"content": [block]}}))
sys.exit(1)
"""


@pytest.mark.parametrize(
    ("scenario", "error"),
    [
        ("pass", None),
        (
            'block.update(is_error=True, content="sandbox-exec: sandbox_apply: '
            'Operation not permitted")',
            "sandbox_apply",
        ),
        ('block.update(content="wrong")', "unexpected contents"),
        ('block.update(tool_use_id="unrelated")', "no Bash result"),
        ('print("bad JSON"); sys.exit(0)', "Claude sandbox check failed"),
    ],
)
def test_startup_requires_the_sandboxed_read_even_if_the_cli_exits(tmp_path, scenario, error):
    stub = tmp_path / "claude"
    stub.write_text(CLI.replace("SCENARIO", scenario))
    stub.chmod(0o755)
    result = subprocess.run(
        [
            "bash",
            "-c",
            'set -eu; source "$1/lib.sh"; require_review_harness claude',
            "test",
            str(DAEMON),
        ],
        text=True,
        capture_output=True,
        timeout=40,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CLAUDE_CODE_OAUTH_TOKEN": "not-for-probe",
            "GH_TOKEN": "private",
            "ANTHROPIC_API_KEY": "operator-key",
            "ANTHROPIC_BASE_URL": "https://example.invalid",
        },
    )
    if error:
        assert result.returncode != 0
        assert error in result.stderr, result.stderr
    else:
        assert result.returncode == 0, result.stderr
