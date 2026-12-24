#!/usr/bin/env python3
"""The codex side of lib.sh's run_agent: builds the `codex exec` argv, and renders
its `--json` events as the same activity lines and closing line stream_format.py
prints for claude.

`argv` prints the argv NUL-separated, so a path or prompt holding a newline
survives the trip into a bash array. `format` follows the events file codex
writes until codex's process is gone; codex itself writes the final message to
the `-o` file, so the formatter only narrates and records the token count.
`check` verifies the CLI options and a sandboxed file read before review starts.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

from agent_isolation import github_cli_paths
from caller_locations import caller_path, caller_role
from stream_format import (
    ToolUsage,
    clone_roots,
    closing_line,
    describe_tool,
    emit,
    prose,
    text_columns,
    write_usage,
)

PROFILE = "pr-review-agent"
NO_PROMPT = "No prompt provided via stdin."
# The shared temp roots on Linux and their real paths on macOS, where /tmp and
# /var/tmp are symlinks into /private.
TEMP_ROOTS = ("/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp")
ERROR_EVENTS = ("turn.failed", "error")
SANDBOX_DENIED = "sandbox-exec: sandbox_apply: Operation not permitted"
SANDBOX_FAILURE = (
    "Codex cannot start a read-only review command. Run "
    "'python3 daemon/codex_exec.py check' in the terminal that starts the daemon. "
    "On macOS, use a regular terminal outside an existing sandbox."
)


def _toml_string(text: str) -> str:
    """A TOML basic string. JSON's escaping is TOML's, except that TOML also forbids
    a raw DEL, and an astral character escaped as a JSON surrogate pair is not a
    valid TOML escape, so non-ASCII stays literal."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def real_codex(codex_on_path: str | None) -> str:
    """The real path of the codex binary on PATH, or SystemExit saying what to fix."""
    if codex_on_path is None:
        raise SystemExit("codex is not on PATH")
    codex_bin = os.path.realpath(codex_on_path)
    if not os.path.basename(codex_bin).startswith("codex"):
        raise SystemExit(
            f"codex on PATH ({codex_on_path}) resolves to {codex_bin}, which is not a codex"
            " binary (a version-manager shim?); put the directory holding the real codex"
            " binary on PATH ahead of the shim"
        )
    return codex_bin


def find_codex(search_path: str) -> tuple[str, str | None]:
    """The real path of the first codex on `search_path` that is not a
    version-manager shim, and the first shim it skipped (None when it skipped
    none), or SystemExit saying what to fix. A relative entry is skipped because
    the working directory is the per-PR clone, whose files the PR author controls."""
    shims = []
    for entry in search_path.split(os.pathsep):
        candidate = os.path.join(entry, "codex")
        if not (
            os.path.isabs(entry) and os.path.isfile(candidate) and os.access(candidate, os.X_OK)
        ):
            continue
        try:
            return real_codex(candidate), shims[0] if shims else None
        except SystemExit:
            shims.append(candidate)
    return real_codex(shims[0] if shims else None), None


def build_argv(
    codex_on_path: str,
    workdir: str,
    raw_out: str,
    model: str,
    effort: str,
    system: str | None,
    gh_denies: tuple[str, ...] = (),
    *,
    no_tools: bool = False,
) -> list[str]:
    codex_bin = real_codex(codex_on_path)
    # Codex re-execs in the sandbox, so grant the install root, not just its launcher.
    install_root = os.path.dirname(os.path.dirname(codex_bin))
    argv = [
        codex_bin,
        "exec",
        # An unknown -c key is otherwise dropped in silence, and the keys below
        # are what bound the agent.
        "--strict-config",
        # The operator's own config, execpolicy rules, and session history stay
        # out of the review; --ignore-rules also drops rules files the clone
        # carries, which the PR author controls.
        "--ignore-user-config",
        "--ignore-rules",
        "--ephemeral",
        "--skip-git-repo-check",
        "-C",
        workdir,
        "-m",
        model,
        *sandbox_config(install_root, gh_denies),
        # Never --sandbox: passing it makes codex ignore default_permissions.
        "-c",
        f'default_permissions="{PROFILE}"',
    ]
    if effort:
        argv += ["-c", f"model_reasoning_effort={_toml_string(effort)}"]
    if system:
        argv += ["-c", f"developer_instructions={_toml_string(Path(system).read_text())}"]
    if no_tools:
        argv += ["--disable", "shell_tool", "--disable", "unified_exec"]
    argv += [
        # Codex loads AGENTS.md and AGENTS.override.md from the clone, which
        # would let the PR author instruct the reviewer; a zero byte budget loads
        # none of either.
        "-c",
        "project_doc_max_bytes=0",
        # Skills (the clone's .agents/skills and .codex/skills among them) and
        # plugins load even under --ignore-user-config.
        "-c",
        "skills.include_instructions=false",
        "-c",
        "skills.bundled.enabled=false",
        "-c",
        "plugins._default.enabled=false",
        "--disable",
        "apps",
        "--disable",
        "plugins",
        "--disable",
        "hooks",
        "--disable",
        "image_generation",
        # A spawned subagent is a second model session outside the shared slot
        # pool, which caps concurrent agent calls.
        "--disable",
        "multi_agent",
        "--disable",
        "multi_agent_v2",
        "-c",
        'web_search="disabled"',
        # Nobody is there to approve, so a command the profile denies fails
        # rather than waiting.
        "-c",
        'approval_policy="never"',
        "-c",
        "allow_login_shell=false",
        "--json",
        "-o",
        raw_out,
        "-",
    ]
    return argv


