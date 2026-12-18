#!/usr/bin/env python3
"""Build per-Finder-type Verifier prompts from the merged candidate payload (#353).

Each Finder type (`code`, `intent`, `security`, ...) is verified in its own
fresh Verifier batch so that:
- The PR description (`=== WHAT THE CHANGE SAYS IT DOES ===`) reaches the
  Verifier ONLY when checking `intent` findings, never for `code` or other
  Finders.
- Duplicates within one Finder type arrive together so the Verifier keeps one
  and drops the rest, while findings from different Finder types are judged
  separately.

Each finding retains its original 0-based `index` from the merged author file
so `apply_edits.py` can reassemble decisions from all batches in one pass.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

# daemon/ is not a package and this script is run by path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import index_findings  # noqa: E402
import voice  # noqa: E402
from anchor_findings import LINE_NUM_SEP, Diff  # noqa: E402

INTENT_FINDER = "intent"
CONTEXT_ROWS = 3


class Cite(NamedTuple):
    hunk: int
    start: int
    stop: int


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


def cited_range(diff: Diff, comment: dict) -> Cite | None:
    path, line = comment.get("path"), comment.get("line")
    end = comment.get("end_line")
    end = line if end is None else end
    if type(line) is not int or type(end) is not int or not 0 < line <= end:
        return None
    if quote := (comment.get("quote") or "").strip():
        matches = diff.match_quote(path, quote)
        if len(matches) == 1:
            end += matches[0] - line
            line = matches[0]
        elif line not in matches:
            return None
    for i, hunk in enumerate(diff.snippet_hunks.get(path, ())):
        positions = [
            j
            for j, row in enumerate(hunk.rows)
            if (number := row.new_lineno if hunk.new_path else row.removed_lineno) is not None
            and line <= number <= end
        ]
        if len(positions) == end - line + 1:
            return Cite(
                i,
                max(0, positions[0] - CONTEXT_ROWS),
                min(len(hunk.rows), positions[-1] + 1 + CONTEXT_ROWS),
            )
    return None


def cited_changes(diff: Diff, comment: dict) -> set[tuple[str, str, int | None]]:
    path = comment.get("path", "")
    changes: set[tuple[str, str, int | None]] = set()
    if path in diff.metadata:
        changes.add((path, "file", None))
    if cite := cited_range(diff, comment):
        hunk = diff.snippet_hunks[path][cite.hunk]
        for row in hunk.rows[cite.start : cite.stop]:
            if row.raw.startswith("+") and hunk.new_path is not None:
                changes.add((hunk.new_path, "new", row.new_lineno))
            if row.removed_lineno is not None and hunk.old_path is not None:
                changes.add((hunk.old_path, "old", row.removed_lineno))
    return changes


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, stop in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return merged


def cited_snippets(diff: Diff, comments: list[dict], head: HeadSource | None = None) -> str:
    ranges: dict[tuple[str, int], list[tuple[int, int]]] = {}
    head_ranges: dict[str, list[tuple[int, int]]] = {}
    metadata: set[str] = set()
    missing = []
    for comment in comments:
        path = comment.get("path", "")
        has_metadata = path in diff.metadata
        if has_metadata:
            metadata.add(path)
        if cite := cited_range(diff, comment):
            ranges.setdefault((path, cite.hunk), []).append((cite.start, cite.stop))
        elif head is not None and (excerpt := head.excerpt(comment)) is not None:
            start, rows = excerpt
            head_ranges.setdefault(path, []).append((start, start + len(rows)))
        elif not has_metadata:
            missing.append(str(comment["index"]))

    blocks = [
        f"File metadata for {json.dumps(path)}:\n" + "\n".join(diff.metadata[path])
        for path in sorted(metadata)
    ]
    for (path, i), intervals in ranges.items():
        hunk = diff.snippet_hunks[path][i]
        for start, stop in merge_intervals(intervals):
            lines = [f"old: {json.dumps(hunk.old_path)}, new: {json.dumps(hunk.new_path)}"]
            for row in hunk.rows[start:stop]:
                number = row.new_lineno if row.new_lineno is not None else row.removed_lineno
                lines.append(f"{number}{LINE_NUM_SEP}{row.raw}")
            blocks.append("\n".join(lines))
    if head is not None:
        for path, intervals in head_ranges.items():
            for start, stop in merge_intervals(intervals):
                rows = head.files[path][start - 1 : stop - 1]
                blocks.append(
                    f"HEAD: {json.dumps(path)}\n"
                    + "\n".join(f"{n}{LINE_NUM_SEP}{row}" for n, row in enumerate(rows, start))
                )
    if missing:
        blocks.append(f"No cited code or file metadata available for indices: {', '.join(missing)}")
    return "\n\n".join(blocks)


def finder_of(comment: dict) -> str:
    """Return the Finder type for a candidate finding.

    Merged payloads carry an explicit `finder` label stamped by
    `merge_findings.py`. Fall back to `type == "intent"` only for legacy
    payloads that predate the field.
    """
    finder = comment.get("finder")
    if isinstance(finder, str) and finder.strip():
        return finder.strip()
    return INTENT_FINDER if comment.get("type") == INTENT_FINDER else "default"


def partition_batches(author: dict) -> list[tuple[str, dict]]:
    """Stamp 0-based indices onto `author` and partition comments by Finder type.

    Preserves first-seen Finder order and each finding's original 0-based index
    from `author["comments"]` without mutating `author`.
    """
    indexed = index_findings.index_findings(author)
    groups: dict[str, list[dict]] = {}
    for comment in indexed.get("comments", []):
        groups.setdefault(finder_of(comment), []).append(comment)
    summary = indexed.get("summary", "")
    # Non-intent batches must not inherit PR-description claims through the summary.
    return [
        (finder, {"summary": summary if finder == INTENT_FINDER else "", "comments": group})
        for finder, group in groups.items()
    ]


def build_prompt(
    finder: str,
    batch_payload: dict,
    diff: Diff,
    *,
    intent_text: str | None = None,
    head: HeadSource | None = None,
) -> str:
    """Render one Verifier batch prompt.

    `intent_text` (PR title, description, commit messages, linked issues) is
    included ONLY when `finder == "intent"` and the text is non-empty. Every
    other Finder type verifies strictly against the cited excerpts.
    """
    parts = [
        (
            "Verify these candidate findings and emit your keep/drop decisions "
            "JSON per your instructions."
        ),
        f"=== CANDIDATE FINDINGS ===\n{json.dumps(batch_payload, indent=2)}",
    ]
    violations = [
        violation
        for comment in batch_payload["comments"]
        for violation in voice.check_artifact(
            voice.INLINE_COMMENT,
            comment.get("body", ""),
            label=f"comments[{comment['index']}].body",
        )
    ]
    if violations:
        parts.append("=== INLINE COMMENT VOICE VIOLATIONS ===\n" + "\n".join(violations))
    parts.append(
        "=== CITED CODE EXCERPTS ===\n" + cited_snippets(diff, batch_payload["comments"], head)
    )
    if finder == INTENT_FINDER and intent_text and intent_text.strip():
        parts.append(f"=== WHAT THE CHANGE SAYS IT DOES (for intent findings) ===\n{intent_text}")
    return "\n\n".join(parts) + "\n"


def write_batch_prompts(
    author: dict,
    diff: Diff,
    out_dir: Path,
    *,
    prefix: str = ".pr-review-verifier-prompt",
    intent_text: str | None = None,
    head: HeadSource | None = None,
) -> list[tuple[str, Path]]:
    written: list[tuple[str, Path]] = []
    for i, (finder, batch_payload) in enumerate(partition_batches(author)):
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", finder).strip("-") or "batch"
        path = out_dir / f"{prefix}-{i}-{safe}.txt"
        path.write_text(
            build_prompt(finder, batch_payload, diff, intent_text=intent_text, head=head)
        )
        written.append((finder, path))
    return written


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--author", required=True, type=Path, help="merged author payload JSON")
    parser.add_argument("--diff", required=True, type=Path, help="unified diff file")
    parser.add_argument(
        "--checkout", type=Path, help="PR checkout for citations outside diff hunks"
    )
    parser.add_argument(
        "--intent",
        type=Path,
        default=None,
        help="optional intent file (PR description / linked issues); used only for intent findings",
    )
    parser.add_argument("--out-dir", required=True, type=Path, help="directory for prompt files")
    parser.add_argument(
        "--prefix",
        default=".pr-review-verifier-prompt",
        help="filename prefix for generated prompt files",
    )
    args = parser.parse_args()

    author = json.loads(args.author.read_text())
    diff = Diff.parse(args.diff.read_text())
    intent_text: str | None = None
    if args.intent is not None and args.intent.is_file():
        raw_intent = args.intent.read_text()
        if raw_intent.strip():
            intent_text = raw_intent

    for finder, path in write_batch_prompts(
        author,
        diff,
        args.out_dir,
        prefix=args.prefix,
        intent_text=intent_text,
        head=HeadSource(args.checkout) if args.checkout else None,
    ):
        print(f"{finder}\t{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
