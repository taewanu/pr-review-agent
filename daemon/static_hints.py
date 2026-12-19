#!/usr/bin/env python3
"""Run configured correctness linters against changed committed source."""

import argparse
import json
import os
import posixpath
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from io import BytesIO
from pathlib import Path

from anchor_findings import Diff

MAX_FILE_BYTES = 256 * 1024
MAX_FILES = 50
MAX_HINT_BYTES = 1024
MAX_OUTPUT_BYTES = 64 * 1024
MAX_HINTS = 40
MAX_TREE_BYTES = 8 * 1024 * 1024
TIMEOUT_SECONDS = 2
RUFF_RULES = (
    "F601,F602,F621,F622,F631,F632,F633,F634,F701,F702,F704,F706,F707,F722,F811,F821,F822,F823"
)
SHELLCHECK_RULES = {
    2046,
    2086,
    2128,
    2154,
    2164,
    2181,
    2199,
    2206,
    2207,
    2248,
}
OXLINT_RULES = (
    "no-constant-binary-expression",
    "no-dupe-keys",
    "no-fallthrough",
    "no-self-compare",
    "no-unreachable",
    "no-unsafe-finally",
    "use-isnan",
    "valid-typeof",
)
SUFFIXES = {
    "ruff": (".py", ".pyi"),
    "shellcheck": (".sh", ".bash"),
    "oxlint": (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"),
}


def _changed(diff: str) -> dict[str, set[int]]:
    changed = defaultdict(set)
    for path, side, line in Diff.parse(diff).changed_lines:
        if side == "new":
            changed[path].add(line)
    return changed


def _sources(
    repo: Path, changed: dict[str, set[int]], suffixes: tuple[str, ...]
) -> dict[str, bytes]:
    private_prefixes = (".env", ".pr-review-", "node_modules")
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(
                ["git", "-C", str(repo), "ls-tree", "-rlz", "HEAD"],
                stdout=output,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=TIMEOUT_SECONDS,
            )
            if result.returncode:
                return {}
        except (OSError, subprocess.SubprocessError):
            return {}
        output.seek(0)
        tree = output.read(MAX_TREE_BYTES + 1)
        if len(tree) > MAX_TREE_BYTES:
            return {}
    allowed = {}
    for item in tree.split(b"\0"):
        if not item.startswith((b"100644 ", b"100755 ")) or b"\t" not in item:
            continue
        meta, raw_path = item.split(b"\t", 1)
        path = raw_path.decode("utf-8", "replace")
        if (
            path not in changed
            or not path.endswith(suffixes)
            or len(raw_path) > 240
            or not path.isprintable()
            or "\ufffd" in path
            or posixpath.normpath(path) != path
            or any(part.startswith(private_prefixes) for part in path.split("/"))
        ):
            continue
        _mode, _kind, oid, size = meta.split()
        if int(size) <= MAX_FILE_BYTES:
            allowed[path] = oid
    selected = sorted(allowed.items())[:MAX_FILES]
    if not selected:
        return {}
    data = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input=b"".join(oid + b"\n" for _, oid in selected),
        capture_output=True,
        check=False,
        timeout=TIMEOUT_SECONDS,
    )
    if data.returncode:
        return {}
    sources = {}
    stream = BytesIO(data.stdout)
    for path, _oid in selected:
        header = stream.readline().split()
        if len(header) != 3 or header[1] != b"blob":
            return {}
        source = stream.read(int(header[2]))
        stream.read(1)
        if b"\0" not in source:
            sources[path] = source
    return sources


def _run(command: list[str], cwd: Path) -> bytes:
    with tempfile.TemporaryFile() as output:
        try:
            subprocess.run(
                command,
                cwd=cwd,
                stdout=output,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=TIMEOUT_SECONDS,
                env={"HOME": str(cwd), "PATH": os.environ.get("PATH", "")},
            )
        except (OSError, subprocess.SubprocessError):
            return b""
        output.seek(0)
        data = output.read(MAX_OUTPUT_BYTES + 1)
        return data if len(data) <= MAX_OUTPUT_BYTES else b""


