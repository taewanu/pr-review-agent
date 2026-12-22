"""Exercise real language workers on a macOS host that can start a sandbox."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "daemon"))
import serena_context as sc  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.environ.get("PRA_TEST_SERENA_SANDBOX") != "1",
    reason="requires installed language servers and macOS sandbox support",
)


@pytest.mark.parametrize(
    ("extension", "definition", "caller"),
    [
        ("py", "def count(): return 1", "import api\napi.count()"),
        (
            "ts",
            "export function count() { return 1; }",
            "import * as api from './api';\napi.count();",
        ),
    ],
)
def test_worker_starts_in_sandbox_and_locates_call(
    tmp_path, monkeypatch, extension, definition, caller
):
    tmp_path = tmp_path.resolve()
    home, root = tmp_path / "state", tmp_path / "src"
    home.mkdir()
    root.mkdir()
    api, client = f"api.{extension}", f"client.{extension}"
    sc._snapshot(root, {api: definition.encode(), client: caller.encode()}, extension == "py")

    # Only synthetic sources reach the worker diagnostics.
    popen = subprocess.Popen

    def launch(*args, **kwargs):
        kwargs["stderr"] = None
        return popen(*args, **kwargs)

    monkeypatch.setattr(sc.subprocess, "Popen", launch)
    (hits,) = sc._run(home, root, [(api, 0, definition.index("count"))], sandbox=True)
    assert [client, 1, 4] in hits


def test_worker_can_read_snapshot_but_cannot_modify_it_or_read_siblings(tmp_path):
    tmp_path = tmp_path.resolve()
    home, root = tmp_path / "state", tmp_path / "src"
    home.mkdir()
    root.mkdir()
    (root / "input").write_text("data")
    (tmp_path / "sibling").write_text("outside")
    worker = tmp_path / "probe.py"
    worker.write_text(
        """
import subprocess
import sys
from pathlib import Path
root = Path(sys.argv[1])
assert (root / "input").read_text() == "data"
Path("result").write_text("ok")
for path, mode in ((root / "input", "a"), (root.parent / "sibling", "r")):
    try:
        path.open(mode).close()
    except PermissionError:
        continue
    raise SystemExit("unexpected access")
try:
    subprocess.run(["/bin/sh", "-c", "exit 0"], check=True)
except PermissionError:
    pass
else:
    raise SystemExit("unexpected shell access")
"""
    )
    tools = Path.home() / ".local/share/pr-review-agent/serena"
    python = tools / "venv/bin/python"
    cmd = sc._sandbox([python, "-I", str(worker), root, python], tools, home, root)
    subprocess.run(cmd, cwd=home, env={"HOME": str(home)}, check=True, timeout=10)
    assert (home / "result").read_text() == "ok"
    assert (root / "input").read_text() == "data"
