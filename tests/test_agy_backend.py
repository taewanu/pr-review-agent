"""run_agent under REVIEW_HARNESS=agy, driven against a fake agy on PATH.

agy runs with an emptied environment, so the fake reads its behaviour from a
control file beside itself and logs each call there too.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DAEMON = REPO_ROOT / "daemon"
LIB = DAEMON / "lib.sh"
SETUP = REPO_ROOT / "bin" / "setup-model.sh"
AGENTS = REPO_ROOT / ".claude" / "agents"

sys.path.insert(0, str(DAEMON))
import agy_exec  # noqa: E402

MODEL = "example-model"
EFFORT = "high"
PROMPT = "the prompt body\nsecond line\n"
RESULT = "the agent's final text"
AGENT = "review-agent-editor"

_FAKE_AGY = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
here = os.path.dirname(os.path.abspath(__file__))
control = json.load(open(os.path.join(here, "control.json")))
argv = sys.argv[1:]
with open(os.path.join(here, "calls.jsonl"), "a") as f:
    link = os.path.join(os.environ.get("HOME", ""), "Library", "Keychains")
    config = Path(os.environ["HOME"], ".gemini", "config", "mcp_config.json")
    mcp = json.loads(config.read_text()) if config.exists() else None
    f.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "env": dict(os.environ),
                        "tree": sorted(os.listdir(".")),
                        "input": json.load(sys.stdin) if "--input-format" in argv else None,
                        "keychains": os.readlink(link) if os.path.islink(link) else None,
                        "mcp": mcp}) + "\\n")
if argv[:1] in (["models"], ["usage"]):
    sys.stdout.write(control.get(argv[0], ""))
    sys.exit(control.get(argv[0] + "_rc", 0))
def emit(event):
    print(json.dumps(event), flush=True)
emit({"event": "init", "init": {"permission_mode": "proceed-in-sandbox"}})
if not control.get("no_tool"):
    emit({"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE",
          "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": "cat in.txt"}}}})
for step in control.get("steps", []):
    emit({"event": "step_update", "step_update": step})
emit({"event": "result", "result": {"status": control.get("status", "SUCCESS"),
      "response": control.get("response", ""), "error": control.get("error", ""),
      "usage": {"input_tokens": 100, "output_tokens": 7}}})
"""

darwin_only = pytest.mark.skipif(sys.platform != "darwin", reason="the agy harness is macOS only")


@pytest.fixture
def base(tmp_path):
    """A working area outside the system temp roots, which run_agent refuses
    under agy."""
    resolved = str(tmp_path.resolve()) + "/"
    if not resolved.startswith(("/tmp/", "/private/tmp/", "/var/tmp/", "/private/var/tmp/")):
        yield tmp_path
        return
    path = Path(tempfile.mkdtemp(dir=Path.home(), prefix=".pr-review-agent-test-"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _install_fake(base: Path, control: dict) -> Path:
    bindir = base / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "control.json").write_text(json.dumps(control))
    fake = bindir / "agy"
    fake.write_text(_FAKE_AGY)
    fake.chmod(0o755)
    return bindir


def _calls(base: Path) -> list[dict]:
    log = base / "bin" / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _run_agent(
    base: Path,
    mode="read-only",
    *,
    agent=AGENT,
    control=None,
    clone=None,
    prompt=PROMPT,
    lib=LIB,
    mock_darwin=False,
    env=None,
):
    bindir = _install_fake(base, {"response": RESULT, **(control or {})})
    clone = clone or base / "clone"
    clone.mkdir(exist_ok=True)
    (clone / "prompt.txt").write_text(prompt)
    raw = clone / ".pr-review-raw.txt"
    script = (
        ("uname() { printf '%s\\n' Darwin; }; " if mock_darwin else "")
        + f"REVIEW_HARNESS=agy; REVIEW_MODEL={MODEL}; REVIEW_EFFORT={EFFORT}; "
        'cd "$1"; shift; rc=0; run_agent "$@" || rc=$?; exit "$rc"'
    )
    args = [str(clone), mode, "30", "prompt.txt", str(raw), "phase", *([agent] if agent else [])]
    result = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; source "{lib}"; {script}', "_", *args],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "PR_REVIEW_PLANTED": "operator secret",
            **(env or {}),
        },
        timeout=60,
    )
    return result, raw