SOURCE_TOOLS = ("file_read", "file_find", "code_search")
REVIEW_TOOLS = {
    "inline": SOURCE_TOOLS,
    "lookup": (*SOURCE_TOOLS, "review_patch"),
    "per-file": (*SOURCE_TOOLS, "file_read_diff"),
}


def _allows_review_tools(role: str) -> bool:
    return role != "risk-check" and not role.startswith("verifier-")


def bounded_mcp_command(
    state: str, repo: str, diff: str, head: str, role: str, patch_mode: str
) -> list[str]:
    return [
        os.environ.get("PRA_MCP_PYTHON", sys.executable),
        "-I",
        str(Path(__file__).resolve().with_name("review_mcp.py")),
        "--state",
        state,
        "--repo",
        repo,
        "--diff",
        diff,
        "--head",
        head,
        "--patch-mode",
        patch_mode,
        "--role",
        role,
    ]


def bounded_tools(state: str, repo: str, role: str, patch_mode: str) -> list[str]:
    if not _allows_review_tools(role):
        return []
    tools = list(REVIEW_TOOLS[patch_mode])
    if caller_path(Path(state), Path(repo), role):
        tools.append("caller_locations")
    return tools


def bounded_options(
    state: str, repo: str, diff: str, head: str, role: str, patch_mode: str = "per-file"
) -> list[str]:
    flags = ["--disable", "shell_tool", "--disable", "shell_snapshot", "--no-subagents"]
    tools = bounded_tools(state, repo, role, patch_mode)
    if not tools:
        return flags
    python, *args = bounded_mcp_command(state, repo, diff, head, role, patch_mode)
    encoded = ",".join(map(_toml_string, args))
    config = (
        f"mcp_servers.review={{command={_toml_string(python)},args=[{encoded}],"
        f"required=true,enabled_tools={json.dumps(tools)}}}"
    )
    return [*flags, "-c", config]


def allowed_item(
    item: dict,
    role: str,
    completed: bool,
    patch_mode: str = "per-file",
    caller_locations: bool = False,
) -> bool:
    # Codex wraps parallel MCP requests in a sparse exec event and reports each tool separately.
    if item.get("type") == "tool_call":
        return (
            _allows_review_tools(role)
            and item.get("tool") == "exec"
            and set(item) == {"id", "type", "tool"}
            and isinstance(item["id"], str)
        )
    if item.get("type") in {"agent_message", "reasoning", "todo_list"}:
        return True
    result = item.get("result") or {}
    if not isinstance(result, dict) or result.get("isError"):
        return False
    if completed and item.get("tool") == "review_patch":
        content = result.get("content")
        if not isinstance(content, list) or not any(
            isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
            and part["text"].strip()
            for part in content
        ):
            return False
    return (
        _allows_review_tools(role)
        and item.get("type") == "mcp_tool_call"
        and item.get("server") == "review"
        and (
            item.get("tool") in REVIEW_TOOLS[patch_mode]
            or (caller_locations and caller_role(role) and item.get("tool") == "caller_locations")
        )
        and (not completed or item.get("status") == "completed")
        and not item.get("error")
    )


