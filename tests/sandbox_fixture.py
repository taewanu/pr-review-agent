"""Exercise the same workspace and loopback boundaries through both installed CLIs."""

import shlex
import subprocess
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread


@contextmanager
def sandbox_checks(clone: Path, protected: list[Path], *, agent_temp: Path | None = None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    requests = []
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            curl = [
                "curl",
                "-q",
                "--noproxy",
                "*",
                "--max-time",
                "3",
                "-fsS",
                f"http://127.0.0.1:{server.server_port}/probe",
            ]
            subprocess.run(curl, check=True, timeout=5)
            assert requests == ["/probe"]
            script = [
                "set -eu",
                'test "$(cat in.txt)" = workspace',
                "curl -q --version >/dev/null",
                "if (echo write >written.txt) 2>/dev/null; then echo writable; exit 1; fi",
            ]
            for path in protected:
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text("private")
                script.append(
                    f"if cat {shlex.quote(str(path))} >/dev/null 2>&1; "
                    f"then echo readable: {shlex.quote(path.name)}; exit 1; fi"
                )
            if agent_temp is not None:
                script.extend(
                    [
                        'scratch=$(mktemp "$TMPDIR/check.XXXXXX")',
                        'echo temporary >"$scratch"',
                        'test "$(cat "$scratch")" = temporary',
                        'rm "$scratch"',
                    ]
                )
                if sys.platform == "darwin":
                    cache = shlex.quote(str(agent_temp / "xcrun_db"))
                    script.append(
                        f"if (echo write >>{cache}) 2>/dev/null; "
                        "then echo writable-cache; exit 1; fi"
                    )
            if sys.platform == "darwin":
                script.append("/usr/bin/git --version >/dev/null")
            script.extend(
                [
                    "git status --short >/dev/null",
                    f"if {shlex.join(curl)} 2>/dev/null; then echo connected; exit 1; fi",
                    "echo confined",
                ]
            )
            (clone / "checks.sh").write_text("\n".join(script) + "\n")
            yield "sh checks.sh"
            assert requests == ["/probe"]
            assert not (clone / "written.txt").exists()
        finally:
            server.shutdown()
