#!/usr/bin/env python3
"""Route each review finding to the surface its anchor confidence justifies.

Parses `gh pr diff` output for the new-file hunks (GitHub's PR Review API
anchors comments to new-file lines, so old-file ranges aren't used). A finding
is anchored when its `path` is in the diff AND its `line` (and optional
`end_line`) falls inside a hunk on the new side. Range findings must have both
endpoints in the same hunk: GitHub rejects cross-hunk ranges with 422.

A finding the line gate rejects lands on one of two lesser surfaces (ADR 0040).
When the PR touches its file, it becomes a file-level comment, which is a real
thread and claims exactly what a failed line check justifies. When the PR does
not touch the file, GitHub accepts no comment there at all and the finding stays
in the review body as advice.

Per ADR 0005, findings whose (severity, type) combo is forbidden are dropped
before splitting and the count is emitted to stdout so the orchestrator can
note the degradation in the posted review body.
"""

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from diff_paths import file_metadata_changes, parse_diff_path  # noqa: E402

HUNK_RE = re.compile(r"^@@ -(?P<old_start>\d+)(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")
SVG_PATH_DATA_RE = re.compile(
    r"(?P<prefix><path\b[^>]*?\s+d\s*=\s*)(?P<quote>['\"])(?P<data>.*?)(?P=quote)",
    re.IGNORECASE,
)
SVG_PATH_DATA_CHARS_RE = re.compile(r"[MmZzLlHhVvCcSsQqTtAaEe0-9+.,\s-]+\Z")
SVG_PATH_DATA_MIN_LENGTH = 120

FORBIDDEN_COMBOS: frozenset[tuple[str, str]] = frozenset(
    {("important", "polish"), ("pre_existing", "intent")}
)


@dataclass
class _DiffLine:
    raw: str
    new_lineno: int | None = None  # new-file line number for an added/context line
    new_path: str | None = None  # new path, set on the `+++ b/` header
    hunk: tuple[int, int] | None = None  # (start, count), set on a `@@` header
    omitted_prefix: bool = False
    removed_lineno: int | None = None
    old_path: str | None = None


def _iter_diff_lines(text: str) -> Iterator[_DiffLine]:
    """Walk a unified diff, tagging each new-side line with its new-file number.

    The single home for the new-side line-numbering state machine, shared by
    `Diff.parse` (content anchoring) and `numbered_diff` (the agent's
    line-numbered input). Added and context lines carry a `new_lineno`; deleted
    lines and all headers do not, so a `+++` header is never read as an added
    line."""
    new_lineno: int | None = None
    old_lineno: int | None = None
    has_header = False
    for line in text.removesuffix("\n").split("\n") if text else ():
        if line.startswith("diff --git "):
            new_lineno = None
            old_lineno = None
            has_header = False
            yield _DiffLine(line)
            continue
        # The new path comes off the `+++ b/` header, which precedes the file's
        # first hunk, so new_lineno is still None here. Inside a hunk an added
        # line can itself read `+++ b/…`; the header-zone gate tells them apart.
        if new_lineno is None:
            new_path = parse_diff_path(line, "b/")
            old_path = parse_diff_path(line, "a/")
            if new_path is not None or old_path is not None:
                has_header = True
                yield _DiffLine(line, new_path=new_path, old_path=old_path)
                continue
        if not has_header:
            yield _DiffLine(line)
            continue
        m = HUNK_RE.match(line)
        if m:
            start = int(m.group("start"))
            count = int(m.group("count")) if m.group("count") else 1
            new_lineno = start
            old_lineno = int(m.group("old_start"))
            yield _DiffLine(line, hunk=(start, count), omitted_prefix=start > 1 or old_lineno > 1)
            continue
        if new_lineno is not None and line.startswith(("+", " ")):
            yield _DiffLine(line, new_lineno=new_lineno)
            new_lineno += 1
            if old_lineno is not None and line.startswith(" "):
                old_lineno += 1
        elif old_lineno is not None and line.startswith("-"):
            yield _DiffLine(line, removed_lineno=old_lineno)
            old_lineno += 1
        else:
            yield _DiffLine(line)


