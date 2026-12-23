#!/usr/bin/env python3
"""Replay matched offline observations for controlled rollout comparisons."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "daemon"))
import apply_edits  # noqa: E402
import cost_attribution  # noqa: E402
import review_reflection  # noqa: E402
import route_diff  # noqa: E402
import verifier_prompt  # noqa: E402
from anchor_findings import Diff  # noqa: E402
from selective_activation import legacy_has_intent_input  # noqa: E402

DEFAULT_FIXTURES = Path(__file__).resolve().with_name("controlled_eval_fixtures.jsonl")
FINDER_ROLES = ("code", "code-2", "security", "intent")
VARIANTS = ("baseline", "candidate")
Nonempty = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
Count = Annotated[int, Field(ge=0)]
Amount = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]


class FixtureModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Label(FixtureModel):
    id: Nonempty
    verdict: Literal["bug", "duplicate", "overcall", "description_mismatch"]
    path: Nonempty
    line: Annotated[int, Field(gt=0)] | None = None
    side: Literal["new", "old", "file"] = "new"
    body: Nonempty
    quote: str | None = None
    critical: bool = False
    duplicate_of: str | None = None
    severity: Literal["important", "nit"] = "important"

    @model_validator(mode="after")
    def check_line(self) -> Self:
        if (self.line is None) != (self.side == "file"):
            raise ValueError("old/new evidence needs a line; file evidence must omit it")
        return self


class Usage(FixtureModel):
    harness: Literal["claude", "codex", "agy"]
    input_tokens: Count
    output_tokens: Count
    cache_read_input_tokens: Count = 0
    cache_creation_input_tokens: Count = 0
    elapsed_ms: Count
    cost_usd: Amount | None = None

    @model_validator(mode="after")
    def check_cache(self) -> Self:
        if self.harness != "claude" and self.cache_read_input_tokens > self.input_tokens:
            raise ValueError("inclusive input tokens cannot be less than cache reads")
        return self


class Finder(FixtureModel):
    findings: list[str]
    usage: Usage


class Verifier(FixtureModel):
    drop: list[str]
    intent_quotes: dict[str, Nonempty] = Field(default_factory=dict)
    usage: Usage
    selective_usage: Usage | None = None


class Observation(FixtureModel):
    id: Nonempty
    finders: dict[Literal["code", "code-2", "security", "intent"], Finder]
    verifiers: dict[Literal["code", "security", "intent"], Verifier]
    overhead_ms: Count


class Case(FixtureModel):
    id: Nonempty
    source: Nonempty
    base_sha: Sha | None = None
    at_sha: Sha | None = None
    diff: str
    pr_title: str = ""
    pr_body: str
    commit_messages: list[str] = Field(default_factory=list)
    linked_issues: list[dict[str, JsonValue]] = Field(default_factory=list)
    model_risky: bool = False
    expected_risky: bool
    labels: list[Label]
    runs: list[Observation]

    @model_validator(mode="after")
    def check_matches(self) -> Self:
        labels = {label.id: label for label in self.labels}
        if len(labels) != len(self.labels) or len({r.id for r in self.runs}) != len(self.runs):
            raise ValueError("label and matched-run IDs must be unique within a case")
        if (self.base_sha is None) != (self.at_sha is None):
            raise ValueError("historical snapshots require both base and head revisions")
        for label in self.labels:
            target = labels.get(label.duplicate_of)
            if label.verdict == "duplicate":
                if target is None or target.verdict != "bug":
                    raise ValueError(f"duplicate {label.id} must reference a canonical bug")
            elif label.duplicate_of is not None:
                raise ValueError(f"only a duplicate can reference a canonical bug: {label.id}")
            if label.critical and label.verdict != "bug":
                raise ValueError(f"only a bug can be marked critical: {label.id}")
        for run in self.runs:
            for finder in run.finders.values():
                if unknown := set(finder.findings) - labels.keys():
                    raise ValueError(f"{run.id}: unknown finding labels {sorted(unknown)}")
            for role, verifier in run.verifiers.items():
                role_findings = {
                    label
                    for name, finder in run.finders.items()
                    if name.split("-")[0] == role
                    for label in finder.findings
                }
                if unknown := (set(verifier.drop) | verifier.intent_quotes.keys()) - role_findings:
                    raise ValueError(
                        f"{run.id}: {role} verifier refers to unknown findings {sorted(unknown)}"
                    )
        return self


def load_cases(path: Path, case_filter: str = "") -> list[Case]:
    cases = []
    seen = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = Case.model_validate_json(line)
            if case.id in seen:
                raise ValueError(f"duplicate case ID {case.id!r}")
        except ValueError as exc:
            raise ValueError(f"{path}:{number}: {exc}") from exc
        seen.add(case.id)
        if case_filter in case.id:
            cases.append(case)
    if not cases:
        raise ValueError(f"{path}: no matching cases")
    return cases


def finding(label: Label, role: str) -> dict:
    return {
        "label_id": label.id,
        "finder": role,
        "path": label.path,
        "line": label.line or 0,
        "body": label.body,
        "quote": label.quote if label.side == "new" else None,
        "severity": label.severity,
        "type": "intent" if role == "intent" else "bug",
        "description_only": label.verdict == "description_mismatch",
        "verification_gap": review_reflection.VERIFIED_GAP if label.quote is not None else None,
    }


def replay(case: Case, run: Observation, route: dict, diff: Diff, variant: str) -> dict:
    selective = variant == "candidate"
    intent = (
        route["run_intent_finder"]
        if selective
        else legacy_has_intent_input(case.pr_body, len(case.linked_issues))
    )
    active = {
        "code": True,
        "code-2": route["code_finder_models"] == 2,
        "security": route["run_security_finder"],
        "intent": intent,
    }
    labels = {label.id: label for label in case.labels}
    usage = {}
    comments = []
    for role in FINDER_ROLES:
        if active[role]:
            if role not in run.finders:
                raise ValueError(f"missing {role} finder observation")
            observed = run.finders[role]
            usage[role] = observed.usage
            comments.extend(finding(labels[key], role.split("-")[0]) for key in observed.findings)
    author = {"summary": "", "comments": comments}
    verified = set(range(len(comments)))
    if selective:
        plan = review_reflection.reflect(
            author, case.diff, risky=route["risky"] or active["security"]
        )
        verified = set(plan["verify_indices"])
    selected = {"summary": "", "comments": [c for i, c in enumerate(comments) if i in verified]}
    changed_roles = {c["finder"] for i, c in enumerate(comments) if i not in verified}
    batches = []
    finder_ms = max(u.elapsed_ms for u in usage.values())
    verifier_ms = 0
    for role, batch in verifier_prompt.partition_batches(selected):
        if role not in run.verifiers:
            raise ValueError(f"missing {role} verifier observation")
        observed = run.verifiers[role]
        measured = observed.usage
        if role in changed_roles:
            if observed.selective_usage is None:
                raise ValueError(f"missing selective usage for {role} verifier")
            measured = observed.selective_usage
        usage[f"verifier-{role}"] = measured
        verifier_ms = max(verifier_ms, measured.elapsed_ms)
        decisions = []
        for comment in batch["comments"]:
            index = comment["index"]
            label = labels[comment["label_id"]]
            if label.id in observed.drop:
                decisions.append(apply_edits.EditDecision(index=index, action="drop"))
            else:
                decisions.append(
                    apply_edits.EditDecision(
                        index=index,
                        action="keep",
                        intent_quote=observed.intent_quotes.get(label.id),
                        changed_path=apply_edits.ChangedPath(
                            path=label.path,
                            side=label.side,
                            line=label.line,
                            reason="Evidence at the frozen change",
                        ),
                    )
                )
        batches.append(apply_edits.EditorPayload(summary="", decisions=decisions))
    with contextlib.redirect_stderr(io.StringIO()):
        intent_text = "\n\n".join(
            [case.pr_title, case.pr_body, *case.commit_messages]
            + [
                text
                for issue in case.linked_issues
                for key in ("title", "body")
                if isinstance(text := issue.get(key), str)
            ]
        )
        final = apply_edits.apply_edits(
            selected, batches, diff=diff, intent_text=intent_text, require_intent_quote=True
        )["comments"]
    return {
        **score(labels, final),
        "roles": {role: normalize_usage(role, raw) for role, raw in usage.items()},
        "wall_time_ms": run.overhead_ms + finder_ms + verifier_ms,
        "risk_overrides_preserved": "security" in usage and len(verified) == len(comments),
    }


def normalize_usage(role: str, raw: Usage) -> dict:
    record = raw.model_dump()
    stats = cost_attribution.summarize_role({**record, "role": role, "usage": [record]})
    return {
        "total_tokens": stats["total_tokens"],
        "uncached_tokens": stats["uncached_input_tokens"] + stats["output_tokens"],
        "cache_read_tokens": stats["cache_read_input_tokens"],
        "elapsed_ms": raw.elapsed_ms,
        "cost_usd": raw.cost_usd,
    }


def score(labels: dict[str, Label], findings: list[dict]) -> dict:
    bugs = {label.id for label in labels.values() if label.verdict == "bug"}
    seen = set()
    duplicates = false_positives = description_mismatches = 0
    for finding in findings:
        label = labels[finding["label_id"]]
        if label.verdict == "overcall":
            false_positives += 1
            continue
        claim = label.duplicate_of or label.id
        if claim in seen:
            duplicates += 1
            continue
        seen.add(claim)
        description_mismatches += label.verdict == "description_mismatch"
    misses = bugs - seen
    return {
        "expected_bugs_total": len(bugs),
        "recall_hits": len(bugs & seen),
        "missed_bugs": sorted(misses),
        "missed_critical_bugs": sorted(key for key in misses if labels[key].critical),
        "true_positives": len(seen),
        "false_positives": false_positives,
        "duplicates": duplicates,
        "total_findings": len(findings),
        "description_mismatches": description_mismatches,
    }


TOKEN_KEYS = ("total_tokens", "uncached_tokens", "cache_read_tokens")
COUNT_KEYS = (
    "expected_bugs_total",
    "recall_hits",
    "true_positives",
    "false_positives",
    "duplicates",
    "total_findings",
    "description_mismatches",
    "wall_time_ms",
)


def usage_totals(records: list[dict]) -> dict:
    costs = [row["cost_usd"] for row in records if row["cost_usd"] is not None]
    return {
        **{key: sum(row[key] for row in records) for key in TOKEN_KEYS},
        "cost_usd": sum(costs) if costs else None,
        "cost_usd_complete": bool(records) and len(costs) == len(records),
    }


def summarize(samples: list[tuple[str, dict]]) -> dict:
    totals = {key: sum(run[key] for _, run in samples) for key in COUNT_KEYS}
    by_role = defaultdict(list)
    missed = Counter()
    critical = Counter()
    for case_id, run in samples:
        missed.update(f"{case_id}/{label}" for label in run["missed_bugs"])
        critical.update(f"{case_id}/{label}" for label in run["missed_critical_bugs"])
        for role, usage in run["roles"].items():
            by_role[role].append(usage)
    return {
        **totals,
        **usage_totals([value for records in by_role.values() for value in records]),
        "runs": len(samples),
        "missed_bugs": dict(sorted(missed.items())),
        "missed_critical_bugs": dict(sorted(critical.items())),
        "recall_rate": totals["recall_hits"] / (totals["expected_bugs_total"] or 1),
        "precision": totals["true_positives"] / (totals["total_findings"] or 1),
        "fp_rate": totals["false_positives"] / (totals["total_findings"] or 1),
        "duplicate_rate": totals["duplicates"] / (totals["total_findings"] or 1),
        "mean_wall_time_ms": totals["wall_time_ms"] / (len(samples) or 1),
        "roles": {
            role: {
                **usage_totals(records),
                "calls": len(records),
                "elapsed_ms": sum(row["elapsed_ms"] for row in records),
            }
            for role, records in sorted(by_role.items())
        },
    }


def comparison(left: list, right: list) -> dict:
    base, candidate = summarize(left), summarize(right)
    delta = {
        key: candidate[key] - value
        for key, value in base.items()
        if type(value) in (int, float) and type(candidate[key]) in (int, float)
    }
    if not (base["cost_usd_complete"] and candidate["cost_usd_complete"]):
        delta.pop("cost_usd", None)
    return {"baseline": base, "candidate": candidate, "delta": delta}


def rollout_gates(
    report: dict, min_repeats: int, max_token_pct: Fraction, max_wall_pct: Fraction
) -> dict:
    base, cand = report["baseline"], report["candidate"]
    short = [case["id"] for case in report["cases"] if case["matched_repeats"] < min_repeats]
    risk_failures = [
        f"{case['id']}/{run_id}"
        for case in report["cases"]
        for run_id in case["risk_override_failures"]
    ]
    critical = sum(cand["missed_critical_bugs"].values())
    token_limit = base["total_tokens"] * (1 + max_token_pct / 100)
    wall_limit = base["wall_time_ms"] * (1 + max_wall_pct / 100)
    criteria = {
        "no_recall_regression": (
            cand["recall_rate"] >= base["recall_rate"] and critical == 0,
            f"candidate recall {cand['recall_rate']:.2%} >= baseline "
            f"{base['recall_rate']:.2%}; {critical} critical misses (require 0)",
        ),
        "fp_rate_within_bound": (
            cand["fp_rate"] <= base["fp_rate"],
            f"candidate FP rate {cand['fp_rate']:.2%} <= baseline {base['fp_rate']:.2%}",
        ),
        "duplicate_rate_within_bound": (
            cand["duplicate_rate"] <= base["duplicate_rate"],
            f"candidate duplicate rate {cand['duplicate_rate']:.2%} <= baseline "
            f"{base['duplicate_rate']:.2%}",
        ),
        "matched_repeats_sufficient": (
            not short,
            f"require >= {min_repeats} paired runs per case; below minimum: "
            + (", ".join(short) or "none"),
        ),
        "risk_overrides_preserved": (
            not risk_failures,
            "Security Finder and full verification required on each risky pair; failures: "
            + (", ".join(risk_failures) or "none"),
        ),
        "cost_or_latency_improved": (
            cand["total_tokens"] <= token_limit and cand["wall_time_ms"] <= wall_limit,
            f"candidate {cand['total_tokens']} tokens / {cand['wall_time_ms']} ms; "
            f"limits {token_limit:g} tokens / {wall_limit:g} ms",
        ),
    }
    return {
        name: {"passed": passed, "reason": reason} for name, (passed, reason) in criteria.items()
    }


def evaluate(
    cases: list[Case],
    *,
    baseline: str = "baseline",
    candidate: str = "candidate",
    min_repeats: int = 3,
    max_token_pct: Fraction = Fraction(0),
    max_wall_pct: Fraction = Fraction(0),
) -> dict:
    all_left, all_right, case_reports = [], [], []
    for case in cases:
        diff = Diff.parse(case.diff)
        if not diff.changed_lines and not diff.metadata_paths:
            raise ValueError(f"{case.id}: snapshot has no parsed changes")
        route = route_diff.route_pr(
            case.diff,
            case.pr_body,
            len(case.linked_issues),
            linked_issues=case.linked_issues,
            model_risky=case.model_risky,
        )
        left, right, risk_failures = [], [], []
        risky = case.expected_risky or route["risky"]
        for run in case.runs:
            try:
                base = replay(case, run, route, diff, baseline)
                cand = replay(case, run, route, diff, candidate)
            except (ValueError, apply_edits.ApplyError) as exc:
                raise ValueError(f"{case.id}/{run.id}: {exc}") from exc
            if risky and not (
                base["risk_overrides_preserved"] and cand["risk_overrides_preserved"]
            ):
                risk_failures.append(run.id)
            left.append((case.id, base))
            right.append((case.id, cand))
        all_left.extend(left)
        all_right.extend(right)
        case_reports.append(
            {
                "id": case.id,
                "source": case.source,
                "at_sha": case.at_sha,
                "base_sha": case.base_sha,
                "matched_repeats": len(case.runs),
                "matched_run_ids": [run.id for run in case.runs],
                "risky": risky,
                "risk_override_failures": risk_failures,
                **comparison(left, right),
            }
        )
    report = {
        "variants": {"baseline": baseline, "candidate": candidate},
        "wall_time_model": "overhead + longest Finder + longest verifier",
        "cases": case_reports,
        **comparison(all_left, all_right),
    }
    report["gates"] = rollout_gates(report, min_repeats, max_token_pct, max_wall_pct)
    report["passed"] = all(gate["passed"] for gate in report["gates"].values())
    return report


def render_text(report: dict) -> str:
    variants = report["variants"]
    parts = [
        f"Controlled offline eval: {variants['baseline']} vs {variants['candidate']}",
        f"Modeled wall time: {report['wall_time_model']}",
    ]
    for section in [report, *report["cases"]]:
        parts += [
            f"\n{section.get('id', 'All selected cases')} ({section['baseline']['runs']} pairs)",
            f"{'Metric':<26} {'Baseline':>12} {'Candidate':>12} {'Delta':>12}",
        ]
        for key in (
            *COUNT_KEYS,
            *TOKEN_KEYS,
            "recall_rate",
            "precision",
            "fp_rate",
            "duplicate_rate",
            "mean_wall_time_ms",
            "cost_usd",
        ):
            values = [section[name].get(key) for name in ("baseline", "candidate", "delta")]
            rendered = [
                "—"
                if value is None
                else f"{value:.2%}"
                if key.endswith("rate") or key == "precision"
                else f"{value:g}"
                for value in values
            ]
            parts.append(f"{key:<26} " + " ".join(f"{value:>12}" for value in rendered))
        for arm in ("baseline", "candidate"):
            metrics = section[arm]
            if metrics["missed_bugs"]:
                parts.append(f"  {arm} misses: {metrics['missed_bugs']}")
            if metrics["missed_critical_bugs"]:
                parts.append(f"  {arm} critical misses: {metrics['missed_critical_bugs']}")
            if metrics["cost_usd"] is not None and not metrics["cost_usd_complete"]:
                parts.append(f"  {arm} USD subtotal has incomplete coverage")
    parts += [
        "\nPer-role token totals (all selected cases)",
        f"{'Role':<26} {'Baseline':>12} {'Candidate':>12} {'Delta':>12}",
    ]
    baseline_roles, candidate_roles = report["baseline"]["roles"], report["candidate"]["roles"]
    for role in sorted(baseline_roles.keys() | candidate_roles.keys()):
        base = baseline_roles.get(role, {}).get("total_tokens", 0)
        cand = candidate_roles.get(role, {}).get("total_tokens", 0)
        parts.append(f"{role:<26} {base:>12} {cand:>12} {cand - base:>12}")
    parts.append("\nRollout gates (offline replay)")
    for name, gate in report["gates"].items():
        status = "PASS" if gate["passed"] else "FAIL"
        parts.append(f"  {status} {name}: {gate['reason']}")
    parts.append(f"Overall: {'PASS' if report['passed'] else 'FAIL'}")
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, exit_on_error=False)
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES)
    parser.add_argument("--baseline", choices=VARIANTS, default="baseline")
    parser.add_argument("--candidate", choices=VARIANTS, default="candidate")
    parser.add_argument("--min-repeats", type=int, default=3)
    parser.add_argument("--filter", default="", help="only replay case IDs containing this text")
    parser.add_argument("--max-token-regression-pct", default="0")
    parser.add_argument("--max-wall-regression-pct", default="0")
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    parser.add_argument("--out", type=Path, help="also write the JSON report to this path")
    try:
        args = parser.parse_args(argv)
        if args.baseline == args.candidate:
            raise ValueError("baseline and candidate must be different configurations")
        if args.min_repeats < 1:
            raise ValueError("--min-repeats must be positive")
        thresholds = (Decimal(args.max_token_regression_pct), Decimal(args.max_wall_regression_pct))
        if not all(limit.is_finite() and limit >= 0 for limit in thresholds):
            raise ValueError("regression allowances must be finite nonnegative percentages")
        report = evaluate(
            load_cases(args.fixtures, args.filter),
            baseline=args.baseline,
            candidate=args.candidate,
            min_repeats=args.min_repeats,
            max_token_pct=Fraction(thresholds[0]),
            max_wall_pct=Fraction(thresholds[1]),
        )
        payload = json.dumps(report, indent=2, allow_nan=False)
        if args.out is not None:
            args.out.write_text(payload + "\n", encoding="utf-8")
        print(payload if args.json else render_text(report))
        return 0 if report["passed"] else 1
    except (argparse.ArgumentError, InvalidOperation, OSError, ValueError) as exc:
        print(f"controlled eval: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
