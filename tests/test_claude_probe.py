"""Exercise the local sandbox check without a CLI installation or an account."""

import os
import subprocess
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parents[1] / "daemon"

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