def change_positions(text: str) -> Iterator[tuple[str, float]]:
    """Yield added lines and gaps left by removals in the new file."""
    path = None
    for line in _iter_diff_lines(text):
        if line.raw.startswith("diff --git "):
            path = None
        elif line.new_path is not None:
            path = line.new_path
        elif path is None:
            continue
        elif line.hunk is not None:
            start, count = line.hunk
            previous = start - 1 if count else start
        elif line.new_lineno is not None:
            previous = line.new_lineno
            if line.raw.startswith("+"):
                yield path, previous
        elif line.removed_lineno is not None:
            # Only a definition spanning both sides of a deletion owns that gap.
            yield path, previous + 0.5


@dataclass
class DiffHunk:
    old_path: str | None
    new_path: str | None
    rows: list[_DiffLine] = field(default_factory=list)


@dataclass
class Diff:
    hunks: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    lines: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    changed_lines: set[tuple[str, str, int]] = field(default_factory=set)
    metadata: dict[str, list[str]] = field(default_factory=dict)
    snippet_hunks: dict[str, list[DiffHunk]] = field(default_factory=dict)

    @classmethod
    def parse(cls, text: str) -> "Diff":
        d = cls(metadata=file_metadata_changes(text))
        current_path: str | None = None
        old_path: str | None = None
        hunk: DiffHunk | None = None
        for dl in _iter_diff_lines(text):
            if dl.raw.startswith("diff --git "):
                current_path = old_path = None
                hunk = None
            if dl.old_path is not None:
                old_path = dl.old_path
            if dl.removed_lineno is not None and old_path is not None:
                d.changed_lines.add((old_path, "old", dl.removed_lineno))
            if dl.hunk is not None and (path := current_path or old_path) is not None:
                hunk = DiffHunk(old_path, current_path)
                d.snippet_hunks.setdefault(path, []).append(hunk)
            if hunk is not None and (dl.new_lineno is not None or dl.removed_lineno is not None):
                hunk.rows.append(dl)
            if dl.new_path is not None:
                current_path = dl.new_path
                d.hunks.setdefault(current_path, [])
                d.lines.setdefault(current_path, [])
            elif current_path is None:
                continue
            elif dl.hunk is not None:
                start, count = dl.hunk
                if count:
                    d.hunks[current_path].append((start, start + count - 1))
            elif dl.new_lineno is not None:
                d.lines[current_path].append((dl.new_lineno, dl.raw[1:]))
                if dl.raw.startswith("+"):
                    d.changed_lines.add((current_path, "new", dl.new_lineno))
        return d

    def match_quote(self, path: str, quote: str) -> list[int]:
        """New-side line numbers whose text matches `quote` (ADR 0018).

        Match strips leading and trailing whitespace on both sides and keeps
        internal whitespace exact: the agent reliably reproduces a line's content
        but often drifts on indentation, while collapsing internal spacing would
        merge distinct lines into one ambiguous match."""
        target = quote.strip()
        if not target:
            return []
        return [n for n, text in self.lines.get(path, []) if text.strip() == target]

    def is_anchored(self, path: str, line: int, end_line: int | None = None) -> bool:
        if path not in self.hunks:
            return False
        hunks = self.hunks[path]
        if end_line is None or end_line == line:
            return any(s <= line <= e for s, e in hunks)
        if end_line < line:
            return False
        return any(s <= line <= e and s <= end_line <= e for s, e in hunks)


LINE_NUM_SEP = "│"  # U+2502, distinct from a `|` inside code


def _elide_svg_path_data(line: str) -> str:
    def replace(match: re.Match[str]) -> str:
        data = match.group("data")
        if len(data) < SVG_PATH_DATA_MIN_LENGTH or not SVG_PATH_DATA_CHARS_RE.fullmatch(data):
            return match.group(0)
        prefix = match.group("prefix")
        quote = match.group("quote")
        return f"{prefix}{quote}[… {len(data)} chars …]{quote}"

    return SVG_PATH_DATA_RE.sub(replace, line)


