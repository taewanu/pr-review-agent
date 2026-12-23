#!/usr/bin/env python3
"""Offline measurement for selective Intent gating and selective vs shadow verification."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DAEMON_DIR = REPO_ROOT / "daemon"
if str(DAEMON_DIR) not in sys.path:
    sys.path.insert(0, str(DAEMON_DIR))

import apply_edits  # noqa: E402
import review_reflection  # noqa: E402
import route_diff  # noqa: E402
from anchor_findings import Diff  # noqa: E402

DEFAULT_FIXTURES = Path(__file__).resolve().with_name("selective_activation_fixtures.jsonl")


def legacy_has_intent_input(body: str, linked_issue_count: int) -> bool:
    """Previous Intent Finder gate: any non-comment text or linked issue."""
    return linked_issue_count > 0 or bool(re.sub(r"<!--.*?-->", "", body, flags=re.S).strip())


def _usage_totals(usage: dict[str, Any] | None) -> tuple[int, int, int]:
    """Return (total_tokens, uncached_tokens, elapsed_ms) for one role usage dict."""
    if not isinstance(usage, dict):
        return 0, 0, 0
    input_tokens = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    elapsed_ms = int(usage.get("elapsed_ms") or 0)
    total_tokens = input_tokens + output_tokens
    uncached_tokens = max(input_tokens - cache_read, 0) + output_tokens
    return total_tokens, uncached_tokens, elapsed_ms


def _matched_bug_ids(
    findings: list[dict[str, Any]],
    expected_bugs: list[dict[str, Any]],
) -> set[str]:
    expected_by_id = {bug["id"] for bug in expected_bugs if isinstance(bug.get("id"), str)}
    matched: set[str] = set()
    for finding in findings:
        bug_id = finding.get("bug_id")
        if isinstance(bug_id, str) and bug_id in expected_by_id:
            matched.add(bug_id)
    return matched


def evaluate_intent_case(case: dict[str, Any]) -> dict[str, Any]:
    diff_text = case.get("diff", "")
    body = case.get("pr_body", "")
    linked_issues = case.get("linked_issues")
    issue_list = linked_issues if isinstance(linked_issues, list) else []
    model_risky = bool(case.get("model_risky", False))
    expected_bugs = case.get("expected_bugs") or []
    role_runs = case.get("role_runs") or {}

    legacy_run_intent = legacy_has_intent_input(body, len(issue_list))
    route = route_diff.route_pr(
        diff_text,
        body,
        len(issue_list),
        linked_issues=issue_list,
        model_risky=model_risky,
    )
    gated_run_intent = bool(route["run_intent_finder"])

    non_intent_roles = ["code"]
    if route["run_security_finder"]:
        non_intent_roles.append("security")
    non_intent_findings = [
        finding
        for role in non_intent_roles
        for finding in (role_runs.get(role) or {}).get("findings", [])
    ]
    intent_findings = list((role_runs.get("intent") or {}).get("findings", []))

    non_intent_hits = _matched_bug_ids(non_intent_findings, expected_bugs)
    intent_hits = _matched_bug_ids(intent_findings, expected_bugs)
    intent_unique_hits = sorted(intent_hits - non_intent_hits)

    legacy_hits = non_intent_hits | (intent_hits if legacy_run_intent else set())
    gated_hits = non_intent_hits | (intent_hits if gated_run_intent else set())

    intent_tokens, intent_uncached, intent_ms = _usage_totals(
        (role_runs.get("intent") or {}).get("usage")
    )
    v_tokens, v_uncached, v_ms = _usage_totals(
        (role_runs.get("verifier-intent") or {}).get("usage")
    )
    skipped_vs_legacy = legacy_run_intent and not gated_run_intent
    tokens_saved = (intent_tokens + v_tokens) if skipped_vs_legacy else 0
    uncached_saved = (intent_uncached + v_uncached) if skipped_vs_legacy else 0
    elapsed_ms_saved = (intent_ms + v_ms) if skipped_vs_legacy else 0

    expected_risky = case.get("expected_risky")
    risk_override_preserved = expected_risky is None or (
        bool(route["risky"]) is bool(expected_risky)
        and bool(route["run_security_finder"]) is bool(expected_risky)
        and int(route["code_finder_models"]) == (2 if expected_risky else 1)
    )

    return {
        "id": case["id"],
        "language": case.get("language", "unknown"),
        "has_actionable_requirement": bool(case.get("has_actionable_requirement", False)),
        "legacy_run_intent": legacy_run_intent,
        "gated_run_intent": gated_run_intent,
        "intent_reason": route["intent_reason"],
        "risky": route["risky"],
        "risk_override_preserved": risk_override_preserved,
        "expected_bugs_total": len(expected_bugs),
        "legacy_recall_hits": len(legacy_hits),
        "gated_recall_hits": len(gated_hits),
        "intent_unique_bugs_found": intent_unique_hits,
        "intent_added_recall": bool(intent_unique_hits),
        "false_negative_skip": bool(intent_unique_hits) and not gated_run_intent,
        "total_tokens_saved": tokens_saved,
        "uncached_tokens_saved": uncached_saved,
        "elapsed_ms_saved": elapsed_ms_saved,
    }


def evaluate_intent_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    results = [evaluate_intent_case(case) for case in cases]
    no_req = [r for r in results if not r["has_actionable_requirement"]]
    with_req = [r for r in results if r["has_actionable_requirement"]]
    return {
        "cases": results,
        "summary": {
            "cases_total": len(results),
            "no_requirement_cases": len(no_req),
            "actionable_requirement_cases": len(with_req),
            "no_requirement_legacy_intent_runs": sum(1 for r in no_req if r["legacy_run_intent"]),
            "no_requirement_gated_intent_runs": sum(1 for r in no_req if r["gated_run_intent"]),
            "no_requirement_intent_unique_recall": sum(
                len(r["intent_unique_bugs_found"]) for r in no_req
            ),
            "actionable_intent_unique_recall": sum(
                len(r["intent_unique_bugs_found"]) for r in with_req
            ),
            "expected_bugs_total": sum(r["expected_bugs_total"] for r in results),
            "legacy_recall_hits": sum(r["legacy_recall_hits"] for r in results),
            "gated_recall_hits": sum(r["gated_recall_hits"] for r in results),
            "false_negative_skips": sum(1 for r in results if r["false_negative_skip"]),
            "risk_overrides_preserved": all(r["risk_override_preserved"] for r in results),
            "total_tokens_saved": sum(r["total_tokens_saved"] for r in results),
            "uncached_tokens_saved": sum(r["uncached_tokens_saved"] for r in results),
            "elapsed_ms_saved": sum(r["elapsed_ms_saved"] for r in results),
        },
    }


def _to_editor_payload(batch: dict[str, Any]) -> apply_edits.EditorPayload:
    raw = (
        "```json\n"
        + json.dumps({"summary": batch.get("summary", ""), "decisions": batch.get("decisions", [])})
        + "\n```"
    )
    return apply_edits._parse_edits(raw)


def _remap_batch_for_selective(
    batch: dict[str, Any],
    index_map: dict[int, int],
) -> apply_edits.EditorPayload | None:
    remapped = []
    for decision in batch.get("decisions", []):
        old_idx = decision["index"]
        if old_idx not in index_map:
            continue
        new_decision = dict(decision)
        new_decision["index"] = index_map[old_idx]
        if "merge_indices" in new_decision and isinstance(new_decision["merge_indices"], list):
            new_decision["merge_indices"] = [
                index_map[idx] for idx in new_decision["merge_indices"] if idx in index_map
            ]
        remapped.append(new_decision)
    if not remapped:
        return None
    return _to_editor_payload({"summary": batch.get("summary", ""), "decisions": remapped})


def evaluate_verification_case(case: dict[str, Any]) -> dict[str, Any]:
    diff_text = case["diff"]
    diff = Diff.parse(diff_text)
    author = case["author"]
    risky = bool(case.get("risky", False))
    expected_bugs = case.get("expected_bugs") or []
    shadow_batches_raw = case.get("shadow_verifier_batches") or []
    intent_text = case.get("intent_text") or case.get("intent") or ""
    require_intent_quote = bool(case.get("require_intent_quote", False))

    # Shadow arm: verify all candidates, then run review_reflection on the decisions.
    shadow_payloads = [_to_editor_payload(batch) for batch in shadow_batches_raw]
    with contextlib.redirect_stderr(io.StringIO()):
        shadow_result = apply_edits.apply_edits(
            author,
            shadow_payloads,
            diff=diff,
            intent_text=intent_text,
            require_intent_quote=require_intent_quote,
        )
    shadow_reflection = review_reflection.reflect(
        author, diff_text, risky=risky, edits=shadow_payloads
    )
    shadow_tokens = 0
    shadow_uncached = 0
    shadow_ms = 0
    for batch in shadow_batches_raw:
        t, u, ms = _usage_totals(batch.get("usage"))
        shadow_tokens += t
        shadow_uncached += u
        shadow_ms += ms

    # Selective arm: run review_reflection first, filter contradicted indices before verification.
    selective_plan = review_reflection.reflect(author, diff_text, risky=risky)
    verify_indices = list(selective_plan["verify_indices"])
    contradicted_indices = list(selective_plan["contradicted_indices"])
    index_map = {old_idx: new_idx for new_idx, old_idx in enumerate(verify_indices)}

    selected_comments = [author["comments"][idx] for idx in verify_indices]
    selected_author = {
        **author,
        "summary": "" if contradicted_indices else author.get("summary", ""),
        "comments": selected_comments,
    }

    selective_payloads: list[apply_edits.EditorPayload] = []
    selective_tokens = 0
    selective_uncached = 0
    selective_ms = 0
    for batch in shadow_batches_raw:
        remapped = _remap_batch_for_selective(batch, index_map)
        if remapped is None:
            continue
        selective_payloads.append(remapped)
        batch_original_indices = {d["index"] for d in batch.get("decisions", [])}
        batch_filtered = bool(batch_original_indices.intersection(contradicted_indices))
        usage_spec = (
            batch.get("selective_usage")
            if batch_filtered and isinstance(batch.get("selective_usage"), dict)
            else batch.get("usage")
        )
        t, u, ms = _usage_totals(usage_spec)
        selective_tokens += t
        selective_uncached += u
        selective_ms += ms

    if selected_comments:
        with contextlib.redirect_stderr(io.StringIO()):
            selective_result = apply_edits.apply_edits(
                selected_author,
                selective_payloads,
                diff=diff,
                intent_text=intent_text,
                require_intent_quote=require_intent_quote,
            )
    else:
        selective_result = {"summary": "", "comments": []}

    shadow_hits = _matched_bug_ids(shadow_result.get("comments", []), expected_bugs)
    selective_hits = _matched_bug_ids(selective_result.get("comments", []), expected_bugs)
    rejected_true = sorted(shadow_hits - selective_hits)

    return {
        "id": case["id"],
        "language": case.get("language", "unknown"),
        "risky": risky,
        "candidates_total": len(author.get("comments", [])),
        "contradicted_indices": contradicted_indices,
        "verify_indices": verify_indices,
        "kept_by_verifier_in_shadow": shadow_reflection["kept_by_verifier"],
        "shadow_kept_count": len(shadow_result.get("comments", [])),
        "selective_kept_count": len(selective_result.get("comments", [])),
        "final_findings_match": shadow_result.get("comments", [])
        == selective_result.get("comments", []),
        "expected_bugs_total": len(expected_bugs),
        "shadow_recall_hits": len(shadow_hits),
        "selective_recall_hits": len(selective_hits),
        "rejected_true_findings": rejected_true,
        "false_positives_removed_pre_verifier": len(contradicted_indices) - len(rejected_true),
        "verifier_calls_shadow": len(shadow_batches_raw),
        "verifier_calls_selective": len(selective_payloads),
        "verifier_calls_skipped": len(shadow_batches_raw) - len(selective_payloads),
        "shadow_total_tokens": shadow_tokens,
        "selective_total_tokens": selective_tokens,
        "total_tokens_saved": shadow_tokens - selective_tokens,
        "shadow_uncached_tokens": shadow_uncached,
        "selective_uncached_tokens": selective_uncached,
        "uncached_tokens_saved": shadow_uncached - selective_uncached,
        "shadow_elapsed_ms": shadow_ms,
        "selective_elapsed_ms": selective_ms,
        "elapsed_ms_saved": shadow_ms - selective_ms,
        "reflection_elapsed_ms": selective_plan["elapsed_ms"],
    }


def evaluate_verification_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    results = [evaluate_verification_case(case) for case in cases]
    js_ts = [r for r in results if r["language"] == "js_ts"]
    return {
        "cases": results,
        "summary": {
            "cases_total": len(results),
            "js_ts_cases": len(js_ts),
            "expected_bugs_total": sum(r["expected_bugs_total"] for r in results),
            "shadow_recall_hits": sum(r["shadow_recall_hits"] for r in results),
            "selective_recall_hits": sum(r["selective_recall_hits"] for r in results),
            "rejected_true_findings": sum(len(r["rejected_true_findings"]) for r in results),
            "false_positives_removed_pre_verifier": sum(
                r["false_positives_removed_pre_verifier"] for r in results
            ),
            "verifier_calls_shadow": sum(r["verifier_calls_shadow"] for r in results),
            "verifier_calls_selective": sum(r["verifier_calls_selective"] for r in results),
            "verifier_calls_skipped": sum(r["verifier_calls_skipped"] for r in results),
            "total_tokens_saved": sum(r["total_tokens_saved"] for r in results),
            "uncached_tokens_saved": sum(r["uncached_tokens_saved"] for r in results),
            "elapsed_ms_saved": sum(r["elapsed_ms_saved"] for r in results),
            "all_final_findings_match": all(r["final_findings_match"] for r in results),
        },
    }


def load_fixtures(path: Path) -> list[dict[str, Any]]:
    cases = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        cases.append(json.loads(line))
    return cases


def run_comparison(fixtures_path: Path, *, mode: str = "all") -> dict[str, Any]:
    fixtures = load_fixtures(fixtures_path)
    report: dict[str, Any] = {"fixtures": str(fixtures_path), "mode": mode}
    if mode in ("all", "intent"):
        intent_cases = [item for item in fixtures if item.get("kind") == "intent_gating"]
        if not intent_cases:
            raise ValueError(f"no 'intent_gating' fixtures found in {fixtures_path}")
        report["intent_gating"] = evaluate_intent_cases(intent_cases)
    if mode in ("all", "verification"):
        verify_cases = [item for item in fixtures if item.get("kind") == "verification_comparison"]
        if not verify_cases:
            raise ValueError(f"no 'verification_comparison' fixtures found in {fixtures_path}")
        report["verification_comparison"] = evaluate_verification_cases(verify_cases)
    return report


def render_text(report: dict[str, Any]) -> str:
    lines: list[str] = []
    if "intent_gating" in report:
        ig = report["intent_gating"]
        s = ig["summary"]
        lines.append("=== Intent Finder Gating (Offline) ===")
        lines.append(
            f"cases={s['cases_total']} no_requirement={s['no_requirement_cases']} "
            f"actionable={s['actionable_requirement_cases']} "
            f"no_req_intent_unique_recall={s['no_requirement_intent_unique_recall']} "
            f"recall={s['gated_recall_hits']}/{s['expected_bugs_total']} "
            f"(legacy {s['legacy_recall_hits']}/{s['expected_bugs_total']}) "
            f"false_negative_skips={s['false_negative_skips']} "
            f"risk_overrides_preserved={s['risk_overrides_preserved']}"
        )
        lines.append(
            f"savings: total_tokens={s['total_tokens_saved']} "
            f"uncached_tokens={s['uncached_tokens_saved']} "
            f"elapsed_ms={s['elapsed_ms_saved']}"
        )
        for case in ig["cases"]:
            lines.append(
                f"  - {case['id']} [{case['language']}]: legacy_intent={case['legacy_run_intent']} "
                f"gated_intent={case['gated_run_intent']} ({case['intent_reason']}) "
                f"recall={case['gated_recall_hits']}/{case['expected_bugs_total']} "
                f"tokens_saved={case['total_tokens_saved']} ms_saved={case['elapsed_ms_saved']}"
            )
    if "verification_comparison" in report:
        vc = report["verification_comparison"]
        s = vc["summary"]
        if lines:
            lines.append("")
        lines.append("=== Selective vs Shadow Verification (Offline) ===")
        lines.append(
            f"cases={s['cases_total']} js_ts={s['js_ts_cases']} "
            f"recall={s['selective_recall_hits']}/{s['expected_bugs_total']} "
            f"(shadow {s['shadow_recall_hits']}/{s['expected_bugs_total']}) "
            f"rejected_true={s['rejected_true_findings']} "
            f"fp_removed_pre_verifier={s['false_positives_removed_pre_verifier']} "
            f"verifier_calls={s['verifier_calls_selective']}/{s['verifier_calls_shadow']} "
            f"(skipped={s['verifier_calls_skipped']})"
        )
        lines.append(
            f"savings: total_tokens={s['total_tokens_saved']} "
            f"uncached_tokens={s['uncached_tokens_saved']} "
            f"elapsed_ms={s['elapsed_ms_saved']} "
            f"findings_match={s['all_final_findings_match']}"
        )
        for case in vc["cases"]:
            lines.append(
                f"  - {case['id']} [{case['language']}] risky={case['risky']}: "
                f"contradicted={case['contradicted_indices']} "
                f"calls={case['verifier_calls_selective']}/{case['verifier_calls_shadow']} "
                f"recall={case['selective_recall_hits']}/{case['expected_bugs_total']} "
                f"tokens_saved={case['total_tokens_saved']} ms_saved={case['elapsed_ms_saved']}"
            )
    return "\n".join(lines)


def _has_regression(report: dict[str, Any]) -> bool:
    if "intent_gating" in report:
        s = report["intent_gating"]["summary"]
        if s["false_negative_skips"] > 0 or not s["risk_overrides_preserved"]:
            return True
    if "verification_comparison" in report:
        s = report["verification_comparison"]["summary"]
        if s["rejected_true_findings"] > 0:
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES)
    parser.add_argument("--mode", choices=("all", "intent", "verification"), default="all")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        report = run_comparison(args.fixtures, mode=args.mode)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render_text(report))
    return 1 if _has_regression(report) else 0


if __name__ == "__main__":
    raise SystemExit(main())
