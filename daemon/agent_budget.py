#!/usr/bin/env python3
"""Stop a review role at its tool budget and preserve its latest valid checkpoint."""

import argparse
import json
import os
import selectors
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from threading import Thread
from typing import Any

from apply_edits import EditDecision, EditorPayload
from extract_json import ExtractError, parse_payload
from json_fence import json_fence_bodies
from pydantic import ValidationError
from verifier_prompt import CANDIDATE_HEADING

CAP_EXIT = 75
CODEX_TOOLS = {
    "command_execution",
    "file_change",
    "mcp_tool_call",
    "dynamic_tool_call",
    "web_search",
}


class Transcript:
    def __init__(self, harness: str) -> None:
        self.harness = harness
        self.tools = 0
        self.seen: set[str | int] = set()
        self.messages: list[str] = []
        self.agy_responses: dict[str | int, str] = {}

    def tool(self, key: str | int | None) -> None:
        if key is None or key not in self.seen:
            self.tools += 1
        if key is not None:
            self.seen.add(key)

    def message(self, text: Any) -> None:
        if isinstance(text, str):
            self.messages.append(text)

    def observe(self, event: dict[str, Any]) -> None:
        if self.harness == "codex" and event.get("type") == "item.completed":
            item = event.get("item") or {}
            if item.get("type") in CODEX_TOOLS:
                self.tool(item.get("id"))
            elif item.get("type") == "agent_message":
                self.message(item.get("text"))
        elif self.harness == "agy" and event.get("event") == "step_update":
            step = event.get("step_update") or {}
            key = step.get("step_index")
            if step.get("step_type") == "tool" and step.get("state") in ("DONE", "ERROR"):
                self.tool(key)
            elif step.get("step_type") == "agent_response":
                delta = step.get("text_delta")
                if isinstance(delta, str):
                    if key is None:
                        self.message(delta)
                    else:
                        self.agy_responses[key] = self.agy_responses.get(key, "") + delta
        elif self.harness == "claude" and event.get("type") == "assistant":
            for block in (event.get("message") or {}).get("content", []):
                if block.get("type") == "text":
                    self.message(block.get("text"))
        elif self.harness == "claude" and event.get("type") == "user":
            for block in (event.get("message") or {}).get("content", []):
                if block.get("type") == "tool_result":
                    self.tool(block.get("tool_use_id"))

    def checkpoints(self) -> list[str]:
        return [
            checkpoint
            for message in [*self.messages, *self.agy_responses.values()]
            for checkpoint in json_fence_bodies(message)
        ]


def fenced(data: object) -> str:
    return f"```json\n{json.dumps(data)}\n```\n"


def finder_checkpoint(checkpoints: list[str], note: str) -> str | None:
    for raw in reversed(checkpoints):
        try:
            payload = parse_payload(f"```json\n{raw}\n```", validate_style=False)
        except ExtractError:
            continue
        payload.summary = f"{payload.summary}\n\n{note}".strip()
        return fenced(payload.model_dump())
    return None


def verifier_checkpoint(checkpoints: list[str], prompt: str, note: str) -> str:
    _, marker, data = prompt.partition(CANDIDATE_HEADING)
    if not marker:
        raise ValueError("missing Verifier candidate findings")
    batch, _ = json.JSONDecoder().raw_decode(data)
    indices = {candidate["index"] for candidate in batch["comments"]}
    decisions: dict[int, EditDecision] = {}
    summary = ""
    for raw in checkpoints:
        try:
            payload = EditorPayload.model_validate_json(raw)
        except ValidationError:
            continue
        covered = [d.index for d in payload.decisions]
        if len(set(covered)) == len(covered) and indices.issuperset(covered):
            decisions.update((decision.index, decision) for decision in payload.decisions)
            summary = payload.summary if set(covered) == indices else ""

    merged: set[int] = set()
    for decision in decisions.values():
        if decision.action == "keep":
            targets = {
                i
                for i in decision.merge_indices
                if i in decisions and decisions[i].action == "drop" and i not in merged
            }
            decision.merge_indices = sorted(targets)
            merged.update(targets)

    return fenced(
        {
            "summary": f"{summary}\n\n{note}" if summary else note,
            "decisions": [
                decisions.get(i, EditDecision(index=i, action="drop")).model_dump()
                for i in sorted(indices)
            ],
        }
    )


def stop(process: subprocess.Popen[bytes]) -> None:
    subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; victims="$(process_tree "$2")"; '
            '[[ -z "$victims" ]] || kill_with_groups $victims',
            "_",
            str(Path(__file__).with_name("lib-timeout.sh")),
            str(process.pid),
        ],
        check=False,
    )


def stream(process: subprocess.Popen[bytes]) -> Iterator[bytes]:
    assert process.stdout is not None
    fd = process.stdout.fileno()
    os.set_blocking(fd, False)
    exited, signal_exit = socket.socketpair()

    def notify_exit() -> None:
        with signal_exit:
            process.wait()
            with suppress(BrokenPipeError):
                signal_exit.sendall(b"\0")

    Thread(target=notify_exit, daemon=True).start()
    pending = b""
    with exited, selectors.DefaultSelector() as selector:
        selector.register(exited, selectors.EVENT_READ)
        selector.register(fd, selectors.EVENT_READ)
        while True:
            ready = selector.select()
            chunk = None
            with suppress(BlockingIOError):
                while chunk := os.read(fd, 65536):
                    *lines, pending = (pending + chunk).split(b"\n")
                    for line in lines:
                        yield line + b"\n"
            # Stop at the end of available data if a descendant still holds stdout.
            if chunk == b"" or any(key.fileobj is exited for key, _ in ready):
                break
        if pending:
            yield pending


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", choices=("claude", "codex", "agy"), required=True)
    parser.add_argument("--limit", type=int, required=True)
    parser.add_argument("--role", required=True)
    parser.add_argument("--prompt", type=Path, required=True)
    parser.add_argument("--recovery", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    transcript = Transcript(args.harness)
    with subprocess.Popen(args.command[1:], stdout=subprocess.PIPE) as proc:
        for line in stream(proc):
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(event, dict):
                continue
            transcript.observe(event)
            if transcript.tools >= args.limit:
                stop(proc)
                note = f"{args.role} reached its tool budget; review coverage is incomplete."
                checkpoints = transcript.checkpoints()
                payload = (
                    verifier_checkpoint(checkpoints, args.prompt.read_text(), note)
                    if args.role.endswith("-verifier")
                    else finder_checkpoint(checkpoints, note)
                )
                if payload is None:
                    print(f"{note} No valid checkpoint was recovered.", file=sys.stderr)
                else:
                    args.recovery.write_text(payload)
                return CAP_EXIT
        rc = proc.wait()
        return rc if rc >= 0 else 128 - rc


if __name__ == "__main__":
    sys.exit(main())