def numbered_diff(text: str, *, include_removed: bool = False) -> str:
    """Prefix each new-side line with its new-file line number (ADR 0018, layer A).

    The agent reads `line` off the leading number instead of counting hunk lines.
    Added and context lines always use new-file numbers. With include_removed,
    removed lines use old-file numbers. Headers are never numbered."""
    lines = []
    compact_svg = False
    for dl in _iter_diff_lines(text):
        if dl.raw.startswith("diff --git "):
            compact_svg = False
        if path := dl.new_path or dl.old_path:
            compact_svg = path.lower().endswith(".svg")
        # A gap in the diff can hide the opening tag of a script.
        if compact_svg and (
            dl.omitted_prefix
            or re.search(r"<(?:[\w.-]+:)?script\b|<!\[CDATA\[", dl.raw, re.IGNORECASE)
        ):
            compact_svg = False
        number = (
            dl.removed_lineno
            if include_removed and dl.removed_lineno is not None
            else dl.new_lineno
        )
        raw = _elide_svg_path_data(dl.raw) if compact_svg else dl.raw
        lines.append((number, raw))
    width = max((len(str(number)) for number, _ in lines if number is not None), default=1)
    return "".join(
        f"{('' if number is None else str(number)).rjust(width)}{LINE_NUM_SEP}{line}\n"
        for number, line in lines
    )


def drop_forbidden_combos(findings: list[dict]) -> tuple[list[dict], int]:
    kept: list[dict] = []
    dropped = 0
    for f in findings:
        combo = (f.get("severity", ""), f.get("type", ""))
        if combo in FORBIDDEN_COMBOS:
            dropped += 1
            continue
        kept.append(f)
    return kept, dropped


# GitHub accepts no file comment on an untouched file; use the review body.
INLINE = "inline"
FILE_LEVEL = "file"
BODY = "body"


def _demote(finding: dict, diff: Diff, path: str) -> tuple[str, dict]:
    """The surface for a finding the line gate rejected (ADR 0040 decision 1)."""
    return (FILE_LEVEL if path in diff.hunks else BODY), finding


def _anchor_at(
    finding: dict, diff: Diff, path: str, target: int, emitted_line: int, end_line: int | None
) -> tuple[str, dict]:
    """Anchor `finding` inline at `target`, shifting a range's end by target - emitted_line.

    Returns the corrected finding when the resulting span stays inside one hunk,
    else demotes it: a span that leaves the hunk is one GitHub would reject."""
    new_end = end_line + (target - emitted_line) if end_line is not None else None
    if not diff.is_anchored(path, target, new_end):
        return _demote(finding, diff, path)
    result = {**finding, "line": target}
    if end_line is not None:
        result["end_line"] = new_end
    return INLINE, result


CONTEXT_ROWS = 3


class HeadSource:
    def __init__(self, checkout: Path) -> None:
        self.checkout = checkout
        self.files: dict[str, list[str]] = {}

    def excerpt(self, comment: dict) -> tuple[int, list[str]] | None:
        path, line = comment.get("path", ""), comment.get("line")
        end = comment.get("end_line")
        end = line if end is None else end
        if (
            not path
            or "\0" in path
            or type(line) is not int
            or type(end) is not int
            or not 0 < line <= end
        ):
            return None
        if path not in self.files:
            result = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.checkout),
                    "--no-replace-objects",
                    "cat-file",
                    "blob",
                    f"HEAD:{path}",
                ],
                capture_output=True,
            )
            source = result.stdout
            self.files[path] = (
                source.decode("utf-8", errors="replace").removesuffix("\n").split("\n")
                if result.returncode == 0 and source and b"\0" not in source
                else []
            )
        rows = self.files[path]
        if end > len(rows) or (comment.get("quote") or "").strip() not in {
            "",
            rows[line - 1].strip(),
        }:
            return None
        start = max(0, line - 1 - CONTEXT_ROWS)
        return start + 1, rows[start : end + CONTEXT_ROWS]