def _flag(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


@pytest.mark.parametrize("risk_model", ["", MODEL, "alternate-model"])
def test_agy_risk_check_uses_low_by_default_and_respects_overrides(base, risk_model):
    bindir = _install_fake(base, {"response": '{"risky":true,"reason":"Boundary change"}'})
    diff = base / "numbered.diff"
    diff.write_text("numbered diff")
    result = subprocess.run(
        [
            "bash",
            "-c",
            'set -euo pipefail; source "$1"; uname() { printf Darwin; }; '
            'REVIEW_HARNESS=agy REVIEW_MODEL="$2" REVIEW_EFFORT=high; '
            'RISK_CHECK_MODEL="$5" run_risk_check "$3" "$4" "$REVIEW_MODEL"',
            "_",
            str(LIB),
            MODEL,
            str(diff),
            str(base),
            risk_model,
        ],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "TMPDIR": str(base),
            "PR_REVIEW_STATE_DIR": str(base / "state"),
        },
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "true\n"
    (call,) = _calls(base)
    assert _flag(call["argv"], "--model") == (risk_model or "gemini-4-neon")
    if not risk_model:
        assert _flag(call["argv"], "--effort") == "low"
    elif risk_model == MODEL:
        assert _flag(call["argv"], "--effort") == EFFORT
    else:
        assert "--effort" not in call["argv"]
    assert call["input"]["message"]["content"].endswith("\n\n" + diff.read_text())


def test_bounded_risk_check_uses_an_empty_workspace_and_disables_all_tools(base):
    bindir = _install_fake(
        base,
        {"no_tool": True, "response": '{"risky":false,"reason":"No boundary change"}'},
    )
    diff = base / "numbered.diff"
    diff.write_text("numbered diff")
    state = base / "budget.sqlite"
    result = subprocess.run(
        [
            "bash",
            "-c",
            'set -euo pipefail; source "$1"; uname() { printf Darwin; }; '
            "REVIEW_HARNESS=codex REVIEW_MODEL=codex-base REVIEW_EFFORT=high "
            'BOUNDED_STATE="$5" RISK_CHECK_MODEL=agy:gemini-test '
            'run_risk_check "$2" "$3" "$4"',
            "_",
            str(LIB),
            str(diff),
            str(base),
            "codex-base",
            str(state),
        ],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "TMPDIR": str(base),
            "PR_REVIEW_STATE_DIR": str(base / "state"),
        },
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "false\n"
    (call,) = _calls(base)
    assert call["tree"] == []
    assert call["mcp"] is None
    assert _flag(call["argv"], "--model") == "gemini-test"
    assert {"--sandbox", "--no-server", "--disable-slash-commands"} <= set(call["argv"])
    deny = set(json.loads(_flag(call["argv"], "--settings"))["permissions"]["deny"])
    assert {
        "run_command(*)",
        "read_file(*)",
        "view_file(*)",
        "list_directory(*)",
        "search_files(*)",
        "mcp(*)",
    } <= deny
    assert call["input"]["message"]["content"].endswith("\n\nnumbered diff")


@pytest.mark.parametrize("target", ["agy:claude-test", "agy:gemini-test:extra"])
def test_bounded_risk_check_rejects_non_gemini_or_invalid_targets(base, target):
    bindir = _install_fake(base, {"no_tool": True})
    diff = base / "numbered.diff"
    diff.write_text("numbered diff")
    result = subprocess.run(
        [
            "bash",
            "-c",
            'set -euo pipefail; source "$1"; '
            'REVIEW_HARNESS=codex REVIEW_MODEL=codex-base BOUNDED_STATE="$4" '
            'RISK_CHECK_MODEL="$3" run_risk_check "$2" "$5" codex-base',
            "_",
            str(LIB),
            str(diff),
            target,
            str(base / "budget.sqlite"),
            str(base),
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"},
        timeout=30,
    )
    assert result.returncode != 0
    assert _calls(base) == []


@pytest.mark.parametrize(
    ("mode", "expected_tools", "steps"),
    [
        ("inline", [], []),
        (
            "lookup",
            ["review_patch", "caller_locations"],
            [
                {
                    "step_type": "tool",
                    "state": "DONE",
                    "tool_name": "mcp_review_review_patch",
                    "tool_info": {"output": "numbered patch"},
                }
            ],
        ),
    ],
)
def test_bounded_agy_loads_only_review_mcp_in_a_private_empty_workspace(
    base, mode, expected_tools, steps
):
    clone = base / "clone"
    clone.mkdir()
    (clone / "secret.txt").write_text("not in the agy workspace")
    state = base / "budget.sqlite"
    if mode == "lookup":
        state.with_suffix(".callers").write_text("caller pages")
    (clone / "diff").touch()
    result, raw = _run_agent(
        base,
        agent="review-agent-code",
        control={"no_tool": True, "steps": steps},
        mock_darwin=True,
        env={
            "BOUNDED_STATE": str(state),
            "BOUNDED_CODE_DIFF": mode,
            "DIFF_FILE": str(clone / "diff"),
            "HEAD_OID": "a" * 40,
            "PRA_MCP_PYTHON": str(base / "mcp-python"),
            "PRA_UI_AGENT_NAME": "code-2",
            "SCRATCH": str(clone),
        },
    )
    assert result.returncode == 0, result.stderr
    assert raw.read_text() == RESULT
    (call,) = _calls(base)
    assert call["tree"] == []
    assert "--no-server" in call["argv"]
    assert str(Path.home()) != call["env"]["HOME"]
    assert not Path(call["env"]["HOME"]).exists()
    assert "not in the agy workspace" not in call["input"]["message"]["content"]
    assert "The working directory is empty." in call["input"]["message"]["content"]
    names = ["file_read", "file_find", "code_search", *expected_tools]
    assert call["mcp"] == {
        "mcpServers": {
            "review": {
                "command": str(base / "mcp-python"),
                "args": [
                    "-I",
                    str(DAEMON / "review_mcp.py"),
                    "--state",
                    str(state),
                    "--repo",
                    str(clone),
                    "--diff",
                    str(clone / "diff"),
                    "--head",
                    "a" * 40,
                    "--patch-mode",
                    mode,
                    "--role",
                    "code-2",
                ],
                "tools": {name: {"eager": True} for name in names},
            }
        }
    }
    settings = json.loads(_flag(call["argv"], "--settings"))
    assert settings["toolPermission"] == "request-review"
    assert settings["permissions"]["allow"] == [f"mcp(review/{name})" for name in names]
    assert {"command(*)", "read_file(*)", "write_file(*)", "read_url(*)"} <= set(
        settings["permissions"]["deny"]
    )
    assert "mcp(*)" not in settings["permissions"]["deny"]
    usage = json.loads(raw.with_suffix(".txt.usage.json").read_text())
    assert usage["inputs"]["mcp_tool_count"] == len(names)


@pytest.mark.parametrize("tool_activity", [False, True])
def test_bounded_agy_verifier_has_no_review_mcp(base, tool_activity):
    clone = base / "clone"
    clone.mkdir()
    (clone / "uncited.txt").write_text("Not Verifier evidence.")
    state = base / "budget.sqlite"
    state.with_suffix(".callers").write_text("caller pages")
    result, raw = _run_agent(
        base,
        control={
            "no_tool": True,
            "steps": [{"step_type": "tool", "state": "DONE", "tool_name": "mcp_review_file_read"}]
            if tool_activity
            else [],
        },
        mock_darwin=True,
        env={
            "BOUNDED_STATE": str(state),
            "DIFF_FILE": str(clone / "diff"),
            "HEAD_OID": "a" * 40,
            "PRA_UI_AGENT_NAME": "verifier-code",
            "SCRATCH": str(clone),
        },
    )
    (call,) = _calls(base)
    assert call["tree"] == []
    assert call["mcp"] is None
    assert "--no-server" in call["argv"]
    settings = json.loads(_flag(call["argv"], "--settings"))
    assert not settings["permissions"]["allow"]
    assert {"mcp(*)", "run_command(*)", "read_file(*)", "view_file(*)"} <= set(
        settings["permissions"]["deny"]
    )
    if tool_activity:
        assert result.returncode != 0
        assert "Unexpected tool" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert raw.read_text() == RESULT


def test_bounded_agy_does_not_launch_if_review_config_fails(base):
    result, _ = _run_agent(
        base,
        agent="review-agent-code",
        mock_darwin=True,
        env={
            "BOUNDED_STATE": str(base / "budget.sqlite"),
            "BOUNDED_CODE_DIFF": "unsupported",
            "DIFF_FILE": str(base / "diff"),
            "HEAD_OID": "a" * 40,
            "PRA_UI_AGENT_NAME": "code",
            "SCRATCH": str(base),
        },
    )
    assert result.returncode != 0
    assert "invalid choice" in result.stderr
    assert _calls(base) == []


def test_bounded_agy_review_checks_codex_overrides_in_bounded_mode():
    result = subprocess.run(
        [
            "bash",
            "-c",
            'set -euo pipefail; source "$1"; '
            'require_real_codex() { printf "%s\\n" "$*"; }; '
            "BOUNDED_STATE=budget.sqlite require_review_harness codex --bounded-risk-check",
            "_",
            str(LIB),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "--bounded\n"


@pytest.mark.parametrize("role", ["code", "intent", "security"])
def test_agy_finder_receives_trusted_contract_and_role_permissions(base, role):
    clone = base / "clone"
    (clone / "docs").mkdir(parents=True)
    (clone / "docs" / "finder-output.md").write_text("PLANTED OUTPUT CONTRACT\n")
    credentials = dict.fromkeys(("GH_TOKEN", "GITHUB_TOKEN", "GITHUB_APP_TOKEN"), "test-value")
    result, _ = _run_agent(
        base, agent=f"review-agent-{role}", clone=clone, mock_darwin=True, env=credentials
    )
    assert result.returncode == 0, result.stderr
    (call,) = _calls(base)
    settings = json.loads(_flag(call["argv"], "--settings"))
    deny = settings["permissions"]["deny"]
    assert ("run_command(*)" in deny) == (role != "intent")
    assert {"read_url(*)", "mcp(*)"} <= set(deny)
    assert not credentials.keys() & call["env"].keys()
    content = call["input"]["message"]["content"]
    contract = (REPO_ROOT / "docs" / "finder-output.md").read_text().strip()
    assert content.endswith(f"{contract}\n\n{PROMPT}")
    assert f"## {role.title()}\n" in content
    assert "PLANTED OUTPUT CONTRACT" not in content


@pytest.mark.parametrize("contract", [None, " \n\t"])
def test_agy_does_not_launch_security_finder_without_bundled_contract(base, contract):
    operator = base / "operator"
    daemon = operator / "daemon"
    daemon.mkdir(parents=True)
    for name in ("lib.sh", "agent_isolation.py"):
        shutil.copyfile(DAEMON / name, daemon / name)
    for module in DAEMON.glob("lib-*.sh"):
        shutil.copyfile(module, daemon / module.name)
    docs = operator / "docs"
    docs.mkdir()
    shutil.copyfile(REPO_ROOT / "docs" / "review-guide.md", docs / "review-guide.md")
    if contract is not None:
        (docs / "finder-output.md").write_text(contract)
    shutil.copytree(AGENTS, operator / ".claude" / "agents")
    result, _ = _run_agent(
        base, agent="review-agent-security", lib=daemon / "lib.sh", mock_darwin=True
    )
    assert result.returncode == 1
    assert "finder-output.md: expected a readable, nonempty file" in result.stderr
    assert _calls(base) == []


def test_read_only_runs_sandboxed_in_a_private_home_with_an_emptied_environment(base):
    result, raw = _run_agent(base, mock_darwin=True)
    assert result.returncode == 0, result.stderr
    (call,) = _calls(base)
    argv, env = call["argv"], call["env"]
    body = (AGENTS / f"{AGENT}.md").read_text().split("---\n", 2)[2]
    assert _flag(argv, "--model") == MODEL and _flag(argv, "--effort") == EFFORT
    assert "--sandbox" in argv and "--disable-slash-commands" in argv
    assert _flag(argv, "--output-format") == "stream-json"
    assert "--print=" in argv and _flag(argv, "--input-format") == "stream-json"
    assert call["input"] == {
        "event": "user",
        "message": {"role": "user", "content": body.rstrip("\n") + "\n\n" + PROMPT},
    }
    settings = json.loads(_flag(argv, "--settings"))
    assert settings["enableTerminalSandbox"] and settings["toolPermission"] == "proceed-in-sandbox"
    for rule in (
        "write_file(*)",
        "read_url(*)",
        "mcp(*)",
        "read_file(/tmp)",
        "run_command(*)",
        "read_file(*)",
    ):
        assert rule in settings["permissions"]["deny"]
    assert call["tree"] == []
    assert settings["permissions"]["allow"] == []
    # Nothing of the operator's reaches agy: not their HOME, not their variables.
    assert env["HOME"] != os.environ["HOME"]
    assert call["keychains"] == str(Path.home() / "Library" / "Keychains")
    assert not {"PR_REVIEW_PLANTED", "USER"} & set(env)
    assert env["TMPDIR"].startswith(str(Path(env["HOME"]).parent))
    assert not Path(env["HOME"]).exists(), "the private home outlives the call"
    assert raw.read_text() == RESULT
    assert raw.with_name(raw.name + ".tokens").read_text() == "107"
    assert not raw.with_name(raw.name + ".cost").exists()
    assert "→ Shell cat in.txt" in result.stderr


@darwin_only
def test_large_prompt_is_sent_in_one_stdin_event_not_in_argv(base):
    prompt = 'A quote " and a newline\n' * 20_000
    result, raw = _run_agent(base, agent="", prompt=prompt)
    assert result.returncode == 0, result.stderr
    (call,) = _calls(base)
    assert all(len(arg) < 1024 for arg in call["argv"])
    assert call["input"]["message"]["content"] == prompt
    assert raw.read_text() == RESULT


@darwin_only
def test_agy_strips_only_its_private_copy_and_leaves_the_shared_clone_unchanged(base):
    clone = base / "clone"
    for d in (".agents", ".AGENT", "_agents", "_agent", "sub/.agents"):
        (clone / d).mkdir(parents=True)
        (clone / d / "hooks.json").write_text("{}")
    for f in ("GEMINI.md", "agents.md", "sub/GEMINI.md"):
        (clone / f).write_text("planted")
    (clone / ".pr-review-diff-numbered.txt").write_text("diff supplied by the daemon")
    (clone / "linked").symlink_to("sub/GEMINI.md")
    result, _ = _run_agent(base, clone=clone, agent="review-agent-reply")
    assert result.returncode == 0, result.stderr
    (call,) = _calls(base)
    assert Path(call["cwd"]) != clone
    assert not Path(call["cwd"]).exists()
    assert call["tree"] == [
        ".pr-review-diff-numbered.txt",
        ".pr-review-raw.txt",
        ".pr-review-raw.txt.events",
        ".pr-review-raw.txt.system.md",
        "linked",
        "prompt.txt",
        "sub",
    ]
    for d in (".agents", ".AGENT", "_agents", "_agent"):
        assert (clone / d / "hooks.json").read_text() == "{}"
    assert (clone / "GEMINI.md").read_text() == (clone / "agents.md").read_text() == "planted"
    assert (clone / "sub" / "GEMINI.md").exists() and (clone / "sub" / ".agents").exists()


@darwin_only
def test_a_run_that_does_not_succeed_fails_and_leaves_no_output(base):
    result, raw = _run_agent(base, control={"status": "ERROR", "error": "invalid model"})
    assert result.returncode == 1
    assert raw.read_text() == ""
    assert "ERROR: invalid model" in result.stderr


def test_result_error_is_retained_with_cli_stderr(tmp_path):
    stderr = tmp_path / "finder.stderr"
    stderr.write_text("native warning\n")
    result = json.dumps(
        {"event": "result", "result": {"status": "ERROR", "error": "invalid model"}}
    )
    assert (
        agy_exec.format_stream(
            [result], "", tmp_path / "raw", tmp_path / "tokens", stderr_out=stderr
        )
        == 1
    )
    assert stderr.read_text().splitlines() == [
        "native warning",
        "",
        "agy result: ERROR: invalid model",
    ]


def test_bounded_formatter_accepts_one_success_result_without_tool_activity(tmp_path):
    raw = tmp_path / "raw"
    lines = [
        json.dumps({"event": "init"}),
        json.dumps(
            {
                "event": "result",
                "result": {"status": "SUCCESS", "response": '{"risky":false}'},
            }
        ),
    ]
    assert (
        agy_exec.format_stream(
            lines,
            "",
            raw,
            tmp_path / "tokens",
            bounded_risk_check=True,
        )
        == 0
    )
    assert raw.read_text() == '{"risky":false}'


@pytest.mark.parametrize(
    "lines",
    [
        [],
        [
            "not json",
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}),
        ],
        [
            json.dumps({"step_update": {"step_type": "tool", "state": "ACTIVE"}}),
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}),
        ],
        [
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "one"}}),
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "two"}}),
        ],
        [json.dumps({"event": "result", "result": {"status": "ERROR", "response": "no"}})],
        [json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": {}}})],
        [json.dumps({"event": "result", "result": ["invalid"]})],
    ],
)
def test_bounded_formatter_rejects_incomplete_or_active_streams(tmp_path, lines):
    raw = tmp_path / "raw"
    assert (
        agy_exec.format_stream(
            lines,
            "",
            raw,
            tmp_path / "tokens",
            bounded_risk_check=True,
        )
        == 1
    )
    assert not raw.exists()