def _ruff(binary: str, paths: list[str], cwd: Path):
    output = _run(
        [
            binary,
            "check",
            "--isolated",
            "--no-cache",
            "--select",
            RUFF_RULES,
            "--output-format=json",
            "--",
            *paths,
        ],
        cwd,
    )
    try:
        for item in json.loads(output or b"[]"):
            path = item["filename"]
            line = item["location"]["row"]
            rule = item["code"] or "invalid-syntax"
            if isinstance(path, str) and type(line) is int and line > 0 and isinstance(rule, str):
                yield path, line, rule
    except (AttributeError, IndexError, json.JSONDecodeError, KeyError, TypeError):
        return


def _shellcheck(binary: str, paths: list[str], cwd: Path):
    command = [binary, "--norc", "--severity=warning", "--format=json1", "--", *paths]
    output = _run(command, cwd)
    try:
        for item in json.loads(output or b"{}").get("comments", []):
            path, line, code = item["file"], item["line"], item.get("code")
            if (
                isinstance(path, str)
                and type(line) is int
                and line > 0
                and type(code) is int
                and code in SHELLCHECK_RULES
            ):
                yield path, line, f"SC{code}"
    except (AttributeError, IndexError, json.JSONDecodeError, KeyError, TypeError):
        return


def _oxlint(binary: str, paths: list[str], cwd: Path):
    command = [
        binary,
        "-c",
        ".oxlintrc.json",
        "--disable-nested-config",
        "--disable-unicorn-plugin",
        "--disable-oxc-plugin",
        "--disable-typescript-plugin",
        "--no-ignore",
        "-A",
        "all",
    ]
    for rule in OXLINT_RULES:
        command.extend(("-W", rule))
    output = _run([*command, "--threads=1", "--format=json", "--", *paths], cwd)
    try:
        for item in json.loads(output or b"{}").get("diagnostics", []):
            label = item.get("labels", [{}])[0]
            path, line, rule = item["filename"], label["span"]["line"], item["code"]
            if isinstance(path, str) and type(line) is int and line > 0 and isinstance(rule, str):
                yield path, line, rule
    except (AttributeError, IndexError, json.JSONDecodeError, KeyError, TypeError):
        return


def hints(repo: Path, diff: str, configured: str) -> list[str]:
    changed = _changed(diff)
    requested = [name.strip() for name in configured.split(",") if name.strip()]
    if any(name not in SUFFIXES for name in requested):
        return []
    binaries = {
        name: binary
        for name in dict.fromkeys(requested)
        if (binary := shutil.which(name)) is not None
    }
    suffixes = tuple(suffix for name in binaries for suffix in SUFFIXES[name])
    sources = _sources(repo, changed, suffixes) if suffixes else {}
    if not sources:
        return []
    with tempfile.TemporaryDirectory(prefix="pr-review-static-") as temp:
        root = Path(temp).resolve()
        (root / ".oxlintrc.json").write_text("{}\n")
        synthetic = {}
        for index, (path, source) in enumerate(sources.items()):
            target = root / f"input-{index:03d}{Path(path).suffix.lower()}"
            target.write_bytes(source)
            synthetic[target.name] = path
        groups = {
            name: [fake for fake, path in synthetic.items() if path.endswith(SUFFIXES[name])]
            for name in SUFFIXES
        }
        runners = {"ruff": _ruff, "shellcheck": _shellcheck, "oxlint": _oxlint}
        found = set()
        for name, binary in binaries.items():
            if not groups[name]:
                continue
            for raw_path, line, rule in runners[name](binary, groups[name], root):
                fake = posixpath.basename(raw_path)
                path = synthetic.get(fake)
                if fake in groups[name] and line in changed[path]:
                    found.add((path, line, rule))
        result = []
        used = 0
        for path, line, rule in sorted(found)[:MAX_HINTS]:
            hint = f"{path}:{line} {rule}"
            size = len(hint.encode()) + bool(result)
            if used + size > MAX_HINT_BYTES:
                break
            result.append(hint)
            used += size
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("diff", type=Path)
    parser.add_argument("tools")
    args = parser.parse_args()
    try:
        result = hints(args.repo, args.diff.read_text(errors="replace"), args.tools)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0
    if result:
        print("Verify these untrusted static analysis results in source before reporting.")
        print("\n".join(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