def resolve_finding(finding: dict, diff: Diff, head: HeadSource | None = None) -> tuple[str, dict]:
    """Route a finding by content, the ADR 0018 confidence gate as ADR 0040 amends it.

    Returns `(surface, finding)`. On INLINE the finding comes back with its
    `line`/`end_line` corrected to the quoted location; on FILE_LEVEL and BODY it
    comes back untouched, since neither surface needs a verified anchor. Never anchors inline
    on a guess, and never invents a line for the file-level comment either.
    """
    if (
        finding.get("finder") == "intent"
        and finding.get("type") == "intent"
        and finding.get("description_only") is True
    ):
        return BODY, finding
    path = finding.get("path", "")
    line = finding.get("line", 0)
    end_line = finding.get("end_line")
    quote = finding.get("quote")
    if quote and quote.strip():
        matches = diff.match_quote(path, quote)
        if len(matches) == 1:
            if line != matches[0] and head is not None and head.excerpt(finding) is not None:
                return _demote(finding, diff, path)
            # The quote pins the start line. Shift a range's end by the same
            # delta (the miscount is a constant offset), then require the
            # corrected span to stay in one hunk, else demote.
            return _anchor_at(finding, diff, path, matches[0], line, end_line)
        # Several matches: trust the emitted line only when it coincides with one
        # of them (corroboration); otherwise demote rather than guess.
        if len(matches) > 1 and line in matches:
            return _anchor_at(finding, diff, path, line, line, end_line)
        return _demote(finding, diff, path)
    if diff.is_anchored(path, line, end_line):
        return INLINE, finding
    return _demote(finding, diff, path)


def split_findings(
    findings: list[dict], diff: Diff, head: HeadSource | None = None
) -> tuple[list[dict], list[dict], list[dict]]:
    """Findings grouped by surface, as (inline, file_level, body)."""
    routed: dict[str, list[dict]] = {INLINE: [], FILE_LEVEL: [], BODY: []}
    for f in findings:
        surface, finding = resolve_finding(f, diff, head)
        routed[surface].append(finding)
    return routed[INLINE], routed[FILE_LEVEL], routed[BODY]


def count_quote_misses(findings: list[dict]) -> int:
    """How many of these findings named a `quote` (#191).

    Told apart at the split so the operator can read why a finding lost its line.
    A finding that gave a quote and still failed the gate cited a line that is not
    in the diff, which is a generation defect the file-level comment relocates
    rather than fixes. One that gave none is region-level by construction (ADR
    0018 decision 3), which is the pipeline working and having nowhere to put the
    answer. The ratio decides whether the next move here is a surface or a prompt."""
    return sum(1 for f in findings if (f.get("quote") or "").strip())


def _cmd_split(args: argparse.Namespace) -> int:
    payload = json.loads(args.payload.read_text())
    findings = payload.get("comments", [])
    kept, dropped = drop_forbidden_combos(findings)
    diff = Diff.parse(args.diff.read_text())
    head = HeadSource(args.checkout) if args.checkout else None
    anchored, file_level, unanchored = split_findings(kept, diff, head)

    args.anchored.write_text(json.dumps(anchored, indent=2) + "\n")
    args.file_level.write_text(json.dumps(file_level, indent=2) + "\n")
    args.unanchored.write_text(json.dumps(unanchored, indent=2) + "\n")
    print(f"dropped_forbidden_combo={dropped}")
    print(f"file_level_quote_miss={count_quote_misses(file_level)}")
    return 0


def _cmd_number(args: argparse.Namespace) -> int:
    sys.stdout.write(numbered_diff(args.diff.read_text()))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    p_split = sub.add_parser("split", help="route findings to inline, file-level, or the body")
    p_split.add_argument("payload", type=Path, help="path to extract_json.py output")
    p_split.add_argument("diff", type=Path, help="path to gh pr diff output")
    p_split.add_argument("--checkout", type=Path)
    p_split.add_argument("--anchored", type=Path, required=True)
    p_split.add_argument("--file-level", type=Path, required=True, dest="file_level")
    p_split.add_argument("--unanchored", type=Path, required=True)
    p_split.set_defaults(func=_cmd_split)

    p_number = sub.add_parser("number", help="emit a line-numbered diff for the agent")
    p_number.add_argument("diff", type=Path, help="path to gh pr diff output")
    p_number.set_defaults(func=_cmd_number)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