def check_accepts_argv(codex_bin: str, *, bounded: bool = False) -> None:
    """An empty prompt checks CLI options but never starts a sandboxed command."""
    # Match make_temp_dir even when macOS ignores TMPDIR or Python falls back to /tmp.
    probe_path = subprocess.check_output(
        ["mktemp", "-u", "-t", "pr-review-probe.XXXXXX"], text=True
    )
    with tempfile.TemporaryDirectory(dir=Path(probe_path).parent) as work:
        Path(system := os.path.join(work, "system.md")).write_text("startup check\n")
        denies = tuple(github_cli_paths(os.environ.get("PATH", os.defpath)))
        argv = build_argv(
            codex_bin, work, os.path.join(work, "raw"), "startup-check", "high", system, denies
        )
        env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
        os.mkdir(home := os.path.join(work, "home"))

        def run(args: list[str]) -> subprocess.CompletedProcess:
            try:
                return subprocess.run(
                    args,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    cwd=work,
                    env={**env, "CODEX_HOME": home},
                    timeout=60,
                )
            except subprocess.TimeoutExpired:
                raise SystemExit(
                    f"{codex_bin} did not answer the startup check within 60s"
                ) from None

        if bounded:
            argv[-1:-1] = bounded_options(
                str(Path(work) / "state"),
                work,
                str(Path(work) / "patch"),
                "0" * 40,
                "code",
                "inline",
            )
        proc = run(argv)
        output = proc.stderr + proc.stdout
        if NO_PROMPT not in output:
            said = next((line for line in output.splitlines() if line.strip()), "no output")
            raise SystemExit(
                f"{codex_bin} rejects what the daemon sends ({said}); run 'codex update'"
            )

        if bounded:
            flags = [
                part
                for i, arg in enumerate(argv)
                if arg == "--disable"
                for part in (arg, argv[i + 1])
            ]
            features = run([codex_bin, *flags, "features", "list"])
            disabled = {
                fields[0]
                for row in features.stdout.splitlines()
                if len(fields := row.split()) >= 2 and fields[-1] == "false"
            }
            if (
                features.returncode
                or not {"shell_tool", "shell_snapshot", "multi_agent", "multi_agent_v2"} <= disabled
            ):
                raise SystemExit("Bounded review requires disabled shell tools and subagents")
            return

        profile = sandbox_config(str(Path(codex_bin).parent.parent), denies)
        probe = run(
            [
                codex_bin,
                "sandbox",
                *profile,
                "-P",
                PROFILE,
                "-C",
                work,
                "--",
                "/bin/cat",
                "system.md",
            ]
        )
        if probe.returncode or probe.stdout != "startup check\n":
            reason = probe.stderr.strip() or "could not read the startup file"
            raise SystemExit(f"{SANDBOX_FAILURE} ({reason})")


def sandbox_config(install_root: str, gh_denies: tuple[str, ...] = ()) -> list[str]:
    """The `-c` pairs that bound what the agent's shell commands can reach."""
    # Codex requires an inline profile table. macOS :minimal temp grants need glob denies;
    # Linux glob walks can abort on root-only directories, so use path denies there.
    if sys.platform == "darwin":
        temp_denies = "".join(f'"{root}*"="deny", "{root}/**"="deny", ' for root in TEMP_ROOTS)
    elif sys.platform == "linux":
        temp_denies = "".join(f'"{root}"="deny", ' for root in TEMP_ROOTS)
    else:
        # The path deny is safe only because Linux :minimal never mounts the temp roots.
        raise SystemExit(f"the codex sandbox is untested on {sys.platform}; use macOS or Linux")
    # A gh under an already denied temp root is already hidden. On Linux
    # mounting a file there just to deny it again can break sandbox setup.
    gh_denies = tuple(
        path
        for path in gh_denies
        if not any(Path(path).is_relative_to(root) for root in TEMP_ROOTS)
    )
    tool_denies = "".join(f'{_toml_string(path)}="deny", ' for path in gh_denies)
    profile = (
        f'permissions.{PROFILE}={{filesystem={{":minimal"="read", {temp_denies}{tool_denies}'
        f'{_toml_string(install_root)}="read", ":workspace_roots"={{"."="read"}}}}, '
        f"network={{enabled=false}}}}"
    )
    return [
        "-c",
        profile,
        # Commands otherwise inherit the daemon's environment, credentials and
        # agent sockets included. git reads ~/.gitconfig and its default ignore and
        # attributes files, all denied by the profile, so each is pointed at nothing.
        "-c",
        'shell_environment_policy.inherit="core"',
        "-c",
        "shell_environment_policy.set={"
        'GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_COUNT="2", '
        'GIT_CONFIG_KEY_0="core.excludesFile", GIT_CONFIG_VALUE_0="/dev/null", '
        'GIT_CONFIG_KEY_1="core.attributesFile", GIT_CONFIG_VALUE_1="/dev/null"}',
    ]


