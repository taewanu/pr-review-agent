"""Best-effort, opt-in progress feed for the terminal UI; never carries agent output."""

from __future__ import annotations

import argparse
import json
import math
import os
import time
from contextlib import suppress
from pathlib import Path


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
    parser.add_argument("--code-finder-models", type=int)
    parser.add_argument("--risky", choices=("true", "false"))
    parser.add_argument("--security", choices=("true", "false"))
    args = vars(parser.parse_args())
    raw, detail = args.pop("raw"), args.pop("detail")
    risky, security = args.pop("risky"), args.pop("security")
    code_finder_models = args.pop("code_finder_models")
    event = {key: value for key, value in args.items() if value is not None}
    if raw:
        event["id"] = Path(raw).name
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
        if code_finder_models is not None:
            event["route"]["code_finder_models"] = code_finder_models
    emit(os.environ["PRA_UI_EVENTS"], event)


if __name__ == "__main__":
    with suppress(OSError, ValueError, KeyError):
        main()
