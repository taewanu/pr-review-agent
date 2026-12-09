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
here = os.path.dirname(os.path.abspath(__file__))
control = json.load(open(os.path.join(here, "control.json")))
argv = sys.argv[1:]
with open(os.path.join(here, "calls.jsonl"), "a") as f:
    link = os.path.join(os.environ.get("HOME", ""), "Library", "Keychains")
    agent = os.path.join(os.environ.get("HOME", ""), ".gemini", "config", "agents",
                         "pr-review-agent.md")
    f.write(json.dumps({"argv": argv, "exe": sys.argv[0], "cwd": os.getcwd(),
                        "env": dict(os.environ),
                        "tree": sorted(os.listdir(".")),
                        "keychains": os.readlink(link) if os.path.islink(link) else None,
                        "agent": open(agent).read() if os.path.exists(agent) else None}) + "\\n")
if argv[:1] in (["models"], ["usage"]):
    sys.stdout.write(control.get(argv[0], ""))
    sys.exit(control.get(argv[0] + "_rc", 0))
def emit(event):
    print(json.dumps(event), flush=True)
emit({"event": "init", "init": {"permission_mode": "proceed-in-sandbox"}})
emit({"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE",
      "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": "cat in.txt"}}}})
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


def _run_agent(base: Path, mode="read-only", *, agent=AGENT, control=None, clone=None):
    bindir = _install_fake(base, {"response": RESULT, **(control or {})})
    clone = clone or base / "clone"
    clone.mkdir(exist_ok=True)
    (clone / "prompt.txt").write_text(PROMPT)
    raw = clone / ".pr-review-raw.txt"
    script = (
        f"REVIEW_HARNESS=agy; REVIEW_MODEL={MODEL}; REVIEW_EFFORT={EFFORT}; "
        'cd "$1"; shift; rc=0; run_agent "$@" || rc=$?; exit "$rc"'
    )
    args = [str(clone), mode, "30", "prompt.txt", str(raw), "phase", *([agent] if agent else [])]
    result = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; source "{LIB}"; {script}', "_", *args],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "PR_REVIEW_PLANTED": "operator secret",
        },
        timeout=60,
    )
    return result, raw