@pytest.mark.parametrize(
    ("review_tools", "step", "expected"),
    [
        (["file_read"], {}, 0),
        (
            ["file_read"],
            {
                "tool_name": "call_mcp_tool",
                "tool_info": {"parameters": {"ServerName": "review", "ToolName": "file_read"}},
            },
            0,
        ),
        (
            ["file_read"],
            {
                "tool_name": "call_mcp_tool",
                "tool_info": {"parameters": {"ServerName": "other", "ToolName": "file_read"}},
            },
            1,
        ),
        (["file_read"], {"tool_name": "view_file"}, 1),
        (["file_read"], {"tool_name": "mcp_review_code_search"}, 1),
        (["file_read"], {"tool_name": "mcp_review_file_read", "state": "ERROR"}, 1),
        (
            ["file_read"],
            {"tool_name": "mcp_review_file_read", "tool_info": {"error": {"message": "failed"}}},
            1,
        ),
        (["file_read"], {"step_type": "subagent"}, 1),
        (["review_patch"], {}, 1),
        (["review_patch"], {"tool_name": "mcp_review_review_patch"}, 1),
    ],
)
def test_bounded_formatter_accepts_only_successful_review_tools(
    tmp_path, review_tools, step, expected
):
    raw = tmp_path / "raw"
    lines = []
    if step:
        lines.append(json.dumps({"step_update": {"step_type": "tool", "state": "DONE", **step}}))
    lines.append(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}))
    assert (
        agy_exec.format_stream(lines, "", raw, tmp_path / "tokens", review_tools=review_tools)
        == expected
    )
    assert raw.exists() == (expected == 0)


