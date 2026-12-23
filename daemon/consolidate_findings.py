"""Match explicit evidence from independently verified findings, not their locations alone."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from itertools import combinations

from anchor_findings import (
    BODY,
    FILE_LEVEL,
    FORBIDDEN_COMBOS,
    INLINE,
    Diff,
    HeadSource,
    resolve_finding,
)
from verifier_prompt import finder_of

_SYMBOL = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"
_VALUE = r"(?:-?\d+|None|null|true|false)"
_CONDITION = rf"{_SYMBOL}\s*==\s*{_VALUE}"
_ARGUMENT = rf"(?:[A-Za-z_]\w*\s*=\s*)?{_VALUE}"
_CALL = rf"{_SYMBOL}\(\s*{_ARGUMENT}(?:\s*,\s*{_ARGUMENT})*\s*\)"
_FAILURES = {
    "zero_division": r"ZeroDivisionError|divid(?:e|es|ing) by zero|division(?: by |-by-)zero",
    "null_deref": r"NullPointerException|null dereference|dereferences? null",
    "index_error": r"IndexError|index out of bounds|index out of range",
    "key_error": r"KeyError|missing key",
}
_FAILURE = "|".join(rf"(?P<{mode}>{pattern})" for mode, pattern in _FAILURES.items())
_TRIGGER = re.compile(
    rf"`(?P<trigger>{_CONDITION}|{_CALL})`\s+(?:still\s+)?"
    rf"(?:reaches `(?P<expr>[^`\n]+)` and )?(?:(?:raises?|throws?|causes?)\s+`?)?"
    rf"(?:{_FAILURE})\b`?(?=[.!?](?:\s|$)|\n|$)",
    re.IGNORECASE,
)
_REMEDY = re.compile(
    rf"(?:^|[.!?]\s+|\n|,\s+so\s+)(?:[-*]\s+)?"
    rf"(?:guard|handle|check for|add (?:an? )?(?:explicit )?)\s*`(?P<condition>{_CONDITION})`"
    r"(?: (?:guard|behavior))?"
    r"(?: or define the (?:intended|expected) [\w -]+ result"
    r"| consistent with the (?:intended|expected) [\w -]+ output)?[.!]?\s*$",
    re.IGNORECASE,
)
_SEVERITY = {"important": 0, "nit": 1}
_SURFACE = {INLINE: 0, FILE_LEVEL: 1, BODY: 2}


@dataclass(frozen=True)
class Facts:
    failure: str
    trigger: str
    remedy: str


@dataclass(frozen=True)
class Survivor:
    index: int
    batch: int
    finding: dict
    decision: dict


def _facts(body: str) -> tuple[Facts, str | None] | None:
    # Match a literal trigger in the failure clause and a separate, explicit
    # guard recommendation. Unsupported or ambiguous wording stays separate.
    matches = {
        (mode, re.sub(r"\s+", "", match["trigger"]), _normalize_expr(match["expr"]))
        for match in _TRIGGER.finditer(body)
        for mode in _FAILURES
        if match[mode] is not None
    }
    remedy = _REMEDY.search(body)
    if len(matches) != 1 or remedy is None:
        return None
    failure, trigger, expr = matches.pop()
    return Facts(failure, trigger, "guard:" + re.sub(r"\s+", "", remedy["condition"])), expr


def _normalize_expr(expr: str | None) -> str | None:
    if expr is None:
        return None
    expr = expr.strip()
    # Preserve whitespace that could be part of a string literal.
    return expr if "'" in expr or '"' in expr else " ".join(expr.split())


def _overlap(a: dict, b: dict) -> bool:
    return max(a["line"], b["line"]) <= min(
        a.get("end_line") or a["line"], b.get("end_line") or b["line"]
    )


def _compatible(
    a: Survivor,
    b: Survivor,
    anchors: dict[int, tuple[str, dict]],
    expressions: dict[int, str | None],
) -> bool:
    left, right = a.finding, b.finding
    roles = {finder_of(left), finder_of(right)}
    # None of the supported failure patterns proves a shared security impact.
    if a.batch == b.batch or len(roles) != 2 or "security" in roles:
        return False
    if left["path"] != right["path"] or not _overlap(left, right):
        return False
    expr_a, expr_b = expressions[a.index], expressions[b.index]
    if expr_a is not None and expr_b is not None and expr_a != expr_b:
        return False
    quotes = {(finding.get("quote") or "").strip() for finding in (left, right)} - {""}
    if len(quotes) > 1:
        return False
    surface_a, anchored_a = anchors[a.index]
    surface_b, anchored_b = anchors[b.index]
    return surface_a != INLINE or surface_b != INLINE or _overlap(anchored_a, anchored_b)


def _rank(survivor: Survivor) -> tuple:
    finding = survivor.finding
    confidence = finding.get("confidence")
    return (
        _SEVERITY[finding["severity"]],
        finder_of(finding) != "code",
        -(confidence if confidence is not None else -1),
        json.dumps(finding, sort_keys=True),
    )


def _source(survivor: Survivor) -> dict:
    finding = survivor.finding
    return {
        "index": survivor.index,
        "batch": survivor.batch,
        "finder": finder_of(finding),
        "severity": finding["severity"],
        "type": finding["type"],
        "confidence": finding.get("confidence"),
        "finding": finding,
        "decision": survivor.decision,
    }


def consolidate(
    survivors: list[Survivor], diff: Diff | None, head: HeadSource | None = None
) -> tuple[list[Survivor], dict]:
    """Return survivors and internal diagnostics, with only pairwise-proven groups merged."""
    by_facts: dict[Facts, list[Survivor]] = {}
    anchors = {}
    expressions = {}
    for survivor in survivors:
        finding = survivor.finding
        if (
            finding.get("description_only") is True
            or finding.get("severity") not in _SEVERITY
            or (finding["severity"], finding["type"]) in FORBIDDEN_COMBOS
        ):
            continue
        if extracted := _facts(finding["body"]):
            facts, expressions[survivor.index] = extracted
            by_facts.setdefault(facts, []).append(survivor)
            anchors[survivor.index] = (
                resolve_finding(finding, diff, head) if diff is not None else (BODY, finding)
            )

    replacements = {}
    absorbed = set()
    merges = []
    for facts, candidates in by_facts.items():
        by_index = {s.index: s for s in candidates}
        neighbors: dict[int, set[int]] = {i: set() for i in by_index}
        for a, b in combinations(candidates, 2):
            if _compatible(a, b, anchors, expressions):
                neighbors[a.index].add(b.index)
                neighbors[b.index].add(a.index)
        for i, peers in neighbors.items():
            if not peers or i > min(peers):
                continue
            indices = peers | {i}
            # A bridge between otherwise distinct findings is ambiguous.
            if any(neighbors[j] | {j} != indices for j in peers):
                continue
            group = [by_index[j] for j in sorted(indices)]
            winner = min(group, key=_rank)
            best_anchor = min(group, key=lambda s: (_SURFACE[anchors[s.index][0]], _rank(s)))
            scores = (s.finding.get("confidence") for s in group)
            confidence = max((score for score in scores if score is not None), default=None)
            finding = {**winner.finding, "confidence": confidence}
            if best_anchor is not winner:
                finding = {
                    **finding,
                    **{key: best_anchor.finding.get(key) for key in ("line", "end_line", "quote")},
                }
            replacements[winner.index] = Survivor(
                winner.index, winner.batch, finding, winner.decision
            )
            duplicates = sorted(s.index for s in group if s is not winner)
            absorbed.update(duplicates)
            merges.append(
                {
                    "kept_index": winner.index,
                    "anchor_index": best_anchor.index,
                    "merged_indices": duplicates,
                    "matched_facts": asdict(facts),
                    "sources": [_source(s) for s in group],
                }
            )
    return (
        [replacements.get(s.index, s) for s in survivors if s.index not in absorbed],
        {"merges": merges},
    )
