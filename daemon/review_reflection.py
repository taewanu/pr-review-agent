#!/usr/bin/env python3
"""Report diff-proven candidate contradictions and select verifier input."""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

import apply_edits
import extract_json
from anchor_findings import Diff
from pydantic import ValidationError

VERIFIED_GAP = "The changed line was verified in the reviewed diff."
_CLAIM_RE = re.compile(
    r"\*\*`(?P<name>[A-Za-z_][A-Za-z0-9_]*)` is set to `(?P<value>true|false)`\.\*\*"
)
_ASSIGNMENT_RE = re.compile(
    r"\s*const\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?::\s*boolean\s*)?=\s*(?P<value>true|false)\s*;\s*"
)


def _is_contradicted(raw: object, diff: Diff) -> bool:
    try:
        finding = extract_json.Finding.model_validate(raw)
    except ValidationError:
        return False
    if (
        finding.finder != "code"
        or Path(finding.path).suffix not in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
        or finding.severity != "nit"
        or finding.type == "intent"
        or finding.end_line is not None
        or finding.verification_gap != VERIFIED_GAP
        or finding.quote is None
        or "\n" in finding.quote
    ):
        return False
    claim = _CLAIM_RE.fullmatch(finding.body.strip())
    assignment = _ASSIGNMENT_RE.fullmatch(finding.quote)
    if claim is None or assignment is None or claim.group("name") != assignment.group("name"):
        return False
    if claim.group("value") == assignment.group("value"):
        return False
    return (
        diff.match_quote(finding.path, finding.quote) == [finding.line]
        and (finding.path, "new", finding.line) in diff.changed_lines
    )


def reflect(
    author: object,
    diff_text: str,
    *,
    risky: bool = False,
    edits: list[apply_edits.EditorPayload] | None = None,
) -> dict[str, object]:
    started = time.perf_counter()
    comments = author.get("comments") if isinstance(author, dict) else None
    if not isinstance(comments, list):
        comments = []
    diff = Diff.parse(diff_text)
    contradicted = (
        []
        if risky
        else [index for index, finding in enumerate(comments) if _is_contradicted(finding, diff)]
    )
    verify = [index for index in range(len(comments)) if index not in contradicted]
    verifier_survivors = {
        index
        for payload in edits or []
        for decision in payload.decisions
        if decision.action == "keep"
        for index in [decision.index, *decision.merge_indices]
    }
    return {
        "verify_indices": verify,
        "contradicted_indices": contradicted,
        "kept_by_verifier": sorted(verifier_survivors.intersection(contradicted)),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
    }


def select_verifier_payload(author: dict, report: dict) -> dict:
    return {
        **author,
        "summary": "" if report["contradicted_indices"] else author.get("summary", ""),
        "comments": [author["comments"][index] for index in report["verify_indices"]],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--author", required=True, type=Path)
    parser.add_argument("--diff", required=True, type=Path)
    parser.add_argument("--risky", action="store_true")
    parser.add_argument("--edits", action="append", default=[], type=Path)
    parser.add_argument("--selected-out", type=Path, help="write the selected verifier payload")
    args = parser.parse_args()
    edits = [apply_edits._parse_edits(path.read_text()) for path in args.edits]
    author = json.loads(args.author.read_text())
    report = reflect(author, args.diff.read_text(), risky=args.risky, edits=edits)
    if args.selected_out is not None:
        args.selected_out.write_text(json.dumps(select_verifier_payload(author, report)) + "\n")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
