#!/usr/bin/env python3
"""The agy side of lib.sh's run_agent: renders `agy --output-format stream-json`
events as the activity lines stream_format.py prints for claude, and lands the
final response in the raw file, since agy writes it only to its event stream.

`format` follows the events file agy writes until agy's process is gone.
"""

import argparse
import json
import sys
import time
from pathlib import Path

from codex_exec import follow
from stream_format import (
    ToolUsage,
    clone_roots,
    closing_line,
    describe_tool,
    emit,
    text_columns,
    usage_fields,
    write_usage,
)


def render_event(event: dict, roots: tuple[str, ...] = (), width: int | None = None) -> str | None:
    """Map one event to a progress line, or None to skip it. Only finished tool
    steps render; the response streams as fragments and lands in the raw file."""
    step = event.get("step_update") or {}
    if step.get("step_type") != "tool" or step.get("state") not in ("DONE", "ERROR"):
        return None
    name = str(step.get("tool_name") or "tool")
    params = (step.get("tool_info") or {}).get("parameters") or {}
    arg = params.get("CommandLine")
    if arg is not None:
        name = "Shell"
    else:
        arg = next((v for v in params.values() if isinstance(v, str)), "")
    line = describe_tool(name, str(arg), roots, width=width and width - 2)
    return f"→ {line}" + (" · denied" if step.get("state") == "ERROR" else "")


def format_stream(
    lines,
    prefix: str,
    raw_out: Path,
    tokens_out: Path,
    clock=time.monotonic,
    *,
    stderr_out: Path | None = None,
    usage_out: Path | None = None,
    bounded_risk_check: bool = False,
) -> int:
    """Exits 1 when the run ends in any status but SUCCESS, so a failure surfaces
    even if agy exits 0; on a timeout there is no result and run_agent returns
    agy's own status."""
    start = clock()
    roots = clone_roots()
    result = None
    result_count = 0
    invalid_stream = False
    tool_activity = False
    tools = ToolUsage()
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            invalid_stream = True
            continue
        if not isinstance(event, dict):
            invalid_stream = True
            continue
        step = event.get("step_update") or {}
        if not isinstance(step, dict):
            invalid_stream = True
            continue
        if step.get("step_type") == "tool":
            tool_activity = True
        if event.get("event") == "result":
            result_count += 1
            result = event.get("result") or {}
            continue
        if step.get("step_type") == "tool" and step.get("state") in ("DONE", "ERROR"):
            tools.record(step.get("tool_name"), (step.get("tool_info") or {}).get("parameters"))
        width = text_columns(prefix)
        rendered = render_event(event, roots, width)
        if rendered is not None:
            emit(rendered, prefix, width)
    if result is None and not bounded_risk_check:
        return 0
    if not isinstance(result, dict):
        result = {}
        invalid_stream = True
    usage = result.get("usage") or {}
    if not isinstance(usage, dict):
        usage = {}
    counters = usage_fields(
        usage,
        {
            "input_tokens": "input_tokens",
            "output_tokens": "output_tokens",
            "thinking_tokens": "thinking_tokens",
            "cache_read_tokens": "cache_read_input_tokens",
            "cache_read_input_tokens": "cache_read_input_tokens",
            "cached_input_tokens": "cache_read_input_tokens",
            "cache_creation_input_tokens": "cache_creation_input_tokens",
            "total_tokens": "total_tokens",
        },
    )
    tool_calls = tools.counts
    elapsed = clock() - start
    elapsed_ms = max(0, int(round(elapsed * 1000)))
    total_tool_calls = sum(tool_calls.get(kind, 0) for kind in ("read", "search", "shell", "other"))
    turns = (
        [{"turn": 1, "elapsed_ms": elapsed_ms, "tool_calls": total_tool_calls, **counters}]
        if counters
        else None
    )
    write_usage(usage_out, [counters], tool_calls, turns=turns, elapsed_ms=elapsed_ms)
    tokens = counters.get("input_tokens", 0) + counters.get("output_tokens", 0)
    bounded_failure = bounded_risk_check and (
        invalid_stream
        or tool_activity
        or result_count != 1
        or (result.get("status") == "SUCCESS" and not isinstance(result.get("response"), str))
    )
    if (
        result.get("status") == "SUCCESS"
        or "input_tokens" in counters
        or "output_tokens" in counters
    ):
        tokens_out.write_text(str(tokens))
    if bounded_failure:
        diagnostic = "Bounded Risk Check incomplete: invalid result stream or tool activity"
        emit(diagnostic, prefix)
        if stderr_out is not None:
            with stderr_out.open("a") as stream:
                stream.write(f"\nagy result: {diagnostic}\n")
        return 1
    if result.get("status") != "SUCCESS":
        status = " ".join(str(result.get("status")).split())
        diagnostic = f"{status}: {' '.join(str(result.get('error', '')).split())}"
        emit(diagnostic, prefix)
        if stderr_out is not None:
            with stderr_out.open("a") as stream:
                stream.write(f"\nagy result: {diagnostic}\n")
        return 1
    raw_out.write_text(str(result.get("response") or ""))
    emit(closing_line(None, clock() - start, None, tokens), prefix, text_columns(prefix))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    fmt_p = sub.add_parser("format")
    fmt_p.add_argument("--events", type=Path, required=True)
    fmt_p.add_argument("--while-pid", type=int, required=True)
    fmt_p.add_argument("--prefix", default="[pr-review-agent] ")
    fmt_p.add_argument("--raw-out", type=Path, required=True)
    fmt_p.add_argument("--tokens-out", type=Path, required=True)
    fmt_p.add_argument("--stderr-out", type=Path)
    fmt_p.add_argument("--usage-out", type=Path)
    fmt_p.add_argument("--bounded-risk-check", action="store_true")
    args = parser.parse_args()
    return format_stream(
        follow(args.events, args.while_pid),
        args.prefix,
        args.raw_out,
        args.tokens_out,
        stderr_out=args.stderr_out,
        usage_out=args.usage_out,
        bounded_risk_check=args.bounded_risk_check,
    )


if __name__ == "__main__":
    sys.exit(main())
