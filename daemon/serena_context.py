"""Resolve references through Serena's SolidLSP against committed source snapshots."""

import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MAX_SYMBOLS = 12
TIMEOUT = 6


def _lookup(root, command, queries):
    from solidlsp.ls import SolidLanguageServer
    from solidlsp.ls_config import LanguageServerConfig, LanguageServerId
    from solidlsp.settings import SolidLSPSettings
    from solidlsp.util.subprocess_util import ManagedSubprocess, ManagedSubprocessLauncher

    language = (
        LanguageServerId.PYTHON
        if queries[0][0].endswith(".py")
        else LanguageServerId.TYPESCRIPT_TSGO
    )
    if language == LanguageServerId.PYTHON:
        command.insert(1, "--max-old-space-size=384")
        args = ["--stdio"]
    else:
        args = ["--lsp", "--stdio"]
    expected = [*command, *args]

    # SolidLSP uses a shell by default. This single-use worker can launch only its chosen server.
    def launch(process_launch_info, name, start_new_session):
        if process_launch_info.cmd != expected or start_new_session:
            raise ValueError("unexpected language server launch")
        process = subprocess.Popen(
            expected,
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        return ManagedSubprocess(process, name, start_new_session)

    ManagedSubprocessLauncher.get_instance().launch = launch
    settings = SolidLSPSettings(
        ls_specific_settings={language: {"ls_base_cmd": command, "ls_args": args}}
    )
    server = SolidLanguageServer.create(
        LanguageServerConfig(
            language, is_project_trusted=False, start_independent_lsp_process=False
        ),
        str(root),
        timeout=3,
        solidlsp_settings=settings,
    )
    with server.start_server_context():
        for query in queries:
            refs = server.request_references(*query)
            hits = []
            for ref in refs:
                start = ref["range"]["start"]
                hits.append((ref["relativePath"], start["line"], start["character"]))
            yield hits


def _sandbox(cmd, tools, home, root):
    if sys.platform != "darwin":
        raise OSError("unsupported sandbox")
    python = Path(cmd[0]).resolve()
    if python.parents[1] == Path("/"):
        raise OSError("unbounded Python runtime path")
    profile = Path(__file__).with_suffix(".sb").resolve()
    params = {
        "PYTHON": python,
        "SERVER": Path(cmd[4]).resolve(),
        "RUNTIME": python.parents[1],
        "TOOLS": tools.resolve(),
        "SOURCE": root,
        "WORKER": cmd[2],
        "STATE": home,
    }
    return [
        "/usr/bin/sandbox-exec",
        *[f"-D{k}={v}" for k, v in params.items()],
        "-f",
        str(profile),
        *cmd,
    ]


def _run(home, root, queries, *, sandbox):
    tools = Path.home() / ".local/share/pr-review-agent/serena"
    python = tools / "venv/bin/python"
    modules = tools / "node_modules"
    if queries[0][0].endswith(".py"):
        node = shutil.which("node")
        if not node or not os.path.isabs(node):
            raise FileNotFoundError("missing Node")
        command = [Path(node).resolve(), modules / "pyright/langserver.index.js"]
    else:
        command = list(modules.glob("@typescript/typescript-*/lib/tsc"))
        if len(command) != 1:
            raise FileNotFoundError("expected one native TypeScript server")
    if not all(p.is_file() for p in (python, *command)):
        raise FileNotFoundError("missing tools")
    cmd = [python, "-I", str(Path(__file__).resolve()), root, *command]
    if sandbox:
        cmd = _sandbox(cmd, tools, home, root)
    env = {
        "HOME": str(home),
        "TMPDIR": str(home),
        "PATH": str(home),
        "UV_OFFLINE": "1",
        "GOMEMLIMIT": "384MiB",
        "GOMAXPROCS": "2",
    }
    with (
        tempfile.TemporaryFile(dir=home) as output,
        subprocess.Popen(
            cmd,
            env=env,
            cwd=home,
            start_new_session=True,
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=subprocess.DEVNULL,
        ) as proc,
    ):
        try:
            proc.communicate(json.dumps(queries).encode(), timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            raise
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, cmd)
        output.seek(0)
        return json.load(output)


def eligible_source(path, extensions=(".py", ".ts", ".tsx")):
    return (
        path.endswith(extensions)
        and not Path(path).is_absolute()
        and not any(part.startswith(".") for part in Path(path).parts)
    )


def _snapshot(root, sources, python):
    extensions = (".py",) if python else (".ts", ".tsx")
    exported = set()
    for path, source in sources.items():
        if not eligible_source(path, extensions):
            continue
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(source)
        exported.add(path)
    if python:
        paths = os.environ.get("PRA_SERENA_PATHS", "").split(os.pathsep)
        extra = [
            p
            for p in paths
            if p and not Path(p).is_absolute() and ".." not in Path(p).parts and (root / p).is_dir()
        ]
        (root / "pyrightconfig.json").write_text(json.dumps({"extraPaths": extra}))
    else:
        (root / "tsconfig.json").write_text(
            json.dumps(
                {
                    "compilerOptions": {
                        "noEmit": True,
                        "jsx": "preserve",
                        "module": "preserve",
                        "types": [],
                    },
                    "include": ["**/*.ts", "**/*.tsx"],
                }
            )
        )
    return exported


def lookup(sources, queries, positions, *, sandbox):
    def resolve(group):
        python, items = group
        label = "Python" if python else "TypeScript"
        try:
            with tempfile.TemporaryDirectory(prefix="review-refs-") as directory:
                base = Path(directory).resolve()
                home, root = base / "state", base / "src"
                home.mkdir()
                root.mkdir()
                exported = _snapshot(root, sources, python)
                selected = {k: q for k, q in items if q[0] in exported}
                if not selected:
                    return {}
                results = _run(home, root, list(selected.values()), sandbox=sandbox)
                links = {}
                for key, hits in zip(selected, results, strict=True):
                    links[key] = sorted(
                        {
                            (p, row + 1)
                            for p, row, col in hits
                            if p in exported and (row, col) in positions[p].calls
                        }
                    )
        except (OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            reason = (
                f"exit {exc.returncode}"
                if isinstance(exc, subprocess.CalledProcessError)
                else type(exc).__name__
            )
            print(
                f"Serena {label} unavailable ({reason}), using local index",
                file=sys.stderr,
            )
            return {}
        print(f"Serena checked {len(links)} {label} definitions", file=sys.stderr)
        return links

    groups = {}
    for key, query in list(queries.items())[:MAX_SYMBOLS]:
        groups.setdefault(query[0].endswith(".py"), []).append((key, query))
    if len(queries) > MAX_SYMBOLS:
        print(f"Serena lookup limited to {MAX_SYMBOLS}/{len(queries)} definitions", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=2) as pool:
        return {k: v for result in pool.map(resolve, groups.items()) for k, v in result.items()}


if __name__ == "__main__":
    # Set limits inside the worker so its server inherits them without a threaded preexec hook.
    for kind, limit in ((resource.RLIMIT_CPU, TIMEOUT), (resource.RLIMIT_FSIZE, 8 * 1024 * 1024)):
        _, hard = resource.getrlimit(kind)
        cap = limit if hard == resource.RLIM_INFINITY else min(hard, limit)
        resource.setrlimit(kind, (cap, cap))
    # Redirecting stdout to a file makes the size limit apply to the worker response.
    sys.stdout.write("[")
    for i, hits in enumerate(_lookup(Path(sys.argv[1]), sys.argv[2:], json.load(sys.stdin))):
        if i:
            sys.stdout.write(",")
        json.dump(hits, sys.stdout, separators=(",", ":"))
    sys.stdout.write("]")