def render_event(event: dict, roots: tuple[str, ...] = (), width: int | None = None) -> str | None:
    """Map one `codex exec --json` event to a progress line, or None to skip it. A
    completed turn renders nothing here; format_stream closes the call once."""
    etype = event.get("type")
    if etype == "item.completed":
        item = event.get("item") or {}
        if item.get("type") == "command_execution":
            command = str(item.get("command", ""))
            return f"→ {describe_tool('Shell', command, roots, width=width and width - 2)}"
        if item.get("type") == "agent_message":
            return prose(str(item.get("text", "")), roots, width)
    elif etype in ERROR_EVENTS:
        error = event.get("error") if etype == "turn.failed" else event
        return f"{etype}: {' '.join(str((error or {}).get('message', '')).split())}"
    return None


def usage_tokens(event: dict) -> int:
    """Input plus output tokens; cached input is a subset of input, not an addend."""
    usage = event.get("usage") or {}
    return sum(
        int(v) for k in ("input_tokens", "output_tokens") if isinstance(v := usage.get(k), int)
    )


def native_usage_limit(event: dict) -> bool:
    # Only the terminal CLI failure is authoritative. Agent text can quote the same message.
    error = event.get("error")
    if event.get("type") != "turn.failed" or not isinstance(error, dict):
        return False
    message = error.get("message")
    return isinstance(message, str) and message.replace("’", "'").startswith(
        ("You've hit your usage limit.", "You've hit your usage limit for ")
    )


