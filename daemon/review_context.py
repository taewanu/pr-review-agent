"""Build the shared review context from a diff and the checked-out source."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from anchor_findings import numbered_diff  # noqa: E402
from diff_paths import changed_files  # noqa: E402

MAX_FILE_BYTES = 32_768
MAX_CHANGED_BYTES = 131_072
MAX_MATCH_BYTES = 2_048
MAX_CALLER_BYTES = 32_768


def _changed_source(repo: Path, path: str) -> str | None:
    file = repo / path
    if Path(path).is_absolute() or ".git" in Path(path).parts:
        return None
    try:
        if file.resolve() != file or not file.is_file():
            return None
        with file.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
    except OSError:
        return None
    if b"\0" in data or len(data) > MAX_FILE_BYTES:
        return None
    return data.decode("utf-8", errors="replace")


def _selected_callers(repo: Path, diff: str) -> str:
    if not (repo / ".git").exists():
        return ""
    selector = Path(__file__).resolve().with_name("context_map.py")
    try:
        output = subprocess.check_output(
            [sys.executable, str(selector), str(repo), "-", "--select"],
            input=diff,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        print("Selected callers unavailable; building context pack without them", file=sys.stderr)
        return ""
    if not output:
        return ""
    selection = json.loads(output)["selected"]
    if not selection:
        return ""
    sections = [json.dumps(selection, separators=(",", ":")) + "\n"]
    remaining = MAX_CALLER_BYTES - len(sections[0])
    for files in selection.values():
        for path, matches in files.items():
            lines = (_changed_source(repo, path) or "").splitlines()
            for number in matches:
                line = int(number)
                if line > len(lines):
                    continue
                evidence = f"{json.dumps(path)}:{line}: {lines[line - 1]}\n"
                size = len(evidence.encode("utf-8"))
                if size <= min(remaining, MAX_MATCH_BYTES):
                    sections.append(evidence)
                    remaining -= size
    return "".join(sections)


def build_pack(repo: Path, diff: str) -> str:
    repo = repo.resolve()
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

    return "".join(
        [
            "=== DIFF (line-numbered; old numbers on removals) ===\n",
            numbered_diff(diff, include_removed=True),
            "\n=== CHANGED FILES AT HEAD ===\n",
            *source,
            "\n=== SELECTED CALLERS AND TESTS AT HEAD (possible direct imported calls) ===\n",
            _selected_callers(repo, diff),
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