@darwin_only
def test_orchestrate_and_a_clone_under_a_system_temp_root_are_refused(base):
    result, _ = _run_agent(base, mode="orchestrate")
    assert result.returncode == 1 and "unknown mode 'orchestrate'" in result.stderr
    clone = Path(tempfile.mkdtemp(dir="/tmp", prefix="pr-review-agy-test-"))
    try:
        result, _ = _run_agent(base, clone=clone)
    finally:
        shutil.rmtree(clone, ignore_errors=True)
    assert result.returncode == 1 and "refusing to run agy" in result.stderr
    assert _calls(base) == []


def test_usage_distinguishes_repeated_arguments_from_different_ranges_of_one_file(tmp_path):
    def step(name, state="DONE", **params):
        return json.dumps(
            {
                "step_update": {
                    "step_type": "tool",
                    "state": state,
                    "tool_name": name,
                    "tool_info": {"parameters": params},
                }
            }
        )

    lines = [
        step("view_file", "ACTIVE", Path="private", StartLine=1),
        step("view_file", Path="private", StartLine=1),
        step("view_file", StartLine=1, Path="private"),
        step("view_file", Path="private", StartLine=50),
        step("view_file", Path="./.pr-review-context.json"),
        step("grep_search", Query="private"),
        step("run_command", "ERROR", CommandLine="private"),
        step("private"),
        json.dumps({"event": "result", "result": {"status": "SUCCESS"}}),
    ]
    usage = tmp_path / "usage"
    assert (
        agy_exec.format_stream(lines, "", tmp_path / "raw", tmp_path / "tokens", usage_out=usage)
        == 0
    )
    data = json.loads(usage.read_text())
    assert data["tool_calls"] == 7
    assert data["tools"] == {
        "read": 4,
        "search": 1,
        "shell": 1,
        "other": 1,
        "repeat": 1,
        "reread": 2,
        "context": 1,
    }
    assert "private" not in usage.read_text()


