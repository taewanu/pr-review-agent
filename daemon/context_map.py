"""Locate possible one-hop calls for changed functions without reading worktree files."""

import argparse
import json
import re
import subprocess
import sys
from bisect import bisect_left
from collections import defaultdict
from io import BytesIO
from pathlib import Path

from anchor_findings import Diff
from context_symbols import language, symbols

MAX_FILE_BYTES = 256 * 1024
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_TREE_BYTES = 8 * 1024 * 1024
MAX_FILES = 1000
MAX_MAP_BYTES = 4096
TEST_PATH = re.compile(r"(^|/)(__tests__|tests?)/|(^|/)test_|[._](test|spec)\.", re.I)


def _family(lang):
    return "typescript" if lang == "tsx" else lang


def _sources(repo: Path, changed: dict, revision: str):
    # Ask Git for committed regular blobs only. A checkout may contain symlinks or role outputs.
    git = ["git", "-C", str(repo)]
    with subprocess.Popen([*git, "ls-tree", "-rlz", revision], stdout=subprocess.PIPE) as proc:
        tree = proc.stdout.read(MAX_TREE_BYTES + 1)
        if len(tree) > MAX_TREE_BYTES:
            proc.kill()
            raise ValueError("tree exceeds size budget")
        if proc.wait():
            raise ValueError("cannot list tree")
    families = {_family(language(path)) for path in changed}
    files = []
    for item in tree.split(b"\0"):
        if not item.startswith((b"100644 ", b"100755 ")):
            continue
        meta, raw = item.split(b"\t", 1)
        path = raw.decode("utf-8", "replace")
        lang = language(path)
        if (
            _family(lang) not in families
            or len(raw) > 240
            or not path.isprintable()
            or "\ufffd" in path
        ):
            continue
        if any(
            part.startswith((".env", ".pr-review-", "node_modules")) for part in path.split("/")
        ):
            continue
        _, _, oid, size = meta.split()
        if int(size) <= MAX_FILE_BYTES:
            files.append((path not in changed, path, lang, oid, int(size)))

    selected = []
    remaining = MAX_SOURCE_BYTES
    for _, path, lang, oid, size in sorted(files):
        if len(selected) >= MAX_FILES:
            break
        if size <= remaining:
            selected.append((path, lang, oid))
            remaining -= size
    if not selected or selected[0][0] not in changed:
        return
    data = subprocess.check_output(
        [*git, "cat-file", "--batch"], input=b"".join(oid + b"\n" for _, _, oid in selected)
    )
    stream = BytesIO(data)
    for path, lang, _ in selected:
        size = int(stream.readline().split()[2])
        source = stream.read(size)
        stream.read(1)
        if b"\0" not in source:
            yield path, lang, source


def _outgoing(functions, calls):
    # Assign each call to the innermost named function containing its line.
    edges = defaultdict(dict)
    scopes = []
    pending = iter(functions)
    following = next(pending, None)
    for target, line in calls:
        while following and following[1] <= line:
            scopes.append(following)
            following = next(pending, None)
        while scopes and scopes[-1][2] < line:
            scopes.pop()
        if scopes and scopes[-1][0] != target:
            edges[scopes[-1]][target] = None
    return edges


def build_map(repo: Path, diff: str, revision: str = "HEAD") -> str:
    changed = defaultdict(list)
    for path, side, line in Diff.parse(diff).changed_lines:
        if side == "new" and language(path):
            changed[path].append(line)
    if not changed:
        return ""

    definitions = defaultdict(list)
    references = defaultdict(list)
    touched = []
    for path, lang, source in _sources(repo, changed, revision):
        family = _family(lang)
        functions, calls = symbols(lang, source)
        lines = sorted(changed.get(path, []))
        outgoing = _outgoing(functions, calls) if lines else {}
        for name, line in calls:
            references[family, name].append((path, line))
        for name, start, end in functions:
            definitions[family, name].append(f"{path}:{start}")
            index = bisect_left(lines, start)
            if index < len(lines) and lines[index] <= end:
                touched.append((family, name, path, start, end, outgoing[name, start, end]))

    records = []
    used = 3  # brackets and trailing newline
    for family, name, source_path, start, end, targets in touched:
        locations = definitions[family, name]
        if len(locations) != 1:
            continue
        callers, tests = [], []
        for path, line in references[family, name]:
            if path == source_path and start <= line <= end:
                continue
            group = tests if TEST_PATH.search(path) else callers
            if len(group) < 3 and f"{path}:{line}" not in group:
                group.append(f"{path}:{line}")
        callees = {}
        for target in targets:
            matches = definitions.get((family, target), [])
            if len(matches) == 1:
                callees[target] = matches[0]
                if len(callees) == 3:
                    break
        if not (callers or tests or callees):
            continue
        record = {
            "symbol": name,
            "at": locations[0],
            "callers": callers,
            "tests": tests,
            "callees": callees,
        }
        encoded = json.dumps({k: v for k, v in record.items() if v}, separators=(",", ":"))
        if used + len(encoded) + bool(records) <= MAX_MAP_BYTES:
            used += len(encoded) + bool(records)
            records.append(encoded)
    return "[" + ",".join(records) + "]\n" if records else ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("diff", type=Path)
    args = parser.parse_args()
    try:
        output = build_map(args.repo, args.diff.read_text(errors="replace"))
    except (ImportError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Context map unavailable ({type(exc).__name__})", file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
