"""Build the shared review context from a diff and the checked-out source."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from anchor_findings import numbered_diff  # noqa: E402
from diff_paths import changed_files, paths_in_diff  # noqa: E402

MAX_FILE_BYTES = 32_768
MAX_CHANGED_BYTES = 131_072
MAX_CALLER_BYTES = 32_768
MAX_SYMBOLS = 64
MAX_MATCHES_PER_FILE = 4
MAX_MATCH_BYTES = 2_048
DECLARATION = re.compile(
    r"\b(?:def|fn|func|function|class|interface|type|struct|enum|const)\s+([A-Za-z_]\w*)",
    re.ASCII,
)


def _symbols(diff: str, paths: list[str]) -> list[str]:
    symbols: dict[str, None] = {}
    for line in diff.splitlines():
        if line.startswith("@@") or (
            line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
        ):
            symbols.update(dict.fromkeys(DECLARATION.findall(line)))
    symbols.update(
        dict.fromkeys(
            stem for path in paths if re.fullmatch(r"[A-Za-z_]\w{2,}", stem := Path(path).stem)
        )
    )
    return list(symbols)[:MAX_SYMBOLS]


def _changed_source(repo: Path, path: str) -> str | None:
    file = repo / path
    if (
        Path(path).is_absolute()
        or ".git" in Path(path).parts
        or file.resolve() != file
        or not file.is_file()
    ):
        return None
    with file.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if b"\0" in data or len(data) > MAX_FILE_BYTES:
        return None
    return data.decode("utf-8", errors="replace")


def _references(repo: Path, symbols: list[str], excluded: set[str]) -> Iterator[str]:
    if not symbols or not (repo / ".git").exists():
        return
    # Search the index only: never inspect Git history, untracked files or symlink targets.
    command = [
        "git",
        "-C",
        str(repo),
        "grep",
        "--cached",
        "--no-color",
        "-F",
        "-I",
        "--no-textconv",
        "-w",
        "-n",
        "-z",
        "-m",
        str(MAX_MATCHES_PER_FILE),
    ]
    for symbol in symbols:
        command.extend(("-e", symbol))
    with subprocess.Popen(command, stdout=subprocess.PIPE) as proc:
        assert proc.stdout is not None
        try:
            for line in iter(lambda: proc.stdout.readline(MAX_MATCH_BYTES + 1), b""):
                if len(line) > MAX_MATCH_BYTES:
                    while line and not line.endswith(b"\n"):
                        line = proc.stdout.readline(MAX_MATCH_BYTES + 1)
                    continue
                fields = line.split(b"\0", 2)
                if len(fields) != 3:
                    continue
                filename, lineno, text = fields
                path = filename.decode("utf-8", errors="surrogateescape")
                if path not in excluded:
                    yield f"{json.dumps(path)}:{lineno.decode()}: {text.decode(errors='replace')}"
        finally:
            if proc.poll() is None:
                proc.terminate()


def build_pack(repo: Path, diff: str) -> str:
    repo = repo.resolve()
    touched = paths_in_diff(diff)
    paths = changed_files(diff, include_metadata=True)
    source = []
    remaining = MAX_CHANGED_BYTES
    omitted = 0
    for path in paths:
        if remaining <= 0:
            omitted += 1
            continue
        text = _changed_source(repo, path)
        if text is None:
            omitted += 1
            continue
        section = f"\n--- {json.dumps(path)} ---\n{text}\n"
        size = len(section.encode("utf-8"))
        if size > remaining:
            omitted += 1
            continue
        source.append(section)
        remaining -= size
    if omitted:
        source.append(f"\n{omitted} file(s) absent at HEAD, non-text, or beyond the size budget.\n")

    references = []
    remaining = MAX_CALLER_BYTES
    with_references = _references(repo, _symbols(diff, touched), set(touched))
    try:
        for match in with_references:
            remaining -= len(match.encode("utf-8"))
            if remaining < 0:
                references.append("Additional matches omitted (size budget).\n")
                break
            references.append(match)
    finally:
        with_references.close()
    return "".join(
        [
            "=== DIFF (line-numbered; old numbers on removals) ===\n",
            numbered_diff(diff, include_removed=True),
            "\n=== CHANGED FILES AT HEAD ===\n",
            *source,
            "\n=== POSSIBLE CALLERS AND REFERENCES AT HEAD (bounded text matches) ===\n",
            *references,
        ]
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--diff", required=True, type=Path)
    args = parser.parse_args()
    sys.stdout.write(build_pack(args.repo, args.diff.read_text(encoding="utf-8", errors="replace")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