def test_only_finished_tool_steps_render_and_a_denied_one_says_so():
    def step(state, params):
        return {
            "step_update": {
                "step_type": "tool",
                "state": state,
                "tool_name": "view_file",
                "tool_info": {"parameters": params},
            }
        }

    assert agy_exec.render_event(step("ACTIVE", {"Path": "a.py"})) is None
    assert agy_exec.render_event(step("DONE", {"Path": "a.py"})) == "→ view_file a.py"
    assert agy_exec.render_event(step("ERROR", {"Path": "/etc/x"})) == "→ view_file /etc/x · denied"
    assert agy_exec.render_event({"step_update": {"step_type": "agent_response"}}) is None


@pytest.mark.parametrize(("status", "rc"), [("SUCCESS", 0), ("ERROR", 1)])
def test_formatter_records_usage_even_when_the_call_fails(tmp_path, status, rc):
    raw = tmp_path / "raw"
    tokens = tmp_path / "tokens"
    usage = tmp_path / "usage.json"
    lines = [
        json.dumps(
            {
                "step_update": {
                    "step_type": "tool",
                    "state": "DONE",
                    "tool_name": "view_file",
                    "tool_info": {"parameters": {"Path": "private.py"}},
                }
            }
        ),
        json.dumps(
            {
                "event": "result",
                "result": {
                    "status": status,
                    "response": "private response",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 7,
                        "thinking_tokens": 3,
                        "cache_read_tokens": 40,
                        "total_tokens": 107,
                    },
                },
            }
        ),
    ]
    assert agy_exec.format_stream(lines, "", raw, tokens, usage_out=usage) == rc
    assert raw.exists() == (rc == 0)
    assert tokens.read_text() == "107"
    data = json.loads(usage.read_text())
    assert isinstance(data.pop("elapsed_ms"), int)
    turns = data.pop("turns")
    assert len(turns) == 1
    assert isinstance(turns[0].pop("elapsed_ms"), int)
    assert turns == [
        {
            "turn": 1,
            "tool_calls": 1,
            "input_tokens": 100,
            "output_tokens": 7,
            "cache_read_input_tokens": 40,
            "thinking_tokens": 3,
            "total_tokens": 107,
        }
    ]
    assert data == {
        "tool_calls": 1,
        "tools": {
            "read": 1,
            "search": 0,
            "shell": 0,
            "other": 0,
            "repeat": 0,
            "reread": 0,
            "context": 0,
        },
        "usage": [
            {
                "input_tokens": 100,
                "output_tokens": 7,
                "cache_read_input_tokens": 40,
                "thinking_tokens": 3,
                "total_tokens": 107,
            }
        ],
    }
    assert "private" not in usage.read_text()