def follow(events: Path, pid: int, poll: float = 0.2) -> Iterator[str]:
    """Yield the lines appended to `events` until process `pid` is gone. One read
    after it is gone drains what it wrote; a process that escaped the kill and
    still writes there cannot keep this going."""
    pending = ""
    with events.open(errors="replace") as f:
        while True:
            alive = _alive(pid)
            chunk = f.read()
            *lines, pending = (pending + chunk).split("\n")
            yield from lines
            if not alive:
                break
            if not chunk:
                time.sleep(poll)
    if pending:
        yield pending


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def format_stream(
    lines,
    prefix: str,
    tokens_out: Path,
    clock=time.monotonic,
    *,
    stderr_out: Path | None = None,
    usage_out: Path | None = None,
    quota_out: Path | None = None,
    bounded_role: str | None = None,
    patch_mode: str = "per-file",
    caller_locations: bool = False,
) -> int:
    """Exits 1 on turn.failed so a failure surfaces even if codex exits 0; on a
    timeout run_agent returns codex's own status."""
    if quota_out is not None:
        quota_out.unlink(missing_ok=True)
    start = clock()
    roots = clone_roots()
    failed = False
    failure = ""
    tokens = None
    usage = {}
    tools = ToolUsage()
    tool_calls = 0
    turn_tool_calls = 0
    turn_start = start
    turns: list[dict] = []
    quota_reached = False
    invalid_tool = False
    patch_read = False
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            event = None
        if not isinstance(event, dict):
            invalid_tool = True
            continue
        event_type = event.get("type")
        if (
            bounded_role
            and str(event_type).startswith("item.")
            and not allowed_item(
                event.get("item") or {},
                bounded_role,
                event_type == "item.completed",
                patch_mode,
                caller_locations,
            )
        ):
            invalid_tool = True
        quota_reached = quota_reached or native_usage_limit(event)
        if event_type == "turn.completed":
            now = clock()
            tokens = (tokens or 0) + usage_tokens(event)
            event_usage = event.get("usage") or {}
            turn_usage: dict[str, int] = {}
            for source, target in (
                ("input_tokens", "input_tokens"),
                ("output_tokens", "output_tokens"),
                ("cached_input_tokens", "cache_read_input_tokens"),
                ("cache_write_input_tokens", "cache_write_input_tokens"),
            ):
                value = event_usage.get(source)
                if isinstance(value, int) and not isinstance(value, bool):
                    usage[target] = usage.get(target, 0) + value
                    turn_usage[target] = value
            turns.append(
                {
                    "turn": len(turns) + 1,
                    "elapsed_ms": max(0, int(round((now - turn_start) * 1000))),
                    "tool_calls": turn_tool_calls,
                    **turn_usage,
                }
            )
            turn_start = now
            turn_tool_calls = 0
        if event.get("type") == "item.completed":
            item = event.get("item") or {}
            if item.get("type") == "mcp_tool_call" and item.get("tool") == "review_patch":
                patch_read = True
            is_tool = item.get("type") in ("command_execution", "mcp_tool_call")
            tool_calls += is_tool
            turn_tool_calls += is_tool
            if item.get("type") == "command_execution":
                if (
                    item.get("exit_code") == 71
                    and str(item.get("aggregated_output")).strip() == SANDBOX_DENIED
                ):
                    failed = True
                    failure = SANDBOX_FAILURE
                    emit(failure, prefix, None)
                command = item.get("command")
                tools.record("command_execution", {"command": command} if command else None)
        failed = failed or event_type == "turn.failed"
        width = text_columns(prefix)
        rendered = render_event(event, roots, width)
        if rendered is not None:
            emit(rendered, prefix, None if event_type in ERROR_EVENTS else width)
            if event_type in ERROR_EVENTS:
                failure = rendered
    if bounded_role and (invalid_tool or tokens is None):
        failed = True
        failure = "Bounded review incomplete. Unexpected tool, failed call or missing turn result."
        emit(failure, prefix, None)
    if bounded_role and patch_mode == "lookup" and not patch_read:
        failed = True
        failure = "Bounded review incomplete. Code Finder did not read the patch."
        emit(failure, prefix, None)
    if failure and stderr_out is not None:
        with stderr_out.open("a") as stream:
            stream.write(f"\n{failure}\n")
    if tokens is not None:
        elapsed = clock() - start
        tokens_out.write_text(str(tokens))
        # Shell commands do not identify which files the command actually read.
        shell = tools.counts["shell"]
        write_usage(
            usage_out,
            [usage],
            {
                "shell": shell,
                "other": tool_calls - shell,
                "repeat": tools.counts["repeat"],
            },
            turns=turns or None,
            elapsed_ms=max(0, int(round(elapsed * 1000))),
        )
        emit(closing_line(None, elapsed, None, tokens), prefix, text_columns(prefix))
    if quota_reached and quota_out is not None:
        quota_out.write_text("0")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    argv_p = sub.add_parser("argv")
    argv_p.add_argument("--workdir", required=True)
    argv_p.add_argument("--raw-out", required=True)
    argv_p.add_argument("--model", required=True)
    argv_p.add_argument("--effort", required=True)
    argv_p.add_argument("--system")
    argv_p.add_argument("--bounded", nargs=5)
    argv_p.add_argument("--gh-denies", default="[]")
    argv_p.add_argument("--no-tools", action="store_true")
    fmt_p = sub.add_parser("format")
    fmt_p.add_argument("--events", type=Path, required=True)
    fmt_p.add_argument("--while-pid", type=int, required=True)
    fmt_p.add_argument("--prefix", default="[pr-review-agent] ")
    fmt_p.add_argument("--tokens-out", type=Path, required=True)
    fmt_p.add_argument("--stderr-out", type=Path)
    fmt_p.add_argument("--usage-out", type=Path)
    fmt_p.add_argument("--quota-out", type=Path)
    fmt_p.add_argument("--bounded-role")
    fmt_p.add_argument("--caller-locations", action="store_true")
    for command in (argv_p, fmt_p):
        command.add_argument("--patch-mode", choices=REVIEW_TOOLS, default="per-file")
    sub.add_parser("check").add_argument("--bounded", action="store_true")
    args = parser.parse_args()
    if args.cmd == "format":
        return format_stream(
            follow(args.events, args.while_pid),
            args.prefix,
            args.tokens_out,
            stderr_out=args.stderr_out,
            usage_out=args.usage_out,
            quota_out=args.quota_out,
            bounded_role=args.bounded_role,
            patch_mode=args.patch_mode,
            caller_locations=args.caller_locations,
        )
    codex, skipped = find_codex(os.environ.get("PATH", os.defpath))
    if args.cmd == "check":
        check_accepts_argv(codex, bounded=args.bounded)
        if skipped:
            print(f"codex: using {codex}; {skipped} comes first on PATH but is a shim")
        return 0
    argv = build_argv(
        codex,
        args.workdir,
        args.raw_out,
        args.model,
        args.effort,
        args.system,
        tuple(json.loads(args.gh_denies)),
        no_tools=args.no_tools,
    )
    if args.bounded:
        argv[-1:-1] = bounded_options(*args.bounded, patch_mode=args.patch_mode)
    sys.stdout.write("".join(f"{a}\0" for a in argv))
    return 0


if __name__ == "__main__":
    sys.exit(main())