def _flag(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


@darwin_only
def test_read_only_runs_sandboxed_in_a_private_home_with_an_emptied_environment(base):
    result, raw = _run_agent(base)
    assert result.returncode == 0, result.stderr
    (call,) = _calls(base)
    argv, env = call["argv"], call["env"]
    body = (AGENTS / f"{AGENT}.md").read_text().split("---\n", 2)[2]
    assert _flag(argv, "--model") == MODEL and _flag(argv, "--effort") == EFFORT
    assert "--sandbox" in argv and "--disable-slash-commands" in argv
    assert _flag(argv, "--output-format") == "stream-json"
    prompt = next(a for a in argv if a.startswith("--print="))[len("--print=") :]
    assert prompt == PROMPT.rstrip("\n")
    # The role body is the agent's system prompt, and the agent gets two tools.
    assert _flag(argv, "--agent") == "pr-review-agent"
    front, system = call["agent"].split("---\n")[1:3]
    assert system == body.rstrip("\n") + "\n"
    assert "tools:\n  - run_command\n  - view_file\n" in front
    assert os.path.isabs(call["exe"]) and Path(call["exe"]).name == "agy"
    settings = json.loads(_flag(argv, "--settings"))
    assert settings["enableTerminalSandbox"] and settings["toolPermission"] == "proceed-in-sandbox"
    for rule in ("write_file(*)", "read_url(*)", "mcp(*)", "read_file(/tmp)"):
        assert rule in settings["permissions"]["deny"]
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
def test_the_clones_customizations_are_removed_at_every_depth_before_agy_runs(base):
    clone = base / "clone"
    for d in (".agents", ".AGENT", "_agents", "_agent", "sub/.agents", "sub/deep/_agent"):
        (clone / d).mkdir(parents=True)
        (clone / d / "hooks.json").write_text("{}")
    for f in ("GEMINI.md", "agents.md", "sub/GEMINI.md", "sub/keep.md"):
        (clone / f).write_text("planted")
    result, _ = _run_agent(base, clone=clone)
    assert result.returncode == 0, result.stderr
    (call,) = _calls(base)
    assert ".agents" not in call["tree"] and "GEMINI.md" not in call["tree"]
    left = sorted(str(p.relative_to(clone)) for p in (clone / "sub").rglob("*"))
    assert left == ["sub/deep", "sub/keep.md"]


@darwin_only
def test_a_run_that_does_not_succeed_fails_and_leaves_no_output(base):
    result, raw = _run_agent(base, control={"status": "ERROR", "error": "invalid model"})
    assert result.returncode == 1
    assert raw.read_text() == ""
    assert "ERROR: invalid model" in result.stderr


@darwin_only
def test_orchestrate_and_a_clone_under_a_system_temp_root_are_refused(base):
    result, _ = _run_agent(base, mode="orchestrate")
    assert result.returncode == 1 and "agy cannot run orchestrate mode" in result.stderr
    clone = Path(tempfile.mkdtemp(dir="/tmp", prefix="pr-review-agy-test-"))
    try:
        result, _ = _run_agent(base, clone=clone)
    finally:
        shutil.rmtree(clone, ignore_errors=True)
    assert result.returncode == 1 and "refusing to run agy" in result.stderr
    assert _calls(base) == []


def test_only_finished_tool_steps_render_and_a_failed_one_says_so():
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
    assert agy_exec.render_event(step("ERROR", {"Path": "/etc/x"})) == "→ view_file /etc/x · failed"
    assert agy_exec.render_event({"step_update": {"step_type": "agent_response"}}) is None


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


def test_an_agy_on_path_that_resolves_to_another_binary_is_refused(base):
    shim_dir = base / "shims"
    shim_dir.mkdir()
    (shim_dir / "agy").symlink_to(shutil.which("true"))
    result = subprocess.run(
        ["bash", "-c", f'source "{LIB}"; real_agy'],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": f"{shim_dir}{os.pathsep}{os.environ['PATH']}"},
    )
    assert result.returncode == 1 and "not an agy binary" in result.stderr


def _print_editor_task(harness: str, clone: Path) -> str:
    script = (
        f'set -euo pipefail; source "{LIB}"; cd "$1"; '
        'print_editor_task "$2" draft.json diff.txt intent.md'
    )
    result = subprocess.run(
        ["bash", "-c", script, "_", str(clone), harness],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_the_editor_prompt_inlines_inputs_only_where_they_stay_off_argv(tmp_path):
    # agy takes its prompt only as a command-line argument, so a diff inlined
    # there would hit the operating system's argument limit on a large PR and
    # the editor would never start; claude reads its prompt from stdin.
    diff = "1│+" + "x" * 300_000 + "\n"
    (tmp_path / "draft.json").write_text('{"summary": "s", "comments": []}')
    (tmp_path / "diff.txt").write_text(diff)
    (tmp_path / "intent.md").write_text("what it says\n")

    agy = _print_editor_task("agy", tmp_path)
    assert "The draft payload is at: draft.json" in agy
    assert "The line-numbered diff is at: diff.txt" in agy
    assert "What the change says it does is at: intent.md" in agy
    assert diff not in agy and len(agy) < 500

    claude = _print_editor_task("claude", tmp_path)
    assert "=== DIFF (line-numbered) ===" in claude
    assert diff in claude
    assert "=== WHAT THE CHANGE SAYS IT DOES (for intent findings) ===" in claude


def test_the_editor_prompt_drops_the_intent_input_when_its_file_is_empty(tmp_path):
    (tmp_path / "draft.json").write_text("{}")
    (tmp_path / "diff.txt").write_text("diff\n")
    (tmp_path / "intent.md").write_text("")
    for harness in ("agy", "claude"):
        assert "intent" not in _print_editor_task(harness, tmp_path)


def test_list_models_refuses_an_agy_that_resolves_to_another_binary(base):
    shim_dir = base / "shims"
    shim_dir.mkdir()
    (shim_dir / "agy").symlink_to(shutil.which("true"))
    result = subprocess.run(
        ["bash", str(SETUP), "--list-models", "--harness", "agy", str(base / ".env")],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": f"{shim_dir}{os.pathsep}{os.environ['PATH']}"},
        timeout=60,
    )
    assert result.returncode != 0
    assert "not an agy binary" in result.stderr
