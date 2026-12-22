"""Replay one bounded review tool session against local commits without calling a model."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "daemon"))
from review_tools import ReviewTools  # noqa: E402

MAX_REQUEST_BYTES = 4096


def emit(**fields):
    print(json.dumps(fields, ensure_ascii=True), flush=True)


def replay(tools, stream, max_calls, max_bytes):
    calls = used = 0
    reason = None
    while line := stream.readline(MAX_REQUEST_BYTES + 1):
        if calls == max_calls or used == max_bytes:
            reason = "call_limit" if calls == max_calls else "byte_limit"
            break
        if len(line) > MAX_REQUEST_BYTES:
            reason = "request_too_large"
            break
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError
            name = request.pop("tool")
            if not isinstance(name, str):
                raise ValueError
            calls += 1
            result = tools.run(name, **request)
        except (KeyError, TypeError, ValueError, RecursionError):
            reason = "invalid_request"
            break
        except (OSError, subprocess.SubprocessError):
            reason = "source_unavailable"
            break

        text = result.pop("text")
        raw = text.encode("utf-8")
        available = max_bytes - used
        if len(raw) > available:
            text = raw[:available].decode("utf-8", "ignore")
            raw = text.encode("utf-8")
            reason = "byte_limit"
        used += len(raw)
        truncated = result["truncated"] or reason == "byte_limit"
        result["truncated"] = truncated
        if "incomplete" in result:
            result["incomplete"] = truncated
        emit(tool=name, text=text, text_bytes=len(raw), **result)
        if reason == "byte_limit":
            break
        if truncated:
            reason = "truncated"

    if not calls and not reason:
        reason = "empty_session"
    emit(calls=calls, text_bytes=used, incomplete=bool(reason), reason=reason)
    return int(bool(reason))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True, help="Full base commit ID")
    parser.add_argument("--head", required=True, help="Full head commit ID")
    parser.add_argument("--max-calls", type=int, default=8)
    parser.add_argument("--max-bytes", type=int, default=16 * 1024, help="Total UTF-8 text bytes")
    args = parser.parse_args()
    if min(args.max_calls, args.max_bytes) < 1:
        parser.error("both limits must be positive")
    try:
        tools = ReviewTools(args.repo, args.base, args.head)
    except (ValueError, OSError, subprocess.SubprocessError):
        parser.error("cannot open the pinned revisions in the local repository")
    return replay(tools, sys.stdin.buffer, args.max_calls, args.max_bytes)


if __name__ == "__main__":
    sys.exit(main())
