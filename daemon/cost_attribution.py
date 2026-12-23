#!/usr/bin/env python3
"""Prompt-free per-role, per-turn, and stage-timing cost attribution."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

USAGE_TOKEN_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "cache_write_input_tokens",
    "thinking_tokens",
    "total_tokens",
)
INPUT_BYTE_KEYS = (
    "instructions_bytes",
    "prompt_bytes",
    "mcp_schema_bytes",
    "mcp_tool_count",
)
PREP_STAGES = (
    "preflight",
    "metadata",
    "checkout",
    "diff",
    "route",
    "risk_check",
    "intent_prep",
    "guidance",
    "context_map",
    "static_hints",
    "prompt_build",
)
EXECUTION_STAGES = (
    "find",
    "merge",
    "reflection",
    "verify",
    "anchor",
    "publish",
)

MCP_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

# Exact MCP tools/list schemas matching daemon/review_mcp.py.
MCP_TOOL_SPECS: dict[str, dict[str, object]] = {
    "file_read": {
        "name": "file_read",
        "description": (
            "Read a short line range at HEAD. Set start and end. Truncation fails the review."
        ),
        "inputSchema": {
            "properties": {
                "path": {"title": "Path", "type": "string"},
                "start": {"default": 1, "title": "Start", "type": "integer"},
                "end": {
                    "anyOf": [{"type": "integer"}, {"type": "null"}],
                    "default": None,
                    "title": "End",
                },
            },
            "required": ["path"],
            "title": "file_readArguments",
            "type": "object",
        },
        "annotations": MCP_ANNOTATIONS,
    },
    "file_find": {
        "name": "file_find",
        "description": "Find paths by a nonempty literal substring. Use code_search for symbols.",
        "inputSchema": {
            "properties": {"query": {"title": "Query", "type": "string"}},
            "required": ["query"],
            "title": "file_findArguments",
            "type": "object",
        },
        "annotations": MCP_ANNOTATIONS,
    },
    "code_search": {
        "name": "code_search",
        "description": (
            "Find a literal at HEAD. Long results list matching locations without line text."
        ),
        "inputSchema": {
            "properties": {"query": {"title": "Query", "type": "string"}},
            "required": ["query"],
            "title": "code_searchArguments",
            "type": "object",
        },
        "annotations": MCP_ANNOTATIONS,
    },
    "caller_locations": {
        "name": "caller_locations",
        "description": (
            "Read one page of precomputed caller locations. Follow the returned page marker."
        ),
        "inputSchema": {
            "properties": {"page": {"default": 1, "title": "Page", "type": "integer"}},
            "title": "caller_locationsArguments",
            "type": "object",
        },
        "annotations": MCP_ANNOTATIONS,
    },
    "review_patch": {
        "name": "review_patch",
        "description": "Read the complete numbered patch for this review.",
        "inputSchema": {
            "properties": {},
            "title": "review_patchArguments",
            "type": "object",
        },
        "annotations": MCP_ANNOTATIONS,
    },
    "file_read_diff": {
        "name": "file_read_diff",
        "description": "Read a file's diff between the reviewed base and head commits.",
        "inputSchema": {
            "properties": {"path": {"title": "Path", "type": "string"}},
            "required": ["path"],
            "title": "file_read_diffArguments",
            "type": "object",
        },
        "annotations": MCP_ANNOTATIONS,
    },
}

PATCH_MODE_TOOLS: dict[str, tuple[str, ...]] = {
    "inline": ("file_read", "file_find", "code_search"),
    "lookup": ("file_read", "file_find", "code_search", "review_patch"),
    "per-file": ("file_read", "file_find", "code_search", "file_read_diff"),
}

_REVIEW_USAGE_SIDECAR = re.compile(
    r"\.pr-review-raw(?:-(code-[0-9]+|intent|security|risk-check))?\.txt\.usage\.json"
)
_EDITOR_USAGE_SIDECAR = re.compile(r"\.pr-review-edit-raw-([0-9]+)\.txt\.usage\.json")
_JUDGE_USAGE_SIDECAR = re.compile(r"\.pr-review-judge-([0-9]+)\.txt\.usage\.json")


def nonneg_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def mcp_schema_stats(patch_mode: str | None, *, include_callers: bool = False) -> dict[str, int]:
    """Return tool count and serialized UTF-8 schema bytes for the bounded MCP toolset."""
    if not patch_mode or patch_mode not in PATCH_MODE_TOOLS:
        return {"mcp_tool_count": 0, "mcp_schema_bytes": 0}
    names = list(PATCH_MODE_TOOLS[patch_mode])
    if include_callers:
        names.append("caller_locations")
    schemas = [MCP_TOOL_SPECS[name] for name in names]
    encoded = json.dumps(schemas, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return {"mcp_tool_count": len(schemas), "mcp_schema_bytes": len(encoded)}


def sanitize_inputs(raw_inputs: object) -> dict[str, int]:
    if not isinstance(raw_inputs, dict):
        return {}
    clean: dict[str, int] = {}
    for key in INPUT_BYTE_KEYS:
        value = nonneg_int(raw_inputs.get(key))
        if value is not None:
            clean[key] = value
    return clean


def sanitize_turns(raw_turns: object) -> list[dict[str, object]]:
    if not isinstance(raw_turns, list):
        return []
    cleaned: list[dict[str, object]] = []
    for index, entry in enumerate(raw_turns, start=1):
        if not isinstance(entry, dict):
            continue
        turn_num = nonneg_int(entry.get("turn"))
        item: dict[str, object] = {"turn": turn_num if turn_num and turn_num > 0 else index}
        for key in ("elapsed_ms", "tool_calls", *USAGE_TOKEN_KEYS):
            value = nonneg_int(entry.get(key))
            if value is not None:
                item[key] = value
        model = entry.get("model")
        if isinstance(model, str) and model and model.isprintable():
            item["model"] = model
        cleaned.append(item)
    return cleaned


def safe_file_bytes(path: Path | None) -> int:
    if path is None:
        return 0
    flags = os.O_RDONLY | os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError:
        return 0
    try:
        info = os.fstat(fd)
        return info.st_size if stat.S_ISREG(info.st_mode) else 0
    finally:
        os.close(fd)


def _read_regular_json(path: Path) -> dict[str, object] | None:
    flags = os.O_RDONLY | os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            data = json.loads(stream.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _write_regular_json(path: Path, payload: dict[str, object]) -> bool:
    data = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    flags = os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        os.write(fd, data)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def attach_role_inputs(
    usage_path: Path,
    *,
    role: str,
    harness: str,
    model: str,
    instructions_path: Path | None = None,
    prompt_path: Path | None = None,
    mcp_patch_mode: str | None = None,
    include_callers: bool = False,
) -> bool:
    """Merge prompt-free role metadata and input byte counts into a usage sidecar."""
    raw = _read_regular_json(usage_path)
    if raw is None:
        return False
    mcp_stats = mcp_schema_stats(mcp_patch_mode, include_callers=include_callers)
    raw["role"] = role
    raw["harness"] = harness
    raw["model"] = model
    raw["inputs"] = {
        "instructions_bytes": safe_file_bytes(instructions_path),
        "prompt_bytes": safe_file_bytes(prompt_path),
        **mcp_stats,
    }
    return _write_regular_json(usage_path, raw)


def _token_breakdown(counters: dict[str, object], harness: str) -> dict[str, int]:
    """Normalize token counters across harnesses without double-counting cache reads.

    Claude reports `input_tokens` excluding cache read/creation tokens.
    Codex and agy report `input_tokens` inclusive of cached input tokens.
    """
    raw_input = nonneg_int(counters.get("input_tokens")) or 0
    output = nonneg_int(counters.get("output_tokens")) or 0
    cache_read = nonneg_int(counters.get("cache_read_input_tokens")) or 0
    cache_creation = nonneg_int(counters.get("cache_creation_input_tokens")) or 0
    cache_write = nonneg_int(counters.get("cache_write_input_tokens")) or 0
    thinking = nonneg_int(counters.get("thinking_tokens")) or 0

    if harness == "claude":
        uncached_input = raw_input
        total_input = raw_input + cache_read + cache_creation
    else:
        total_input = raw_input
        uncached_input = max(0, raw_input - cache_read)

    total_tokens = total_input + output
    return {
        "input_tokens": total_input,
        "uncached_input_tokens": uncached_input,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_creation,
        "cache_write_input_tokens": cache_write,
        "output_tokens": output,
        "thinking_tokens": thinking,
        "total_tokens": total_tokens,
    }


def _aggregate_usage(entries: object, harness: str) -> dict[str, int]:
    totals = {
        "input_tokens": 0,
        "uncached_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "total_tokens": 0,
    }
    if not isinstance(entries, list):
        return totals
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        part = _token_breakdown(entry, harness)
        for key, value in part.items():
            totals[key] += value
    return totals


def _infer_role_from_name(filename: str) -> str | None:
    if match := _REVIEW_USAGE_SIDECAR.fullmatch(filename):
        return match[1] or "code"
    if match := _EDITOR_USAGE_SIDECAR.fullmatch(filename):
        return f"verifier-{match[1]}"
    if match := _JUDGE_USAGE_SIDECAR.fullmatch(filename):
        return f"judge-fix-{match[1]}"
    return None


def _role_sort_key(role: str) -> tuple[int, str, int]:
    order = {
        "risk-check": 0,
        "code": 1,
        "intent": 2,
        "security": 3,
    }
    if role in order:
        return (order[role], role, 0)
    if role.startswith("code-"):
        with contextlib.suppress(ValueError):
            return (1, "code", int(role[5:]))
    if role.startswith("verifier"):
        return (4, role, 0)
    if role.startswith("judge-fix"):
        return (5, role, 0)
    return (6, role, 0)


def discover_usage_records(*directories: Path) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    seen: set[Path] = set()
    for directory in directories:
        if not directory.is_dir():
            continue
        for sidecar in sorted(directory.glob(".pr-review-*.usage.json")):
            if sidecar.is_symlink():
                continue
            resolved = sidecar.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            data = _read_regular_json(sidecar)
            if data is None:
                continue
            if not isinstance(data.get("role"), str) or not data["role"]:
                inferred = _infer_role_from_name(sidecar.name)
                if inferred is None:
                    continue
                data["role"] = inferred
            records.append(data)
    records.sort(key=lambda item: _role_sort_key(str(item.get("role", ""))))
    return records


def load_timings(path: Path | None) -> dict[str, object] | None:
    if path is None:
        return None
    flags = os.O_RDONLY | os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw_lines = stream.read().decode("utf-8", errors="replace").splitlines()
    finally:
        if fd >= 0:
            os.close(fd)

    stages: dict[str, int] = {}
    review_total_ms: int | None = None
    for line in raw_lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        stage = entry.get("stage")
        elapsed = nonneg_int(entry.get("elapsed_ms"))
        if not isinstance(stage, str) or not re.fullmatch(r"[a-z0-9_]+", stage) or elapsed is None:
            continue
        if stage == "review_total":
            review_total_ms = elapsed
        else:
            stages[stage] = stages.get(stage, 0) + elapsed

    if not stages and review_total_ms is None:
        return None

    prep_ms = sum(stages.get(stage, 0) for stage in PREP_STAGES)
    prep_non_model_ms = sum(stages.get(stage, 0) for stage in PREP_STAGES if stage != "risk_check")
    execution_ms = sum(stages.get(stage, 0) for stage in EXECUTION_STAGES)
    total_wall_ms = review_total_ms if review_total_ms is not None else sum(stages.values())
    return {
        "prep_ms": prep_ms,
        "prep_non_model_ms": prep_non_model_ms,
        "execution_ms": execution_ms,
        "total_wall_ms": total_wall_ms,
        "stages": stages,
    }


def merge_timings(items: list[dict[str, object]]) -> dict[str, object] | None:
    """Sum timing summaries across multiple matching review runs."""
    valid = [item for item in items if isinstance(item, dict)]
    if not valid:
        return None
    stages: dict[str, int] = {}
    prep_ms = 0
    prep_non_model_ms = 0
    execution_ms = 0
    total_wall_ms = 0
    for item in valid:
        prep_ms += nonneg_int(item.get("prep_ms")) or 0
        prep_non_model_ms += nonneg_int(item.get("prep_non_model_ms")) or 0
        execution_ms += nonneg_int(item.get("execution_ms")) or 0
        total_wall_ms += nonneg_int(item.get("total_wall_ms")) or 0
        raw_stages = item.get("stages")
        if isinstance(raw_stages, dict):
            for name, ms in raw_stages.items():
                val = nonneg_int(ms)
                if isinstance(name, str) and val is not None:
                    stages[name] = stages.get(name, 0) + val
    return {
        "prep_ms": prep_ms,
        "prep_non_model_ms": prep_non_model_ms,
        "execution_ms": execution_ms,
        "total_wall_ms": total_wall_ms,
        "stages": stages,
    }


def summarize_role(record: dict[str, object]) -> dict[str, object]:
    role = record.get("role")
    role_name = role if isinstance(role, str) and role else "unknown"
    harness = record.get("harness")
    harness_name = harness if isinstance(harness, str) and harness else "unknown"
    model = record.get("model")
    model_name = model if isinstance(model, str) and model else "unknown"

    tokens = _aggregate_usage(record.get("usage"), harness_name)
    has_turns = isinstance(record.get("turns"), list)
    raw_turns = sanitize_turns(record.get("turns"))
    turns: list[dict[str, object]] = []
    for turn in raw_turns:
        turn_tokens = _token_breakdown(turn, harness_name)
        item: dict[str, object] = {
            "turn": turn["turn"],
            "elapsed_ms": turn.get("elapsed_ms"),
            "tool_calls": turn.get("tool_calls", 0),
            **turn_tokens,
        }
        if "model" in turn:
            item["model"] = turn["model"]
        turns.append(item)

    inputs_raw = sanitize_inputs(record.get("inputs"))
    inputs: dict[str, int] | None
    if inputs_raw:
        instr_bytes = inputs_raw.get("instructions_bytes", 0)
        prompt_bytes = inputs_raw.get("prompt_bytes", 0)
        mcp_bytes = inputs_raw.get("mcp_schema_bytes", 0)
        mcp_tools = inputs_raw.get("mcp_tool_count", 0)
        inputs = {
            "instructions_bytes": instr_bytes,
            "prompt_bytes": prompt_bytes,
            "mcp_schema_bytes": mcp_bytes,
            "mcp_tool_count": mcp_tools,
            "total_input_bytes": instr_bytes + prompt_bytes + mcp_bytes,
        }
    else:
        inputs = None

    elapsed_ms = nonneg_int(record.get("elapsed_ms"))
    tool_calls = nonneg_int(record.get("tool_calls")) or 0
    total_input = tokens["input_tokens"]
    cache_hit_ratio = (
        round(tokens["cache_read_input_tokens"] / total_input, 4) if total_input > 0 else None
    )
    turn_1_input = turns[0]["input_tokens"] if turns else None

    return {
        "role": role_name,
        "harness": harness_name,
        "model": model_name,
        "elapsed_ms": elapsed_ms,
        "tool_calls": tool_calls,
        "turn_count": len(turns) if has_turns else None,
        "turn_1_input_tokens": turn_1_input,
        "cache_hit_ratio": cache_hit_ratio,
        **tokens,
        "inputs": inputs,
        "turns": turns if has_turns else None,
    }


def build_report(
    records: list[dict[str, object]], timings: dict[str, object] | None = None
) -> dict[str, object]:
    roles = [summarize_role(record) for record in records]
    measured_turns = [role["turn_count"] for role in roles if role["turn_count"] is not None]
    measured_inputs = [role["inputs"] for role in roles if role["inputs"] is not None]
    measured_elapsed = [role["elapsed_ms"] for role in roles if role["elapsed_ms"] is not None]
    totals = {
        "roles": len(roles),
        "turns": sum(measured_turns) if measured_turns else None,
        "total_tokens": sum(role["total_tokens"] for role in roles),
        "input_tokens": sum(role["input_tokens"] for role in roles),
        "uncached_input_tokens": sum(role["uncached_input_tokens"] for role in roles),
        "cache_read_input_tokens": sum(role["cache_read_input_tokens"] for role in roles),
        "cache_creation_input_tokens": sum(role["cache_creation_input_tokens"] for role in roles),
        "cache_write_input_tokens": sum(role["cache_write_input_tokens"] for role in roles),
        "output_tokens": sum(role["output_tokens"] for role in roles),
        "thinking_tokens": sum(role["thinking_tokens"] for role in roles),
        "tool_calls": sum(role["tool_calls"] for role in roles),
        "sum_role_elapsed_ms": sum(measured_elapsed) if measured_elapsed else None,
        "instructions_bytes": (
            sum(inp["instructions_bytes"] for inp in measured_inputs) if measured_inputs else None
        ),
        "prompt_bytes": (
            sum(inp["prompt_bytes"] for inp in measured_inputs) if measured_inputs else None
        ),
        "mcp_schema_bytes": (
            sum(inp["mcp_schema_bytes"] for inp in measured_inputs) if measured_inputs else None
        ),
    }
    total_input = totals["input_tokens"]
    totals["cache_hit_ratio"] = (
        round(totals["cache_read_input_tokens"] / total_input, 4) if total_input > 0 else None
    )
    report: dict[str, object] = {
        "version": 1,
        "totals": totals,
        "roles": roles,
    }
    if timings is not None:
        report["timings"] = timings
    return report


def _fmt_ms(ms: int | None) -> str:
    if ms is None:
        return "n/a"
    if ms < 1000:
        return f"{ms}ms"
    return f"{ms / 1000:.2f}s"


def render_summary_line(report: dict[str, object]) -> str:
    totals = report["totals"]
    parts = [
        f"Cost attribution: {totals['total_tokens']:,} tokens "
        f"(uncached {totals['uncached_input_tokens']:,} · "
        f"cache_read {totals['cache_read_input_tokens']:,} · "
        f"out {totals['output_tokens']:,})"
    ]
    if totals["instructions_bytes"] is not None:
        input_bytes = (
            totals["instructions_bytes"] + totals["prompt_bytes"] + totals["mcp_schema_bytes"]
        )
        if input_bytes > 0:
            parts.append(
                f"inputs {input_bytes:,}B "
                f"(instr {totals['instructions_bytes']:,}B · "
                f"prompt {totals['prompt_bytes']:,}B · "
                f"mcp {totals['mcp_schema_bytes']:,}B)"
            )
    timings = report.get("timings")
    if isinstance(timings, dict):
        risk_ms = timings.get("stages", {}).get("risk_check", 0)
        prep_detail = f"non-model {_fmt_ms(timings['prep_non_model_ms'])}"
        if risk_ms:
            prep_detail += f" · risk-check {_fmt_ms(risk_ms)}"
        parts.append(f"prep {_fmt_ms(timings['prep_ms'])} ({prep_detail})")
        parts.append(f"wall {_fmt_ms(timings['total_wall_ms'])}")
    return " · ".join(parts)


def render_text(report: dict[str, object]) -> str:
    lines = [render_summary_line(report)]
    roles = report.get("roles") or []
    for role in roles:
        inputs = role["inputs"]
        floor = (
            f"t1_in={role['turn_1_input_tokens']:,}"
            if role["turn_1_input_tokens"] is not None
            else "t1_in=n/a"
        )
        turn_count_str = str(role["turn_count"]) if role["turn_count"] is not None else "n/a"
        bytes_str = (
            f"instr:{inputs['instructions_bytes']:,}/prompt:{inputs['prompt_bytes']:,}/"
            f"mcp:{inputs['mcp_schema_bytes']:,}({inputs['mcp_tool_count']})"
            if inputs is not None
            else "n/a"
        )
        cache_pct = (
            f" ({role['cache_hit_ratio'] * 100:.0f}%)"
            if role["cache_hit_ratio"] is not None
            else ""
        )
        lines.append(
            f"  {role['role']} [{role['harness']}:{role['model']}] "
            f"tokens={role['total_tokens']:,} "
            f"(in={role['input_tokens']:,} uncached={role['uncached_input_tokens']:,} "
            f"cache_read={role['cache_read_input_tokens']:,}{cache_pct} "
            f"out={role['output_tokens']:,}) "
            f"{floor} turns={turn_count_str} tools={role['tool_calls']} "
            f"wall={_fmt_ms(role['elapsed_ms'])} "
            f"bytes={bytes_str}"
        )
        for turn in role["turns"] or []:
            lines.append(
                f"    turn {turn['turn']}: "
                f"in={turn['input_tokens']:,} "
                f"(uncached={turn['uncached_input_tokens']:,} "
                f"cache_read={turn['cache_read_input_tokens']:,}) "
                f"out={turn['output_tokens']:,} "
                f"tools={turn['tool_calls']} "
                f"wall={_fmt_ms(turn['elapsed_ms'])}"
            )
    timings = report.get("timings")
    if isinstance(timings, dict) and timings.get("stages"):
        stage_parts = [f"{name}={_fmt_ms(ms)}" for name, ms in timings["stages"].items()]
        lines.append("  stages: " + " · ".join(stage_parts))
    return "\n".join(lines)


def append_timing_observation(
    ledger: Path,
    timings: dict[str, object] | None,
    *,
    pr: str,
    sha: str,
    dry_run: bool = False,
) -> bool:
    """Append prompt-free stage timing breakdown to the local state ledger."""
    if not timings or not pr:
        return False
    if ledger.exists() and (ledger.is_symlink() or not ledger.is_file()):
        return False
    ledger.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "version": 1,
        "ts": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "pr": pr,
        "sha": sha,
        "dry_run": dry_run,
        "timings": timings,
    }
    data = (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(ledger, flags, 0o600)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        os.write(fd, data)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    attach_p = sub.add_parser("attach-inputs")
    attach_p.add_argument("--usage", type=Path, required=True)
    attach_p.add_argument("--role", required=True)
    attach_p.add_argument("--harness", required=True)
    attach_p.add_argument("--model", required=True)
    attach_p.add_argument("--instructions", type=Path)
    attach_p.add_argument("--prompt", type=Path)
    attach_p.add_argument("--mcp-patch-mode")
    attach_p.add_argument("--mcp-callers", action="store_true")

    sum_p = sub.add_parser("summarize")
    sum_p.add_argument("directories", nargs="+", type=Path)
    sum_p.add_argument("--timings", type=Path)
    sum_p.add_argument("--timing-ledger", type=Path)
    sum_p.add_argument("--pr", default="")
    sum_p.add_argument("--sha", default="")
    sum_p.add_argument("--dry-run", action="store_true")
    sum_p.add_argument("--json-out", type=Path)
    sum_p.add_argument("--json", action="store_true", dest="as_json")
    sum_p.add_argument("--summary-line", action="store_true")

    args = parser.parse_args()
    if args.cmd == "attach-inputs":
        attach_role_inputs(
            args.usage,
            role=args.role,
            harness=args.harness,
            model=args.model,
            instructions_path=args.instructions,
            prompt_path=args.prompt,
            mcp_patch_mode=args.mcp_patch_mode,
            include_callers=args.mcp_callers,
        )
        return 0

    records = discover_usage_records(*args.directories)
    timings = load_timings(args.timings)
    if args.timing_ledger is not None and timings is not None and args.pr:
        append_timing_observation(
            args.timing_ledger,
            timings,
            pr=args.pr,
            sha=args.sha,
            dry_run=args.dry_run,
        )
    report = build_report(records, timings=timings)
    if args.json_out is not None:
        _write_regular_json(args.json_out, report)
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    elif args.summary_line:
        if report["roles"] or report.get("timings"):
            print(render_summary_line(report))
    elif report["roles"] or report.get("timings"):
        print(render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
