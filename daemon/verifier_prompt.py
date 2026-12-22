#!/usr/bin/env python3
"""Build per-Finder Verifier prompts for default and bounded reviews."""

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
from anchor_findings import Diff, numbered_diff  # noqa: E402
from diff_paths import diff_for_paths  # noqa: E402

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


def _quoted_source(repo: Path, path: str, line: int, quote: str) -> tuple[int, str, int] | None:
    parts = Path(path).parts
    if not parts or ".git" in parts or parts[0].lower().startswith(".pr-review-"):
        return None
    root = repo.resolve()
    file = root / path
    try:
        if not file.is_relative_to(root) or file.resolve() != file or not file.is_file():
            return None
        with file.open(encoding="utf-8", errors="replace") as stream:
            cited = first = None
            matches = count = 0
            for count, raw in enumerate(stream, 1):
                if raw.strip() != quote:
                    continue
                text = raw.rstrip("\n")
                if count == line:
                    cited = (count, text)
                if matches == 0:
                    first = (count, text)
                matches += 1
            match = cited or (first if matches == 1 else None)
            return (*match, count) if match else None
    except (OSError, ValueError):
        return None


def intent_source_evidence(comment: dict, diff: Diff, repo: Path | None = None) -> dict:
    path, line, end_line = (comment.get(key) for key in ("path", "line", "end_line"))
    if (
        not isinstance(path, str)
        or path not in diff.hunks
        or type(line) is not int
        or line < 1
        or (end_line is not None and type(end_line) is not int)
        or (end_line is not None and end_line < line)
    ):
        return {}
    quote = comment.get("quote")
    if quote:
        if repo is None or not isinstance(quote, str) or not quote.strip():
            return {}
        match = _quoted_source(repo, path, line, quote.strip())
        if match is None:
            return {}
        target, source, length = match
        if end_line is not None:
            end_line += target - line
            if end_line > length:
                return {}
        line = target
    else:
        if not diff.is_anchored(path, line, end_line):
            return {}
        source = next((text for number, text in diff.lines.get(path, []) if number == line), None)
        if source is None:
            return {}
    evidence = {"path": path, "line": line, "source": source}
    if end_line is not None:
        evidence["end_line"] = end_line
    return evidence


def build_prompt(
    finder: str,
    batch_payload: dict,
    context_pack: str,
    diff: Diff,
    *,
    repo: Path | None = None,
) -> str:
    """Render one Verifier batch without the Finder summary or private intent fields."""
    comments = batch_payload["comments"]
    if finder == INTENT_FINDER:
        candidates = [
            {
                "index": comment["index"],
                "finder": INTENT_FINDER,
                **intent_source_evidence(comment, diff, repo),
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


def _build_bounded_prompt(
    finder: str,
    batch_payload: dict,
    numbered_diff: str,
    *,
    intent_text: str | None = None,
) -> str:
    """Render one Verifier batch prompt.

    `intent_text` (PR title, description, commit messages, linked issues) is
    included ONLY when `finder == "intent"` and the text is non-empty. Every
    other Finder type verifies strictly against the diff and the code at HEAD.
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
    parts.append(f"=== DIFF (line-numbered) ===\n{numbered_diff}")
    if finder == INTENT_FINDER and intent_text and intent_text.strip():
        parts.append(f"=== WHAT THE CHANGE SAYS IT DOES (for intent findings) ===\n{intent_text}")
    return "\n\n".join(parts) + "\n"


def write_batch_prompts(
    author: dict,
    context_pack: str,
    out_dir: Path,
    diff: Diff,
    *,
    prefix: str = ".pr-review-verifier-prompt",
    repo: Path | None = None,
    bounded_diff: str | None = None,
    intent_text: str | None = None,
) -> list[tuple[str, Path]]:
    written: list[tuple[str, Path]] = []
    for i, (finder, batch_payload) in enumerate(partition_batches(author)):
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", finder).strip("-") or "batch"
        path = out_dir / f"{prefix}-{i}-{safe}.txt"
        if bounded_diff is None:
            prompt = build_prompt(finder, batch_payload, context_pack, diff, repo=repo)
        else:
            if finder == INTENT_FINDER:
                batch_payload["summary"] = author.get("summary", "")
            for comment in batch_payload["comments"]:
                comment.pop("intent_claim", None)
            paths = {comment.get("path", "") for comment in batch_payload["comments"]}
            rendered = numbered_diff(diff_for_paths(bounded_diff, paths), include_removed=True)
            prompt = _build_bounded_prompt(finder, batch_payload, rendered, intent_text=intent_text)
        path.write_text(prompt)
        written.append((finder, path))
    return written


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bounded", action="store_true")
    parser.add_argument("--author", required=True, type=Path, help="merged author payload JSON")
    parser.add_argument("--context-pack", help="path in the agent workspace")
    parser.add_argument(
        "--diff", required=True, type=Path, help="raw diff for validating locations"
    )
    parser.add_argument("--out-dir", required=True, type=Path, help="directory for prompt files")
    parser.add_argument("--repo", type=Path, help="checked-out HEAD source")
    parser.add_argument(
        "--prefix",
        default=".pr-review-verifier-prompt",
        help="filename prefix for generated prompt files",
    )
    parser.add_argument("--intent", type=Path, help="claims for the bounded Intent Verifier")
    args = parser.parse_args()
    if not args.bounded and (not args.context_pack or args.intent is not None):
        parser.error("default verification requires --context-pack and does not accept --intent")

    author = json.loads(args.author.read_text())
    raw_diff = args.diff.read_text()
    intent_text = (
        args.intent.read_text() if args.bounded and args.intent and args.intent.is_file() else None
    )
    for finder, path in write_batch_prompts(
        author,
        args.context_pack,
        args.out_dir,
        Diff.parse(raw_diff),
        prefix=args.prefix,
        repo=args.repo,
        bounded_diff=raw_diff if args.bounded else None,
        intent_text=intent_text,
    ):
        print(f"{finder}\t{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
