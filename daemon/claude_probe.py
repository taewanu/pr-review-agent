"""Ask the installed Claude CLI to read a fixture using only a loopback Messages response."""

import json
import os
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread


def bash_message(command: str) -> bytes:
    """One streamed tool call. The command comes from the probe, never the HTTP request."""
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {
        "type": "message",
        "id": "msg_probe",
        "model": "haiku",
        "role": "assistant",
        "content": [],
        "stop_reason": None,
        "usage": usage,
    }
    tool = {"type": "tool_use", "id": "toolu_probe", "name": "Bash", "input": {}}
    delta = {"type": "input_json_delta", "partial_json": json.dumps({"command": command})}
    events = [
        ("message_start", {"message": message}),
        ("content_block_start", {"index": 0, "content_block": tool}),
        ("content_block_delta", {"index": 0, "delta": delta}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {"delta": {"stop_reason": "tool_use"}, "usage": usage}),
        ("message_stop", {}),
    ]
    return "".join(
        f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n" for name, data in events
    ).encode()


def run_command(command: str, settings: str, temp: Path) -> str:
    response = bash_message(command)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path.partition("?")[0] != "/v1/messages":
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 2_000_000:
                self.send_error(413)
                return
            self.rfile.read(size)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
        tempfile.TemporaryDirectory() as home,
    ):
        env = {
            "HOME": home,
            "PATH": os.environ["PATH"],
            "CLAUDE_CONFIG_DIR": home,
            "CLAUDE_CODE_TMPDIR": str(temp),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
            "ANTHROPIC_API_KEY": "local-probe-only",
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "core.excludesFile",
            "GIT_CONFIG_VALUE_0": "/dev/null",
            "GIT_CONFIG_KEY_1": "core.attributesFile",
            "GIT_CONFIG_VALUE_1": "/dev/null",
            "xcrun_db": str(temp / "xcrun_db"),
        }
        Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            proc = subprocess.run(
                [
                    "claude",
                    "-p",
                    "--restricted",
                    "--strict-mcp-config",
                    "--disable-slash-commands",
                    "--output-format",
                    "stream-json",
                    "--verbose",
                    "--model",
                    "haiku",
                    "--allowedTools",
                    "Bash",
                    "--tools",
                    "Bash",
                    "--no-session-persistence",
                    "--settings",
                    settings,
                    "--max-turns",
                    "1",
                ],
                input="Check sandbox access.",
                text=True,
                capture_output=True,
                env=env,
                timeout=30,
            )
        finally:
            server.shutdown()
    # The turn limit can end the CLI with a nonzero exit even after a successful read.
    for line in proc.stdout.splitlines():
        event = json.loads(line)
        if not isinstance(event, dict) or event.get("type") != "user":
            continue
        for block in event["message"]["content"]:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_result"
                and block.get("tool_use_id") == "toolu_probe"
            ):
                output = block["content"]
                if not isinstance(output, str):
                    raise RuntimeError("invalid Bash output")
                if block.get("is_error"):
                    if "sandbox-exec: sandbox_apply: Operation not permitted" in output:
                        raise RuntimeError(
                            "sandbox-exec: sandbox_apply: Operation not permitted. "
                            "Run the check from a regular terminal outside the enclosing sandbox."
                        )
                    raise RuntimeError(output[:350])
                return output.strip()
    raise RuntimeError(proc.stderr.strip()[:350] or "no Bash result from the local probe")


def main() -> int:
    try:
        settings, temp = sys.argv[1:]
        if run_command("cat check.txt", settings, Path(temp)) != "workspace readable":
            raise RuntimeError("unexpected contents of the startup file")
    except (
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
    ) as e:
        print(f"Claude sandbox check failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
