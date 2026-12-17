"""Identify account failures from CLI diagnostics, not agent or tool output."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def failed_events(harness: str, events: Path):
    for line in read(events).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if harness == "codex" and event.get("type") == "turn.failed":
            yield event.get("error")
        elif harness == "codex" and event.get("type") == "error":
            yield event
        elif harness == "agy" and event.get("event") == "result":
            result = event.get("result")
            if isinstance(result, dict) and result.get("status") != "SUCCESS":
                yield result.get("error")


def account_error(harness: str, raw: Path) -> str:
    stderr = read(Path(f"{raw}.stderr"))
    if harness == "claude":
        for text in (read(raw), stderr):
            for line in text.casefold().splitlines():
                if line.startswith("claude code can't use your claude subscription"):
                    return "Claude Code cannot use your Claude subscription. Check your billing."
                if line.startswith("credit balance is too low"):
                    return "Claude Code has insufficient account credit. Check your billing."
                if line.startswith(("invalid api key · please run /login", "please run /login")):
                    return "Claude Code is not authenticated. Run claude auth login."
    elif harness in ("codex", "agy"):
        diagnostics = [stderr, *failed_events(harness, Path(f"{raw}.events"))]
        for error in diagnostics:
            if isinstance(error, dict):
                status = error.get("status")
                error = error.get("message", "")
            else:
                status = None
            text = str(error).casefold()
            if harness == "codex" and (
                "unexpected status 401 unauthorized" in text
                or "your access token could not be refreshed" in text
                or text.strip() == "not logged in"
            ):
                return "Codex CLI could not authenticate. Run codex login."
            if harness == "agy" and (
                status == "UNAUTHENTICATED"
                or "request had invalid authentication credentials." in text
            ):
                return "Antigravity CLI (agy) could not authenticate. Run agy to sign in."
    return ""


if __name__ == "__main__":
    reason = account_error(sys.argv[1], Path(sys.argv[2]))
    if reason:
        print(reason)
