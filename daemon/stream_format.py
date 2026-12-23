#!/usr/bin/env python3
"""Render a `claude -p --output-format stream-json` ndjson stream for the operator.

Sits in the pipe between the agent and the parser (#176): reads stream-json events
on stdin, prints a one-line-per-event progress view to stderr so the foreground
terminal is no longer blind during a `claude -p` call (ADR 0011), and reconstructs
the agent's final text into --raw-out.

The reconstruction is faithful: the stream's terminal `result` event carries a
`result` field equal to the exact text that text-mode `claude -p` prints to stdout
(the final assistant message, including its trailing ```json fence). Writing that to
--raw-out leaves extract_json.py / resolve_threads.py / create_reply.py reading the
same bytes they read before, so no parser changes (#176).

Exit-code discipline: the call sites pipe `run_with_timeout claude … | stream_format`
under `set -o pipefail`, so the pipeline surfaces claude's own exit status (142 on
the SIGALRM timeout backstop) only if this formatter exits 0. It therefore exits 0
even on a truncated stream (claude killed mid-run, no result event); --raw-out is
left empty in that case, and the call site's existing `[[ -s ]]` check handles it.
"""

import argparse
import contextlib
import json
import os
import re
import stat
import sys
import time
import unicodedata
from pathlib import Path

TEXT_LIMIT = 80
MIN_TEXT_COLUMNS = 20
_SGR = re.compile(r"\x1b\[[0-9;]*m")


class ToolUsage:
    """Count repeat requests within one attempt without writing arguments to disk."""

    def __init__(self):
        self.counts = dict.fromkeys(
            ("read", "search", "shell", "other", "repeat", "reread", "context"), 0
        )
        self.requests: set[int] = set()
        self.paths: set[int] = set()

    def record(self, name, args):
        if name in ("Read", "view_file", "read_file"):
            kind = "read"
        elif name in ("Grep", "Glob", "grep_search", "find_by_name", "list_dir"):
            kind = "search"
        elif name in ("Bash", "run_command", "command_execution"):
            kind = "shell"
        else:
            kind = "other"
        self.counts[kind] += 1
        if not isinstance(name, str) or not name or not isinstance(args, dict) or not args:
            return
        request = hash((name, json.dumps(args, sort_keys=True)))
        self.counts["repeat"] += request in self.requests
        self.requests.add(request)
        if kind == "read":
            for key in ("file_path", "path", "Path", "AbsolutePath"):
                path = args.get(key)
                if isinstance(path, str) and path:
                    identity = hash(path)
                    self.counts["reread"] += identity in self.paths
                    self.paths.add(identity)
                    self.counts["context"] += Path(path).name == ".pr-review-context.json"
                    break


def write_usage(
    path: Path | None,
    usage: list[dict],
    tools: dict[str, int],
    *,
    turns: list[dict] | None = None,
    elapsed_ms: int | None = None,
) -> None:
    """Write only counters already extracted from a harness event."""
    if path is None:
        return
    total = sum(tools.get(kind, 0) for kind in ("read", "search", "shell", "other"))
    payload: dict[str, object] = {"usage": usage, "tool_calls": total, "tools": tools}
    if type(elapsed_ms) is int and elapsed_ms >= 0:
        payload["elapsed_ms"] = elapsed_ms
    if turns is not None:
        payload["turns"] = turns
    data = json.dumps(payload).encode()
    flags = os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    with contextlib.suppress(OSError):
        fd = os.open(path, flags, 0o600)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                os.write(fd, data)
        finally:
            os.close(fd)


def usage_fields(source: dict, mapping: dict[str, str]) -> dict:
    return {
        target: value
        for field, target in mapping.items()
        if isinstance((value := source.get(field)), int) and not isinstance(value, bool)
    }


def text_columns(prefix: str) -> int | None:
    """The columns stderr's terminal has left after `prefix`, read now so a resize
    applies from the next line, or None when stderr is not a terminal."""
    try:
        columns = os.get_terminal_size(sys.stderr.fileno()).columns
    except (OSError, ValueError):
        return None
    if columns <= 0:
        return None
    return max(columns - display_width(_SGR.sub("", prefix)), MIN_TEXT_COLUMNS)


def display_width(text: str) -> int:
    """Terminal columns `text` fills: two for a wide character (CJK, emoji), one otherwise."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _cut(text: str, limit: int, *, left: bool = False) -> str:
    """`text` cut with an ellipsis to `limit` columns, from the left when `left`."""
    if display_width(text) <= limit:
        return text
    kept: list[str] = []
    used = 1
    for c in reversed(text) if left else text:
        used += display_width(c)
        if used > limit:
            break
        kept.append(c)
    return "…" + "".join(reversed(kept)) if left else "".join(kept) + "…"


def truncate(text: str, limit: int = TEXT_LIMIT) -> str:
    """Flatten to one line and cap its width, so a long command can't wrap the view."""
    return _cut(" ".join(text.split()), limit)


