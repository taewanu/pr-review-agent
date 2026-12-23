#!/usr/bin/env python3
"""Apply the Verifier agent's keep/drop decisions to the author payload, gate,
emit (#133, #353).

The review pipeline separates generation from verification (ADR 0016, #353).
Finders emit candidate payloads (`{summary, comments[]}`), unioned by
`merge_findings.py` with each finding tagged by its Finder type. The Verifier
runs in a fresh context per Finder type and emits `{summary, decisions[]}`,
one `keep` or `drop` decision per candidate finding keyed by its 0-based index.
This module applies those decisions (from one or more Verifier batches) to the
draft, assembles the final `{summary, comments[]}`, and runs the voice-plus-
fidelity gate. Its stdout is the final payload the rest of the pipeline
(`anchor_findings.py`, `create-review.sh`) consumes.

Kept findings carry the Finder's body verbatim unless the Verifier consolidates
duplicates or fixes a voice violation. Findings without a valid body are omitted.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

# This script runs by path outside a package.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import consolidate_findings  # noqa: E402
import merge_findings  # noqa: E402
import verifier_prompt  # noqa: E402
import voice  # noqa: E402
from anchor_findings import Diff  # noqa: E402

FENCE_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)


class ApplyError(Exception):
    """Categorised failure. `category` matches ADR 0005's failure table and is
    emitted to stderr so review-pr.sh can route it through log_failure."""

    def __init__(self, category: str, message: str) -> None:
        self.category = category
        super().__init__(message)


class ChangedPath(BaseModel):
    path: str
    side: Literal["new", "old", "file"]
    line: StrictInt | None = Field(default=None, gt=0)
    reason: str

    def matches(
        self, diff: Diff, comment: dict, head: verifier_prompt.HeadSource | None = None
    ) -> bool:
        return bool(self.reason.strip()) and (
            self.path,
            self.side,
            self.line,
        ) in verifier_prompt.cited_changes(diff, comment, head)


class EditDecision(BaseModel):
    index: StrictInt = Field(ge=0)
    action: Literal["keep", "drop"]
    body: str | None = None
    merge_indices: list[StrictInt] = Field(default_factory=list)
    changed_path: ChangedPath | None = None
    missing_requirement: str | None = None
    intent_quote: str | None = None
    description_only: StrictBool | None = None

    @model_validator(mode="before")
    @classmethod
    def accept_decision_reason(cls, value: object) -> object:
        if not isinstance(value, dict) or value.get("action") != "keep":
            return value
        path = value.get("changed_path")
        reason = value.get("reason")
        if isinstance(path, dict) and "reason" not in path and isinstance(reason, str):
            return {**value, "changed_path": {**path, "reason": reason}}
        return value

    @field_validator("body", "missing_requirement", "intent_quote", mode="before")
    @classmethod
    def ignore_non_string(cls, value: object) -> str | None:
        return value if isinstance(value, str) else None

    @field_validator("description_only", mode="before")
    @classmethod
    def ignore_non_boolean(cls, value: object) -> bool | None:
        return value if isinstance(value, bool) else None

    @field_validator("changed_path", mode="before")
    @classmethod
    def ignore_invalid_changed_path(cls, value: object) -> ChangedPath | None:
        try:
            return ChangedPath.model_validate(value)
        except ValidationError:
            return None


class EditorPayload(BaseModel):
    summary: str
    decisions: list[EditDecision]


def _parse_edits(raw: str) -> EditorPayload:
    if not raw.strip():
        raise ApplyError("edit-empty", "editor output is empty or whitespace-only")
    matches = FENCE_RE.findall(raw)
    if not matches:
        raise ApplyError("edit-no-fence", "no ```json fence found in editor output")
    try:
        data = json.loads(matches[-1])
    except json.JSONDecodeError as exc:
        raise ApplyError("edit-parse-error", f"JSON decode failed: {exc}") from exc
    try:
        return EditorPayload.model_validate(data)
    except ValidationError as exc:
        raise ApplyError("edit-schema-invalid", str(exc)) from exc


def _combine_summaries(
    batches: list[EditorPayload],
    survivors: list[consolidate_findings.Survivor],
    gate_dropped: set[int],
    absorbed_batches: set[int],
) -> str:
    """Reconcile summaries across one or more per-Finder Verifier batches.

    A single batch keeps its summary verbatim. Across multiple batches, prefer
    summaries from batches that kept at least one finding so a batch that
    dropped everything does not dilute the review summary with a clean note;
    if every batch dropped all its findings, fall back to the first non-empty
    summary.
    """
    surviving_batches = {s.batch for s in survivors}
    batches = [
        batch
        for i, batch in enumerate(batches)
        if not (i in absorbed_batches and i not in surviving_batches)
        and (
            not gate_dropped
            or (
                all(d.index not in gate_dropped for d in batch.decisions)
                and (not survivors or any(d.action == "keep" for d in batch.decisions))
            )
        )
    ]
    if len(batches) == 1:
        return batches[0].summary
    active = [
        b.summary.strip()
        for b in batches
        if b.summary.strip() and any(d.action == "keep" for d in b.decisions)
    ]
    if active:
        return "\n\n".join(dict.fromkeys(active))
    non_empty = [b.summary.strip() for b in batches if b.summary.strip()]
    return non_empty[0] if non_empty else (batches[0].summary if batches else "")


def _voice_checked_comment(
    comment: dict, index: int, replacement: str | None = None, *, merged: bool = False
) -> dict | None:
    label = f"comments[{index}].body"
    violations = voice.check_artifact(voice.INLINE_COMMENT, comment["body"], label=label)
    if not violations and not merged:
        return comment
    if replacement is not None:
        if not replacement.strip():
            replacement_violations = [f"{label} replacement is blank"]
        else:
            replacement_violations = voice.check_artifact(
                voice.INLINE_COMMENT, replacement, label=label
            )
            if corruption := voice.fidelity_violation(replacement):
                replacement_violations.append(f"{label} {corruption}")
        if not replacement_violations:
            return {**comment, "body": replacement}
        if violations:
            violations = replacement_violations
    if not violations:
        return comment
    print(f"voice-drop: dropped finding: {'; '.join(violations)}", file=sys.stderr)
    return None


def apply_edits(
    author: dict,
    edits: EditorPayload | list[EditorPayload],
    *,
    diff: Diff | None = None,
    intent_text: str = "",
    head: verifier_prompt.HeadSource | None = None,
    require_intent_quote: bool = False,
    diagnostics: dict | None = None,
) -> dict:
    """Assemble the final payload by applying `edits` to the `author` draft.

    Accepts either one Verifier payload or a list of per-Finder-type Verifier
    payloads. Every draft finding must be covered by exactly one decision across
    the payload(s), keyed by its 0-based index; a missing, duplicated, or
    out-of-range index is an error rather than a silent drop. Survivors keep
    the draft's order. Bodies can be replaced for voice or a same-role merge.
    Independently kept duplicates are then consolidated across Finder types.
    """
    batches = [edits] if isinstance(edits, EditorPayload) else list(edits)
    comments = author.get("comments", [])
    n = len(comments)
    all_decisions = [d for batch in batches for d in batch.decisions]
    covered = sorted(d.index for d in all_decisions)
    if covered != list(range(n)):
        raise ApplyError(
            "edit-coverage",
            f"decisions cover indices {covered}, expected one each of {list(range(n))}",
        )
    if len(batches) > 1:
        expected_batches = [
            (finder, sorted(c["index"] for c in batch_payload["comments"]))
            for finder, batch_payload in verifier_prompt.partition_batches(author)
        ]
        if len(batches) != len(expected_batches):
            raise ApplyError(
                "edit-coverage",
                f"received {len(batches)} Verifier batch(es), expected {len(expected_batches)} "
                f"({[f for f, _ in expected_batches]})",
            )
        for (finder, expected_indices), batch in zip(expected_batches, batches, strict=True):
            actual_indices = sorted(d.index for d in batch.decisions)
            if actual_indices != expected_indices:
                raise ApplyError(
                    "edit-coverage",
                    f"Verifier batch for finder {finder!r} covers indices {actual_indices}, "
                    f"expected {expected_indices}",
                )
    by_index = {d.index: d for d in all_decisions}
    batch_by_index = {d.index: i for i, batch in enumerate(batches) for d in batch.decisions}
    merged_indices: set[int] = set()
    for batch in batches:
        dropped_indices = {d.index for d in batch.decisions if d.action == "drop"}
        for decision in batch.decisions:
            for duplicate in decision.merge_indices:
                if (
                    decision.action != "keep"
                    or duplicate not in dropped_indices
                    or duplicate in merged_indices
                    or verifier_prompt.finder_of(comments[decision.index])
                    != verifier_prompt.finder_of(comments[duplicate])
                ):
                    raise ApplyError(
                        "edit-coverage",
                        f"invalid merge from finding {duplicate} into {decision.index}",
                    )
                merged_indices.add(duplicate)
    survivors = []
    dropped = []
    gate_dropped = set()
    intent_claims = " ".join(intent_text.split())
    for i, comment in enumerate(comments):
        decision = by_index[i]
        if decision.action == "drop":
            dropped.append(i)
            continue
        if diff is not None:
            evidence = decision.changed_path
            requirement = " ".join((decision.missing_requirement or "").split())
            has_intent_evidence = (
                comment.get("finder") == "intent"
                and comment.get("type") == "intent"
                and bool(requirement)
                and requirement in intent_claims
                and any(verifier_prompt.citation_evidence(diff, comment, head))
            )
            if (
                require_intent_quote
                and comment.get("finder") == "intent"
                and not has_intent_evidence
            ):
                quote = " ".join((decision.intent_quote or "").split())
                if not quote or quote not in intent_claims:
                    print(
                        f"editor-drop: finding {i} lacks a matching intent quote", file=sys.stderr
                    )
                    gate_dropped.add(i)
                    continue
            if not has_intent_evidence and (
                evidence is None or not evidence.matches(diff, comment, head)
            ):
                print(
                    f"editor-drop: finding {i} has no valid changed-path evidence", file=sys.stderr
                )
                gate_dropped.add(i)
                continue
        checked = _voice_checked_comment(
            comment, i, decision.body, merged=bool(decision.merge_indices)
        )
        if checked is not None:
            if checked.get("finder") == "intent" and checked.get("type") == "intent":
                if decision.description_only is not None:
                    checked = {**checked, "description_only": decision.description_only}
                elif any(
                    comments[duplicate].get("type") == "intent"
                    and comments[duplicate].get("description_only") is True
                    for duplicate in decision.merge_indices
                ):
                    checked = {**checked, "description_only": True}
            survivors.append(
                consolidate_findings.Survivor(
                    i, batch_by_index[i], checked, decision.model_dump(exclude_none=True)
                )
            )
        else:
            gate_dropped.add(i)
    if dropped:
        # Use the prefix log_degradation_warnings forwards on success.
        print(
            f"editor-drop: dropped {len(dropped)} finding(s) at author index(es) {dropped}",
            file=sys.stderr,
        )
    survivors, consolidation = consolidate_findings.consolidate(survivors, diff, head)
    if diagnostics is not None:
        diagnostics.update(consolidation)
    absorbed = [i for merge in consolidation["merges"] for i in merge["merged_indices"]]
    if absorbed:
        print(
            f"cross-role-consolidate: merged {len(absorbed)} duplicate(s) "
            f"across {len(consolidation['merges'])} group(s)",
            file=sys.stderr,
        )
    return {
        "summary": _combine_summaries(
            batches, survivors, gate_dropped, {batch_by_index[i] for i in absorbed}
        ),
        "comments": [s.finding for s in survivors],
    }


def _check_summary(summary: str, *, check_fidelity: bool) -> None:
    if check_fidelity and (corruptions := voice.fidelity_violations(summary, [])):
        raise ApplyError("edit-fidelity", "; ".join(corruptions))
    if style := voice.check_artifact(voice.SUMMARY, summary):
        print(f"voice-warning: posting despite {'; '.join(style)}", file=sys.stderr)


def finalize(
    author: dict,
    edits_raw: str | list[str] | None,
    *,
    diff: Diff | None = None,
    intent_text: str = "",
    head: verifier_prompt.HeadSource | None = None,
    require_intent_quote: bool = False,
    diagnostics: dict | None = None,
) -> dict:
    """Return the gated final payload.

    With Verifier output (one raw string or a list of per-Finder raw strings),
    apply the decisions and check the Verifier-authored summary for fidelity.
    Otherwise, filter the Finder draft the same way. Omit any summary that
    could describe a comment dropped by a gate.
    """
    if edits_raw is None or edits_raw == []:
        comments = author.get("comments", [])
        survivors = [
            checked
            for i, comment in enumerate(comments)
            if (checked := _voice_checked_comment(comment, i)) is not None
        ]
        summary = author["summary"] if len(survivors) == len(comments) else ""
        _check_summary(summary, check_fidelity=False)
        return {**author, "summary": summary, "comments": survivors}
    parsed: EditorPayload | list[EditorPayload] = (
        _parse_edits(edits_raw)
        if isinstance(edits_raw, str)
        else [_parse_edits(raw) for raw in edits_raw]
    )
    final = apply_edits(
        author,
        parsed,
        diff=diff,
        intent_text=intent_text,
        head=head,
        require_intent_quote=require_intent_quote,
        diagnostics=diagnostics,
    )
    _check_summary(final["summary"], check_fidelity=True)
    return final


def _append_note(payload: dict, note: str) -> dict:
    """Append one fixed line to the summary. Chrome authored here, not agent
    prose, so it runs after the Editor's gate and skips voice.py the way
    status_failure_reason's phrases do. Every note passed in is hand-kept 두괄식
    and em-dash-free, since the gate no longer guards it."""
    return {**payload, "summary": f"{payload['summary']}\n\n{note}"}


def append_truncation_note(payload: dict, truncated_count: int) -> dict:
    """Append a count of findings the merge-time cap silently dropped (ADR 0023),
    mirroring Anthropic's own code-review plugin convention of capping nits and
    mentioning the rest as a count rather than dropping them with no visible
    trace. A no-op when truncated_count is 0."""
    if truncated_count <= 0:
        return payload
    plural = "" if truncated_count == 1 else "s"
    return _append_note(
        payload,
        f"{truncated_count} additional finding{plural} omitted by the review cap.",
    )


def append_editor_bypass_note(payload: dict) -> dict:
    """Mark on the summary that the editorial pass was skipped (#258).

    Reached only on the post-author fallback: the editor's decisions were
    unusable, so the merged author draft is posting un-edited. A reader must be
    able to tell a bypassed review from a clean one, or a degraded review passes
    for a polished one. The internal failure category is logged to stderr, not
    surfaced here, since it is of no use to a PR author."""
    return _append_note(
        payload,
        "Editorial cleanup did not run on this review, so the findings below are the raw draft.",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--author", required=True, help="path to the author payload JSON")
    parser.add_argument("--diff", type=Path, help="unified PR diff; required with --edits")
    parser.add_argument(
        "--checkout", type=Path, help="PR checkout for citations outside diff hunks"
    )
    parser.add_argument("--require-intent-quote", action="store_true")
    parser.add_argument("--intent", type=Path, help="claims used to check missing requirements")
    parser.add_argument(
        "--edits",
        action="append",
        help="path to a Verifier agent's raw stdout; repeat for multiple batches, omit to skip",
    )
    parser.add_argument(
        "--truncated-count",
        type=int,
        default=0,
        help="findings dropped by merge_findings.py's cap truncation (ADR 0023)",
    )
    parser.add_argument(
        "--cap-findings",
        action="store_true",
        help="apply the findings cap deferred until after verification and consolidation",
    )
    parser.add_argument("--diagnostics", type=Path, help="write internal consolidation JSON")
    parser.add_argument(
        "--on-editor-error",
        choices=("discard", "post-author"),
        default="discard",
        help=(
            "what to do when the editor's decisions are unusable: 'discard' fails "
            "the review (default); 'post-author' posts the merged author draft with "
            "a bypass note (#258). Author-draft failures always fail regardless."
        ),
    )
    args = parser.parse_args()
    if args.edits and args.diff is None:
        parser.error("--diff is required with --edits")
    author = json.loads(Path(args.author).read_text())
    edits_raw = [Path(p).read_text() for p in args.edits] if args.edits else None
    diff = Diff.parse(args.diff.read_text()) if edits_raw and args.diff else None
    intent_text = args.intent.read_text() if edits_raw and args.intent else ""
    head = verifier_prompt.HeadSource(args.checkout) if edits_raw and args.checkout else None
    diagnostics = {"merges": []}

    def emit(payload: dict) -> int:
        truncated = args.truncated_count
        if args.cap_findings:
            candidates = merge_findings.ReviewPayload.model_validate(payload)
            truncated += merge_findings.truncate_to_cap(candidates)
            payload = candidates.model_dump()
        payload = append_truncation_note(payload, truncated)
        if args.diagnostics is not None:
            args.diagnostics.write_text(json.dumps(diagnostics, indent=2) + "\n")
        print(json.dumps(payload))
        return 0

    try:
        return emit(
            finalize(
                author,
                edits_raw,
                diff=diff,
                intent_text=intent_text,
                head=head,
                require_intent_quote=args.require_intent_quote,
                diagnostics=diagnostics,
            )
        )
    except ApplyError as exc:
        # The author draft was validated upstream; don't lose it over unusable editor output.
        if args.on_editor_error == "post-author" and edits_raw is not None:
            print(f"warning=editor-bypassed category={exc.category}", file=sys.stderr)
            print(f"apply_edits: {exc}", file=sys.stderr)
            diagnostics["merges"] = []
            return emit(append_editor_bypass_note(finalize(author, None)))
        print(f"category={exc.category}", file=sys.stderr)
        print(f"apply_edits: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
