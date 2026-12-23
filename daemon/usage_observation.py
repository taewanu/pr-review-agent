#!/usr/bin/env python3
"""Append prompt-free agent usage observations to the local state ledger."""

import argparse
import json
import os
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cost_attribution import nonneg_int, sanitize_inputs, sanitize_turns  # noqa: E402


def append_observation(
    ledger: Path,
    sidecar: Path,
    *,
    harness: str,
    model: str,
    role: str,
    pr: str,
    sha: str,
    dry_run: bool = False,
) -> None:
    if not sidecar.is_file() or sidecar.is_symlink():
        return
    raw = json.loads(sidecar.read_text())
    if not isinstance(raw, dict):
        return
    usage = []
    for entry in raw.get("usage", []):
        if not isinstance(entry, dict):
            continue
        clean = {
            key: value
            for key in (
                "input_tokens",
                "output_tokens",
                "cache_read_input_tokens",
                "cache_creation_input_tokens",
                "cache_write_input_tokens",
                "thinking_tokens",
                "total_tokens",
            )
            if isinstance((value := entry.get(key)), int) and value >= 0
        }
        if isinstance(entry.get("model"), str):
            clean["model"] = entry["model"]
        usage.append(clean)
    observation = {
        "version": 1,
        "ts": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "pr": pr,
        "sha": sha,
        "role": role,
        "harness": harness,
        "model": model,
        "dry_run": dry_run,
        "usage": usage,
        "tool_calls": raw.get("tool_calls", 0) if isinstance(raw.get("tool_calls", 0), int) else 0,
    }
    tools = raw.get("tools")
    if isinstance(tools, dict):
        observation["tools"] = {
            key: value
            for key in ("read", "search", "shell", "other", "repeat", "reread", "context")
            if type(value := tools.get(key)) is int and 0 <= value <= observation["tool_calls"]
        }
    elapsed_ms = nonneg_int(raw.get("elapsed_ms"))
    if elapsed_ms is not None:
        observation["elapsed_ms"] = elapsed_ms
    turns = sanitize_turns(raw.get("turns"))
    if turns:
        observation["turns"] = turns
    inputs = sanitize_inputs(raw.get("inputs"))
    if inputs:
        observation["inputs"] = inputs
    data = (json.dumps(observation, separators=(",", ":"), sort_keys=True) + "\n").encode()
    if ledger.exists() and not ledger.is_file():
        return
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(ledger, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return
        os.write(fd, data)
    finally:
        os.close(fd)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("sidecar", type=Path)
    parser.add_argument("--harness", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--role", required=True)
    parser.add_argument("--pr", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    append_observation(
        args.ledger,
        args.sidecar,
        harness=args.harness,
        model=args.model,
        role=args.role,
        pr=args.pr,
        sha=args.sha,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
