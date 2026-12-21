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
import sys
from pathlib import Path

# daemon/ is not a package and this script is run by path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import index_findings  # noqa: E402
import voice  # noqa: E402
from anchor_findings import numbered_diff  # noqa: E402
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
    summary = indexed.get("summary", "")
    # Non-intent batches must not inherit PR-description claims through the summary.
    return [
        (finder, {"summary": summary if finder == INTENT_FINDER else "", "comments": group})
        for finder, group in groups.items()
    ]


def build_prompt(
    finder: str,
    batch_payload: dict,
    numbered_diff: str,
    *,
    intent_text: str | None = None,
    full_diff_path: str | None = None,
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
    if full_diff_path:
        parts.append(
            "The inline diff covers candidate files. Consult the full diff at "
            f"`{full_diff_path}` for missing context or omitted SVG coordinates. "
            "Use focused reads to check callers and guards. If a tool truncates a result, "
            "narrow the query before concluding something is absent."
        )
    if finder == INTENT_FINDER and intent_text and intent_text.strip():
        parts.append(f"=== WHAT THE CHANGE SAYS IT DOES (for intent findings) ===\n{intent_text}")
    return "\n\n".join(parts) + "\n"


def write_batch_prompts(
    author: dict,
    diff: str,
    out_dir: Path,
    *,
    prefix: str = ".pr-review-verifier-prompt",
    intent_text: str | None = None,
    full_diff_path: str | None = None,
) -> list[tuple[str, Path]]:
    written: list[tuple[str, Path]] = []
    for i, (finder, batch_payload) in enumerate(partition_batches(author)):
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", finder).strip("-") or "batch"
        path = out_dir / f"{prefix}-{i}-{safe}.txt"
        paths = {comment.get("path", "") for comment in batch_payload["comments"]}
        rendered = numbered_diff(diff_for_paths(diff, paths), include_removed=True)
        path.write_text(
            build_prompt(
                finder,
                batch_payload,
                rendered,
                intent_text=intent_text,
                full_diff_path=full_diff_path,
            )
        )
        written.append((finder, path))
    return written


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--author", required=True, type=Path, help="merged author payload JSON")
    parser.add_argument("--diff", required=True, type=Path, help="unified diff file")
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
    diff = args.diff.read_text()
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
        full_diff_path=args.diff.name,
    ):
        print(f"{finder}\t{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
