"""Ask Serena's SolidLSP for Python call sites in a disposable source snapshot."""

import ast
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

MAX_SYMBOLS = 12
MAX_REFS = 128
TIMEOUT = 6


def _position(lines, row, offset):
    # Python AST offsets count UTF-8 bytes. Pyright columns count UTF-16 code units.
    prefix = lines[row - 1][:offset].decode()
    return row - 1, len(prefix.encode("utf-16-le")) // 2


def _positions(path):
    source = path.read_bytes()
    lines = source.split(b"\n")
    definitions, calls = {}, set()
    try:
        tree = ast.parse(source.decode())
    except (SyntaxError, UnicodeError, RecursionError):
        return definitions, calls
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            line = lines[node.lineno - 1]
            match = re.match(rb"(?:async\s+)?def\s+", line[node.col_offset :])
            if match:
                definitions[node.lineno] = _position(
                    lines, node.lineno, node.col_offset + match.end()
                )
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name):
                calls.add(_position(lines, fn.lineno, fn.col_offset))
            elif isinstance(fn, ast.Attribute):
                offset = fn.end_col_offset - len(fn.attr.encode())
                calls.add(_position(lines, fn.end_lineno, offset))
    return definitions, calls


def _lookup(root, command, queries):
    from solidlsp.ls import SolidLanguageServer
    from solidlsp.ls_config import LanguageServerConfig, LanguageServerId
    from solidlsp.settings import SolidLSPSettings

    language = LanguageServerId.PYTHON
    settings = SolidLSPSettings(ls_specific_settings={language: {"ls_base_cmd": command}})
    server = SolidLanguageServer.create(
        LanguageServerConfig(language, is_project_trusted=False),
        str(root),
        timeout=3,
        solidlsp_settings=settings,
    )
    files = {str(p.relative_to(root)) for p in root.rglob("*.py")}
    positions = cache(_positions)
    with server.start_server_context():
        for path, line in queries:
            definition = positions(root / path)[0].get(line)
            hits = set()
            if definition is not None:
                for ref in server.request_references(path, *definition):
                    target = ref["relativePath"]
                    start = ref["range"]["start"]
                    pos = start["line"], start["character"]
                    if target in files and pos in positions(root / target)[1]:
                        hits.add((target, pos[0] + 1))
            yield sorted(hits)[:MAX_REFS]


def _run(home, root, queries):
    tools = Path.home() / ".local/share/pr-review-agent/serena"
    python = tools / "venv/bin/python"
    pyright = tools / "node_modules/pyright/langserver.index.js"
    node = shutil.which("node")
    if not python.is_file() or not pyright.is_file() or not node or not os.path.isabs(node):
        raise FileNotFoundError("missing tools")
    cmd = [python, "-I", str(Path(__file__).resolve()), str(root), node, pyright]
    env = {"HOME": str(home), "TMPDIR": str(home), "PATH": str(home), "UV_OFFLINE": "1"}
    with subprocess.Popen(
        cmd,
        env=env,
        cwd=home,
        start_new_session=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        try:
            raw, _ = proc.communicate(json.dumps(queries).encode(), timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            raise
        if proc.returncode:
            raise ValueError("lookup failed")
    return json.loads(raw)


def lookup(sources, queries):
    if not queries:
        return {}
    try:
        with tempfile.TemporaryDirectory(prefix="review-refs-") as directory:
            home = Path(directory).resolve()
            root = home / "src"
            exported = set()
            for path, source in sources.items():
                parts = Path(path).parts
                if (
                    not path.endswith(".py")
                    or Path(path).is_absolute()
                    or any(p.startswith(".") for p in parts)
                ):
                    continue
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(source)
                exported.add(path)
            paths = os.environ.get("PRA_SERENA_PATHS", "").split(os.pathsep)
            extra = [
                p
                for p in paths
                if p
                and not Path(p).is_absolute()
                and ".." not in Path(p).parts
                and (root / p).is_dir()
            ]
            selected = [q for q in queries if q[0] in exported][:MAX_SYMBOLS]
            if not selected:
                return {}
            (root / "pyrightconfig.json").write_text(json.dumps({"extraPaths": extra}))
            results = _run(home, root, selected)
            links = {}
            for query, hits in zip(selected, results, strict=True):
                links[query] = [
                    (p, n) for p, n in hits if p in exported and type(n) is int and n > 0
                ]
    except (OSError, TypeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"Serena unavailable ({type(exc).__name__}), using local index", file=sys.stderr)
        return {}
    print(f"Serena checked {len(links)}/{len(queries)} Python definitions", file=sys.stderr)
    return links


if __name__ == "__main__":
    print(json.dumps(list(_lookup(Path(sys.argv[1]), sys.argv[2:], json.load(sys.stdin)))))
