"""Best-effort, opt-in progress feed for the terminal UI."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import time
import unicodedata
from contextlib import suppress
from pathlib import Path


def stderr_summary(path: str) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return ""
            offset = max(0, info.st_size - 8192)
            stream.seek(offset)
            text = stream.read(8192).decode(errors="replace")
            if offset:
                text = text.partition("\n")[2]
    except OSError:
        return ""
    text = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))", "", text)
    lines = [
        " ".join("".join(c for c in line if not unicodedata.category(c).startswith("C")).split())
        for line in text.splitlines()
    ]
    line = next(
        (line for line in reversed(lines) if re.search(r"\b(error|failed|timeout)\b", line, re.I)),
        next((line for line in reversed(lines) if line), ""),
    )
    line = re.sub(
        r"(?i)\b(bearer\s+|(?:authorization|api[-_ ]?key|token|password)\s*[:=]\s*).+",
        r"\1[redacted]",
        line,
    )
    return line if len(line) <= 200 else line[:199] + "…"


def emit(path: str, event: dict) -> None:
    # One append per record keeps concurrent Finder processes from interleaving bytes.
    data = (json.dumps({"version": 1, "time": time.time(), **event}) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("event")
    for key in ("review", "run", "name", "model", "harness", "message", "raw", "detail"):
        parser.add_argument(f"--{key}")
    parser.add_argument("--code", type=int)
    parser.add_argument("--risky", choices=("true", "false"))
    parser.add_argument("--security", choices=("true", "false"))
    args = vars(parser.parse_args())
    raw, detail = args.pop("raw"), args.pop("detail")
    risky, security = args.pop("risky"), args.pop("security")
    event = {key: value for key, value in args.items() if value is not None}
    if raw:
        event["id"] = Path(raw).name
        if (
            event["event"] == "agent-end"
            and event.get("code", 0) != 0
            and (error := stderr_summary(f"{raw}.stderr"))
        ):
            event["error"] = error
        for suffix, key in (("tokens", "tokens"), ("cost", "cost")):
            try:
                sidecar = Path(f"{raw}.{suffix}")
                if sidecar.is_symlink() or not sidecar.is_file() or sidecar.stat().st_size > 256:
                    continue
                value = float(sidecar.read_text())
                if math.isfinite(value) and value >= 0:
                    event[key] = value
            except (OSError, ValueError):
                pass
    if detail:
        route = json.loads(detail)
        event["route"] = {
            key: route[key]
            for key in (
                "pr_kind",
                "risky",
                "code_finder_models",
                "run_intent_finder",
                "run_security_finder",
            )
            if key in route
        }
        if risky is not None:
            event["route"]["risky"] = risky == "true"
        if security is not None:
            event["route"]["run_security_finder"] = security == "true"
    emit(os.environ["PRA_UI_EVENTS"], event)


if __name__ == "__main__":
    with suppress(OSError, ValueError, KeyError):
        main()