def _resolve(fn: str, dotenv: Path, env: dict):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("REVIEW_")}
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail; source "{LIB}"; {fn}', "_", str(dotenv)],
        capture_output=True,
        text=True,
        env={**clean, **env},
    )


def test_agy_is_a_harness_and_needs_an_explicit_model(tmp_path):
    none = tmp_path / "none"
    assert _resolve('resolve_review_harness "$1"', none, {"REVIEW_HARNESS": "agy"}).stdout == "agy"
    result = _resolve('resolve_review_model "$1" agy', none, {})
    assert result.returncode != 0 and "REVIEW_HARNESS=agy needs REVIEW_MODEL" in result.stderr
    ok = _resolve('resolve_review_model "$1" agy', none, {"REVIEW_MODEL": "claude-x"})
    assert ok.stdout == "claude-x"


def test_list_models_folds_each_effort_slug_into_its_model(base):
    listing = "m-one-high\tM\nm-one-low\tM\nm-one-xhigh\tM\nplain\tP\n"
    bindir = _install_fake(base, {"models": listing})
    result = subprocess.run(
        ["bash", str(SETUP), "--list-models", "--harness", "agy", str(base / ".env")],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"},
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "m-one\tlow,high,xhigh",
        "plain\tlow,medium,high,xhigh,max",
    ]