def _truncate_left(text: str, limit: int = TEXT_LIMIT) -> str:
    """Cap a path from the left, so the file name at its end stays visible."""
    return _cut(text, limit, left=True)


def clone_roots() -> tuple[str, ...]:
    """Every spelling of the agent's working directory (the per-PR clone), longest first.

    The agent reports resolved paths (/private/var/… on macOS) while the shell's
    PWD keeps the symlinked one (/var/…), so both are stripped."""
    cwd = os.getcwd()
    roots = {cwd, os.path.realpath(cwd)}
    pwd = os.environ.get("PWD")
    if pwd and os.path.realpath(pwd) == os.path.realpath(cwd):
        roots.add(pwd)
    return tuple(sorted(roots, key=len, reverse=True))


def relative(text: str, roots: tuple[str, ...]) -> str:
    """`text` with each clone root that starts a path made relative: `<root>/x` reads
    `x` and a bare `<root>` reads `.`, while `<root>-other/x` is another path and stays."""
    for root in roots:
        pattern = r"(?<![\w.~/-])" + re.escape(root) + r"(?:(/)|(?=[\s'\"`:;,)\]]|$))"
        text = re.sub(pattern, lambda m: "" if m.group(1) else ".", text)
    return text


def describe_tool(
    name: str, arg: str, roots: tuple[str, ...], *, path: bool = False, width: int | None = None
) -> str:
    """`Read daemon/lib.sh`: a tool name and its argument on one line, a path capped
    from the left so its file name stays visible. `width` is the columns the line
    may fill (None off a terminal, where the argument is capped at TEXT_LIMIT)."""
    arg = " ".join(relative(arg, roots).split())
    limit = TEXT_LIMIT if width is None else max(width - display_width(name) - 1, 2)
    return f"{name} {(_truncate_left if path else truncate)(arg, limit)}"


def prose(text: str, roots: tuple[str, ...], width: int | None = None) -> str | None:
    """The agent's prose on one line, its own line breaks kept as separators."""
    text = " · ".join(part.strip() for part in text.splitlines() if part.strip())
    return truncate(relative(text, roots), width or TEXT_LIMIT) if text else None


def _summarize_tool(block: dict, roots: tuple[str, ...] = (), width: int | None = None) -> str:
    """`Read daemon/lib.sh` / `Bash gh pr diff …`: tool name plus its most telling arg.

    The informative key differs per tool, so take the first one present rather than
    branching on the tool name (which would need a case per tool we ever see)."""
    name = block.get("name", "tool")
    inp = block.get("input", {})
    for key in ("file_path", "command", "pattern", "path", "url", "subagent_type", "prompt"):
        if key in inp:
            return describe_tool(
                name, str(inp[key]), roots, path=key in ("file_path", "path"), width=width
            )
    return name


def render_event(event: dict, roots: tuple[str, ...] = (), width: int | None = None) -> str | None:
    """Map one assistant event to progress lines for stderr, or None to skip it.

    A returned string may hold several lines joined by "\\n" when one event carries
    multiple content blocks. A `result` event renders nothing here: one call can
    emit several, so run() prints one closing line after the stream ends, and
    none when the stream held no result (a timeout or a crash), where the
    caller's own exit line speaks for the call.
    """
    if event.get("type") != "assistant":
        return None
    lines: list[str] = []
    for block in event.get("message", {}).get("content", []):
        btype = block.get("type")
        if btype == "tool_use":
            lines.append(f"→ {_summarize_tool(block, roots, width and width - 2)}")
        elif btype == "text":
            text = prose(block.get("text", ""), roots, width)
            if text:
                lines.append(text)
    return "\n".join(lines) if lines else None


def closing_line(
    turns: int | None, seconds: float, cost: float | None, tokens: int | None = None
) -> str:
    """The one line that closes a call, naming only what the CLI reported."""
    parts = ["done"]
    if turns is not None:
        parts.append(f"{turns} turn" + ("" if turns == 1 else "s"))
    parts.append(f"{seconds:.0f}s")
    if tokens is not None:
        parts.append(f"{tokens:,} tokens")
    if cost is not None:
        parts.append(f"${cost:.3f}")
    return " · ".join(parts)


def emit(text: str, prefix: str, width: int | None = None) -> None:
    for line in text.split("\n"):
        if width is not None:
            line = _cut(line, width)
        print(f"{prefix}{line}", file=sys.stderr, flush=True)


