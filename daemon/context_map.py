"""Locate possible one-hop calls for changed functions without reading worktree files."""

import argparse
import json
import posixpath
import re
import subprocess
import sys
from bisect import bisect_left
from collections import defaultdict
from io import BytesIO
from pathlib import Path

from anchor_findings import Diff, change_positions
from context_symbols import Positions, analyze, language

MAX_FILE_BYTES = 256 * 1024
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_TREE_BYTES = 8 * 1024 * 1024
MAX_FILES = 1000
MAX_MAP_BYTES = 4096
MAX_SELECTION_BYTES = 512
TEST_PATH = re.compile(r"(^|/)(__tests__|tests?)/|(^|/)test_|[._](test|spec)\.", re.I)


def _family(lang):
    return "typescript" if lang == "tsx" else lang


def _source_tree(repo: Path, changed: dict, revision: str):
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
    paths = set()
    for item in tree.split(b"\0"):
        if not item:
            continue
        meta, raw = item.split(b"\t", 1)
        path = raw.decode("utf-8", "replace")
        paths.add(path)
        if not item.startswith((b"100644 ", b"100755 ")):
            continue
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
    return paths, selected


def _sources(repo, selected):
    data = subprocess.check_output(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input=b"".join(oid + b"\n" for _, _, oid in selected),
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
        while following and following.start <= line:
            scopes.append(following)
            following = next(pending, None)
        while scopes and scopes[-1].end < line:
            scopes.pop()
        if scopes and scopes[-1].name != target:
            edges[scopes[-1]][target] = None
    return edges


def _module_path(source_path, lang, module, paths):
    if lang in {"typescript", "tsx"}:
        if module not in {".", ".."} and not module.startswith(("./", "../")):
            return None
        base = posixpath.normpath(posixpath.join(posixpath.dirname(source_path), module))
        if base == ".." or base.startswith("../"):
            return None
        suffixes = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
        stem, suffix = posixpath.splitext(base)
        directory = module in {".", ".."} or module.endswith("/")
        if not directory and suffix in suffixes:
            candidates = [base]
            if suffix == ".js":
                candidates.extend((stem + ".ts", stem + ".tsx"))
        else:
            candidates = [] if directory else [base + ext for ext in suffixes]
            folder = "" if base == "." else base
            # A package manifest can redirect the entry point away from index.
            if posixpath.join(folder, "package.json") not in paths:
                candidates.extend(posixpath.join(folder, "index" + ext) for ext in suffixes)
    else:
        dots = len(module) - len(module.lstrip("."))
        folder = posixpath.dirname(source_path)
        roots = {""}
        if dots:
            if dots > len([part for part in folder.split("/") if part]):
                return None
            for _ in range(dots - 1):
                folder = posixpath.dirname(folder)
            roots = {folder}
        elif (
            posixpath.join(folder, "__init__.py") not in paths
            and module.split(".", 1)[0] not in sys.stdlib_module_names
        ):
            roots.add(folder)
        rest = module[dots:].replace(".", "/")
        candidates = []
        for root in roots:
            base = posixpath.join(root, rest) if rest else root
            candidates.extend((base + ".py", posixpath.join(base, "__init__.py")))
    matches = [path for path in candidates if path in paths]
    return matches[0] if len(matches) == 1 else None


def _select_callers(candidates, diff):
    visible = {(path, line) for path, lines in Diff.parse(diff).lines.items() for line, _ in lines}
    eligible = [link for link in candidates if link[-2:] not in visible]
    functions = defaultdict(set)
    for _, at, name, path, _ in eligible:
        functions[path].add((at, name))

    def rank(link):
        is_test, at, name, path, line = link
        return is_test, -len(functions[path]), len(path), path, line, at, name

    selected = {}
    symbols = set()
    for is_test, at, name, path, line in sorted(eligible, key=rank):
        kind = "test" if is_test else "caller"
        group = selected.get(kind, {})
        lines = group.get(path, {})
        if (at, name) in symbols or line in lines:
            continue
        trial = {**selected, kind: {**group, path: {**lines, line: [name, at]}}}
        if len(json.dumps(trial, separators=(",", ":"))) <= MAX_SELECTION_BYTES:
            selected = trial
            symbols.add((at, name))
    return selected


def build_map(
    repo: Path,
    diff: str,
    revision: str = "HEAD",
    *,
    select=False,
    serena=False,
    sandbox=False,
    report=False,
) -> str:
    status = "skipped" if serena else "local"
    changed = defaultdict(set)
    for path, line in change_positions(diff):
        if language(path):
            changed[path].add(line)
    paths, selected = _source_tree(repo, changed, revision) if changed else (set(), [])
    if not selected or selected[0][0] not in changed:
        return _format_map([], {}, select, status if report else None)
    if serena:
        from serena_context import MAX_SYMBOLS, eligible_source, lookup

    sources = {}
    coordinates = {}
    parsed = []
    for path, lang, source in _sources(repo, selected):
        if serena and eligible_source(path):
            sources[path] = source
            coordinates[path] = Positions()
        functions, calls, file_imports, imported_bindings = analyze(
            lang, source, positions=coordinates.get(path)
        )
        parsed.append((path, lang, functions, calls, file_imports, imported_bindings))

    definitions = defaultdict(list)
    definitions_by_path = defaultdict(list)
    for path, lang, functions, _calls, _imports, _bindings in parsed:
        family = _family(lang)
        for function in functions:
            location = f"{path}:{function.start}"
            definitions[family, function.name].append(location)
            definitions_by_path[path, function.name].append(location)

    references = defaultdict(list)
    touched = []
    imported_calls = {}
    for path, lang, functions, calls, file_imports, imported_bindings in parsed:
        family = _family(lang)
        local_imports = defaultdict(list)
        for local, imported, module in file_imports:
            target_path = _module_path(path, lang, module, paths)
            matches = definitions_by_path.get((target_path, imported), [])
            local_imports[local].append((target_path, imported) if len(matches) == 1 else None)
        resolved = {
            local: matches[0] if len(matches) == 1 and matches[0] else None
            for local, matches in local_imports.items()
        }
        resolved.update((binding, None) for binding in imported_bindings - resolved.keys())
        imported_calls[path] = resolved
        lines = sorted(changed.get(path, []))
        outgoing = _outgoing(functions, calls) if lines else {}
        for name, line in calls:
            if name in resolved:
                target = resolved[name]
                if target:
                    references[family, target[1], target[0]].append((path, line))
            else:
                references[family, name, None].append((path, line))
        for function in functions:
            index = bisect_left(lines, function.selection_start)
            if index < len(lines) and lines[index] <= function.end:
                touched.append((family, path, function, outgoing[function]))

    semantic = {}
    if sources:
        queries = {}
        for _, path, fn, _ in touched:
            if path in coordinates and len(definitions_by_path[path, fn.name]) == 1:
                location = coordinates[path].definitions[fn.start, fn.name]
                queries[path, fn.start, fn.name] = (path, *location)
        semantic = lookup(sources, queries, coordinates, sandbox=sandbox)
        if queries:
            # A completed lookup has a key even when the server found no calls.
            status = "fallback" if not semantic else "serena"
            if 0 < len(semantic) < min(len(queries), MAX_SYMBOLS):
                status = "partial"

    records = []
    extra_locations = []
    direct_callers = []
    used = 3  # brackets and trailing newline
    for family, source_path, function, targets in touched:
        name = function.name
        locations = definitions_by_path[source_path, name]
        if len(locations) != 1:
            continue
        callers, tests = [], []
        hits = semantic.get((source_path, function.start, name), [])
        candidates = [*hits, *references[family, name, source_path]]
        if select:
            direct_callers.extend(
                (bool(TEST_PATH.search(path)), locations[0], name, path, line)
                for path, line in candidates
                if path != source_path
            )
        if len(definitions[family, name]) == 1:
            candidates.extend(references[family, name, None])
        overflow = []
        seen = set()
        for path, line in candidates:
            if path == source_path and function.start <= line <= function.end:
                continue
            group = tests if TEST_PATH.search(path) else callers
            location = f"{path}:{line}"
            if location in seen:
                continue
            seen.add(location)
            if len(group) < 3:
                group.append(location)
            elif hits and len(overflow) < 128:
                overflow.append((group, location))
        callees = {}
        for target in targets:
            if target in imported_calls[source_path]:
                imported = imported_calls[source_path][target]
                matches = (
                    definitions_by_path.get((imported[0], imported[1]), []) if imported else []
                )
            else:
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
        record = {k: v for k, v in record.items() if v}
        encoded = json.dumps(record, separators=(",", ":"))
        if used + len(encoded) + bool(records) <= MAX_MAP_BYTES:
            used += len(encoded) + bool(records)
            records.append(record)
            extra_locations.extend(overflow)

    # Spend remaining space on references only after every changed function got a turn.
    for group, location in extra_locations:
        size = len(json.dumps(location)) + 1
        if used + size <= MAX_MAP_BYTES:
            group.append(location)
            used += size
    links = _select_callers(direct_callers, diff) if direct_callers else {}
    return _format_map(records, links, select, status if report else None)


def _format_map(records, links, select, status):
    if status:
        output = {"lookup": status, "map": records, "selected": links}
    elif not records and not links:
        return ""
    else:
        output = {"map": records, "selected": links} if select else records
    return json.dumps(output, separators=(",", ":")) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("diff", type=Path)
    parser.add_argument(
        "--select", action="store_true", help="also select imported callers outside the diff"
    )
    parser.add_argument(
        "--serena", action="store_true", help="include Python and TypeScript call sites from Serena"
    )
    parser.add_argument("--sandbox", action="store_true", help="require OS isolation for Serena")
    parser.add_argument(
        "--report", action="store_true", help="include lookup status for the review UI"
    )
    args = parser.parse_args()
    try:
        output = build_map(
            args.repo,
            args.diff.read_text(errors="replace"),
            select=args.select or args.serena,
            serena=args.serena,
            sandbox=args.sandbox,
            report=args.report,
        )
    except (ImportError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Context map unavailable ({type(exc).__name__})", file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
