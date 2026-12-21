#!/usr/bin/env python3
"""Build separate, code-only Verifier prompts for each Finder type."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# daemon/ is not a package and this script is run by path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import index_findings  # noqa: E402
import voice  # noqa: E402
from anchor_findings import INLINE, Diff, resolve_location  # noqa: E402

INTENT_FINDER = "intent"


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
    return [(finder, {"summary": "", "comments": group}) for finder, group in groups.items()]


def intent_source_evidence(comment: dict, diff: Diff) -> dict:
    path, line, end_line = (comment.get(key) for key in ("path", "line", "end_line"))
    if (
        not isinstance(path, str)
        or type(line) is not int
        or (end_line is not None and type(end_line) is not int)
    ):
        return {}
    if not diff.is_anchored(path, line, end_line):
        quote = comment.get("quote")
        if not isinstance(quote, str) or not quote.strip():
            return {}
        surface, resolved = resolve_location(comment, diff)
        if surface != INLINE:
            return {}
        line, end_line = resolved["line"], resolved.get("end_line")
    for number, source in diff.lines.get(path, []):
        if number == line:
            evidence = {"path": path, "line": line, "source": source}
            if end_line is not None:
                evidence["end_line"] = end_line
            return evidence
    return {}


def build_prompt(
    finder: str,
    batch_payload: dict,
    context_pack: str,
    diff: Diff,
) -> str:
    """Render one Verifier batch without the Finder summary or private intent fields."""
    comments = batch_payload["comments"]
    if finder == INTENT_FINDER:
        candidates = [
            {
                "index": comment["index"],
                "finder": INTENT_FINDER,
                **intent_source_evidence(comment, diff),
            }
            for comment in comments
        ]
    else:
        keys = (
            "index",
            "finder",
            "type",
            "path",
            "line",
            "end_line",
            "body",
            "quote",
            "severity",
            "confidence",
            "verification_gap",
        )
        candidates = [{key: comment[key] for key in keys if key in comment} for comment in comments]
    candidate_payload = json.dumps({"summary": "", "comments": candidates}, indent=2)
    parts = [
        (
            "Verify these candidate findings and emit your keep/drop decisions "
            "JSON per your instructions."
        ),
        f"Read the shared review context pack at: {context_pack}. "
        "Use it first; open specific source files only to resolve a material gap.",
        f"=== CANDIDATE FINDINGS ===\n{candidate_payload}",
    ]
    if finder == INTENT_FINDER:
        parts.append(
            "Verify only what the validated source location and code show. Drop candidates "
            "without a location or without a concrete change to cite; do not infer a requirement."
        )
    violations = [
        violation
        for comment in candidates
        if "body" in comment
        for violation in voice.check_artifact(
            voice.INLINE_COMMENT,
            comment.get("body", ""),
            label=f"comments[{comment['index']}].body",
        )
    ]
    if violations:
        parts.append("=== INLINE COMMENT VOICE VIOLATIONS ===\n" + "\n".join(violations))
    return "\n\n".join(parts) + "\n"


def write_batch_prompts(
    author: dict,
    context_pack: str,
    out_dir: Path,
    diff: Diff,
    *,
    prefix: str = ".pr-review-verifier-prompt",
) -> list[tuple[str, Path]]:
    written: list[tuple[str, Path]] = []
    for i, (finder, batch_payload) in enumerate(partition_batches(author)):
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", finder).strip("-") or "batch"
        path = out_dir / f"{prefix}-{i}-{safe}.txt"
        path.write_text(build_prompt(finder, batch_payload, context_pack, diff))
        written.append((finder, path))
    return written


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--author", required=True, type=Path, help="merged author payload JSON")
    parser.add_argument("--context-pack", required=True, help="path in the agent workspace")
    parser.add_argument(
        "--diff", required=True, type=Path, help="raw diff for validating locations"
    )
    parser.add_argument("--out-dir", required=True, type=Path, help="directory for prompt files")
    parser.add_argument(
        "--prefix",
        default=".pr-review-verifier-prompt",
        help="filename prefix for generated prompt files",
    )
    args = parser.parse_args()

    author = json.loads(args.author.read_text())
    for finder, path in write_batch_prompts(
        author,
        args.context_pack,
        args.out_dir,
        Diff.parse(args.diff.read_text()),
        prefix=args.prefix,
    ):
        print(f"{finder}\t{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