def run(
    stream,
    raw_out: Path,
    prefix: str = "[pr-review-agent] ",
    cost_out: Path | None = None,
    clock=time.monotonic,
    *,
    usage_out: Path | None = None,
) -> int:
    raw_out.write_text("")
    start = clock()
    roots = clone_roots()
    saw_result = False
    turns: int | None = None
    last_cost: float | None = None
    tools = ToolUsage()
    model_usage: dict = {}
    turn_list: list[dict] = []
    turn_index_by_id: dict[str, int] = {}
    turn_start_by_id: dict[str, float] = {}
    turn_start = start
    for line in stream:
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            # stream-json should emit only ndjson; ignore stray lines defensively
            # rather than corrupting the progress view or the raw reconstruction.
            continue
        if event.get("type") == "result":
            # A session that waits on subagents emits a result per segment, with
            # that segment's num_turns, a duration_ms that leaves out the wait,
            # and the session's total_cost_usd so far, so turns add up, cost
            # takes the last, and duration is the wall clock.
            saw_result = True
            if isinstance(event.get("num_turns"), int):
                turns = (turns or 0) + event["num_turns"]
            if isinstance(event.get("total_cost_usd"), (int, float)):
                last_cost = event["total_cost_usd"]
            if isinstance(event.get("modelUsage"), dict):
                model_usage = event["modelUsage"]
            result_text = event.get("result")
            if isinstance(result_text, str):
                raw_out.write_text(result_text)
            if cost_out is not None:
                cost = event.get("total_cost_usd")
                if isinstance(cost, (int, float)):
                    cost_out.write_text(str(cost))
                # Use modelUsage: usage counts only the top-level conversation, and agent
                # work may happen in subagents. Exclude ceilings such as maxOutputTokens.
                tokens = 0
                for per_model in (event.get("modelUsage") or {}).values():
                    if not isinstance(per_model, dict):
                        continue
                    for field in (
                        "inputTokens",
                        "outputTokens",
                        "cacheReadInputTokens",
                        "cacheCreationInputTokens",
                    ):
                        value = per_model.get(field)
                        if isinstance(value, (int, float)):
                            tokens += value
                cost_out.with_suffix(".tokens").write_text(str(int(tokens)))
        if event.get("type") == "assistant":
            message = event.get("message") or {}
            msg_tools = 0
            for block in message.get("content", []):
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tools.record(block.get("name"), block.get("input"))
                    msg_tools += 1
            msg_usage = message.get("usage")
            if isinstance(msg_usage, dict):
                turn_counters = usage_fields(
                    msg_usage,
                    {
                        "input_tokens": "input_tokens",
                        "output_tokens": "output_tokens",
                        "cache_read_input_tokens": "cache_read_input_tokens",
                        "cache_creation_input_tokens": "cache_creation_input_tokens",
                    },
                )
                if turn_counters:
                    now = clock()
                    msg_id = message.get("id")
                    if isinstance(msg_id, str) and msg_id in turn_index_by_id:
                        idx = turn_index_by_id[msg_id]
                        turn_entry = turn_list[idx]
                        turn_entry.update(turn_counters)
                        turn_entry["tool_calls"] = turn_entry.get("tool_calls", 0) + msg_tools
                        origin = turn_start_by_id.get(msg_id, turn_start)
                        turn_entry["elapsed_ms"] = max(
                            turn_entry.get("elapsed_ms", 0),
                            max(0, int(round((now - origin) * 1000))),
                        )
                        turn_start = now
                    else:
                        turn_entry = {
                            "turn": len(turn_list) + 1,
                            "elapsed_ms": max(0, int(round((now - turn_start) * 1000))),
                            "tool_calls": msg_tools,
                            **turn_counters,
                        }
                        msg_model = message.get("model")
                        if isinstance(msg_model, str) and msg_model:
                            turn_entry["model"] = msg_model
                        if isinstance(msg_id, str) and msg_id:
                            turn_index_by_id[msg_id] = len(turn_list)
                            turn_start_by_id[msg_id] = turn_start
                        turn_list.append(turn_entry)
                        turn_start = now
        width = text_columns(prefix)
        rendered = render_event(event, roots, width)
        if rendered is not None:
            emit(rendered, prefix, width)
    if saw_result:
        elapsed = clock() - start
        if usage_out is not None:
            usage = []
            for model, fields in model_usage.items():
                if not isinstance(fields, dict):
                    continue
                counters = usage_fields(
                    fields,
                    {
                        "inputTokens": "input_tokens",
                        "outputTokens": "output_tokens",
                        "cacheReadInputTokens": "cache_read_input_tokens",
                        "cacheCreationInputTokens": "cache_creation_input_tokens",
                    },
                )
                usage.append({"model": model, **counters})
            write_usage(
                usage_out,
                usage,
                tools.counts,
                turns=turn_list or None,
                elapsed_ms=max(0, int(round(elapsed * 1000))),
            )
        emit(closing_line(turns, elapsed, last_cost), prefix, text_columns(prefix))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--raw-out",
        type=Path,
        required=True,
        help="path to write the reconstructed agent stdout (the parser's input)",
    )
    parser.add_argument("--usage-out", type=Path)
    parser.add_argument(
        "--prefix",
        default="[pr-review-agent] ",
        help="text to start each progress line with (run_agent passes the PR and phase)",
    )
    parser.add_argument(
        "--cost-out",
        type=Path,
        help="path to write this call's total_cost_usd, for the caller to sum across lenses",
    )
    args = parser.parse_args()
    return run(
        sys.stdin,
        args.raw_out,
        prefix=args.prefix,
        cost_out=args.cost_out,
        usage_out=args.usage_out,
    )


if __name__ == "__main__":
    sys.exit(main())
