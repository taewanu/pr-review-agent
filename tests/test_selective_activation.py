"""Offline tests for selective Intent gating and selective vs shadow verification."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "eval" / "selective_activation.py"
FIXTURES = REPO_ROOT / "eval" / "selective_activation_fixtures.jsonl"

sys.path.insert(0, str(REPO_ROOT / "eval"))
import selective_activation  # noqa: E402


def test_default_corpus_measures_intent_gating_without_recall_loss():
    report = selective_activation.run_comparison(FIXTURES, mode="intent")
    summary = report["intent_gating"]["summary"]
    assert summary["cases_total"] == 5
    assert summary["no_requirement_cases"] == 3
    assert summary["actionable_requirement_cases"] == 2
    assert summary["no_requirement_legacy_intent_runs"] == 3
    assert summary["no_requirement_gated_intent_runs"] == 0
    assert summary["no_requirement_intent_unique_recall"] == 0
    assert summary["actionable_intent_unique_recall"] == 2
    assert summary["gated_recall_hits"] == summary["expected_bugs_total"] == 5
    assert summary["false_negative_skips"] == 0
    assert summary["risk_overrides_preserved"] is True
    assert summary["total_tokens_saved"] > 0
    assert summary["uncached_tokens_saved"] > 0
    assert summary["elapsed_ms_saved"] > 0


def test_default_corpus_compares_selective_vs_shadow_verification_including_jsts():
    report = selective_activation.run_comparison(FIXTURES, mode="verification")
    summary = report["verification_comparison"]["summary"]
    cases = {c["id"]: c for c in report["verification_comparison"]["cases"]}

    assert summary["cases_total"] == 5
    assert summary["js_ts_cases"] == 4
    assert summary["shadow_recall_hits"] == summary["selective_recall_hits"] == 3
    assert summary["rejected_true_findings"] == 0
    assert summary["false_positives_removed_pre_verifier"] == 2
    assert summary["verifier_calls_shadow"] == 5
    assert summary["verifier_calls_selective"] == 4
    assert summary["verifier_calls_skipped"] == 1
    assert summary["all_final_findings_match"] is True
    assert summary["total_tokens_saved"] > 0
    assert summary["uncached_tokens_saved"] > 0
    assert summary["elapsed_ms_saved"] > 0

    jsts_only = cases["verify-jsts-contradicted-nit-only"]
    assert jsts_only["contradicted_indices"] == [0]
    assert jsts_only["verifier_calls_skipped"] == 1
    assert jsts_only["total_tokens_saved"] == 18400
    assert jsts_only["elapsed_ms_saved"] == 7800

    jsts_mixed = cases["verify-jsts-mixed-bug-and-contradicted-nit"]
    assert jsts_mixed["contradicted_indices"] == [0]
    assert jsts_mixed["verify_indices"] == [1]
    assert jsts_mixed["selective_recall_hits"] == 1
    assert jsts_mixed["total_tokens_saved"] == 6900

    assert cases["verify-python-real-bug"]["contradicted_indices"] == []
    assert cases["verify-jsts-risky-forces-verification"]["contradicted_indices"] == []
    assert cases["verify-jsts-uncertain-and-crossfile"]["contradicted_indices"] == []


def test_cli_json_and_text_modes_succeed_on_default_fixtures():
    json_run = subprocess.run(
        [sys.executable, str(SCRIPT), "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json_run.stderr == ""
    payload = json.loads(json_run.stdout)
    assert "intent_gating" in payload
    assert "verification_comparison" in payload

    text_run = subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "=== Intent Finder Gating (Offline) ===" in text_run.stdout
    assert "=== Selective vs Shadow Verification (Offline) ===" in text_run.stdout


def test_cli_exits_nonzero_on_intent_false_negative_skip(tmp_path):
    fixture = {
        "id": "synthetic-fn-skip",
        "kind": "intent_gating",
        "language": "python",
        "has_actionable_requirement": False,
        "diff": "diff --git a/a.py b/a.py\n--- a/a.py\n+++ a/a.py\n@@ -1 +1 @@\n-x\n+y\n",
        "pr_body": "minor cleanup",
        "linked_issues": [],
        "expected_risky": False,
        "expected_bugs": [{"id": "unique-intent", "path": "a.py", "line": 1}],
        "role_runs": {
            "code": {"findings": []},
            "intent": {"findings": [{"bug_id": "unique-intent", "path": "a.py", "line": 1}]},
        },
    }
    path = tmp_path / "fn.jsonl"
    path.write_text(json.dumps(fixture) + "\n", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--fixtures", str(path), "--mode", "intent", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert json.loads(completed.stdout)["intent_gating"]["summary"]["false_negative_skips"] == 1


def test_cli_exits_nonzero_if_selective_verification_drops_true_finding(tmp_path):
    # A pathological case where the contradicted nit itself was labeled as a true finding
    # and kept by shadow verifier: the harness must flag rejected_true_findings and exit 1.
    fixture = {
        "id": "synthetic-true-drop",
        "kind": "verification_comparison",
        "language": "js_ts",
        "risky": False,
        "diff": (
            "diff --git a/src/settings.ts b/src/settings.ts\n"
            "--- a/src/settings.ts\n"
            "+++ b/src/settings.ts\n"
            "@@ -4 +4 @@\n"
            "-const feature_enabled = true;\n"
            "+const feature_enabled = false;\n"
        ),
        "author": {
            "summary": "Claim.",
            "comments": [
                {
                    "bug_id": "labeled-bug",
                    "path": "src/settings.ts",
                    "line": 4,
                    "severity": "nit",
                    "type": "bug",
                    "body": "**`feature_enabled` is set to `true`.**",
                    "quote": "const feature_enabled = false;",
                    "finder": "code",
                    "verification_gap": "The changed line was verified in the reviewed diff.",
                }
            ],
        },
        "expected_bugs": [{"id": "labeled-bug", "path": "src/settings.ts", "line": 4}],
        "shadow_verifier_batches": [
            {
                "finder": "code",
                "summary": "Kept.",
                "decisions": [
                    {
                        "index": 0,
                        "action": "keep",
                        "changed_path": {
                            "path": "src/settings.ts",
                            "side": "new",
                            "line": 4,
                            "reason": "Synthetic.",
                        },
                    }
                ],
                "usage": {
                    "input_tokens": 1000,
                    "output_tokens": 100,
                    "cache_read_input_tokens": 500,
                    "elapsed_ms": 500,
                },
            }
        ],
    }
    path = tmp_path / "drop.jsonl"
    path.write_text(json.dumps(fixture) + "\n", encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--fixtures",
            str(path),
            "--mode",
            "verification",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    summary = json.loads(completed.stdout)["verification_comparison"]["summary"]
    assert summary["rejected_true_findings"] == 1


def test_unrelated_finding_on_same_line_does_not_credit_expected_bug():
    expected = [{"id": "real-bug", "path": "src/a.ts", "line": 4}]
    unrelated = [
        {"path": "src/a.ts", "line": 4},
        {"bug_id": None, "path": "src/a.ts", "line": 4},
        {"bug_id": "other-bug", "path": "src/a.ts", "line": 4},
    ]
    assert selective_activation._matched_bug_ids(unrelated, expected) == set()
    assert selective_activation._matched_bug_ids(
        [{"bug_id": "real-bug", "path": "src/a.ts", "line": 4}], expected
    ) == {"real-bug"}


def test_verification_replay_forwards_intent_text_for_missing_requirement_quotes():
    case = {
        "id": "intent-missing-req",
        "kind": "verification_comparison",
        "language": "python",
        "risky": False,
        "intent_text": "Return 0.0 when total is zero so empty PRs report zero coverage.",
        "require_intent_quote": True,
        "diff": (
            "diff --git a/daemon/coverage.py b/daemon/coverage.py\n"
            "--- a/daemon/coverage.py\n"
            "+++ b/daemon/coverage.py\n"
            "@@ -7,2 +7,3 @@\n"
            " def coverage_percent(reviewed: int, total: int) -> float:\n"
            "+    return 100.0 if total == 0 else reviewed / total * 100\n"
        ),
        "author": {
            "summary": "Missing requirement.",
            "comments": [
                {
                    "bug_id": "wrong-empty-default",
                    "path": "daemon/coverage.py",
                    "line": 8,
                    "severity": "important",
                    "type": "intent",
                    "body": (
                        "**Empty total returns 100.0 instead of 0.0.** "
                        "Return 0.0 when total is zero."
                    ),
                    "quote": "return 100.0 if total == 0 else reviewed / total * 100",
                    "finder": "intent",
                    "verification_gap": "The changed line was verified in the reviewed diff.",
                }
            ],
        },
        "expected_bugs": [{"id": "wrong-empty-default", "path": "daemon/coverage.py", "line": 8}],
        "shadow_verifier_batches": [
            {
                "finder": "intent",
                "summary": "Confirmed intent mismatch.",
                "decisions": [
                    {
                        "index": 0,
                        "action": "keep",
                        "missing_requirement": "Return 0.0 when total is zero",
                    }
                ],
                "usage": {
                    "input_tokens": 1000,
                    "output_tokens": 100,
                    "cache_read_input_tokens": 500,
                    "elapsed_ms": 500,
                },
            }
        ],
    }
    result = selective_activation.evaluate_verification_case(case)
    assert result["shadow_recall_hits"] == 1
    assert result["selective_recall_hits"] == 1
    assert result["final_findings_match"] is True


def test_cli_exits_nonzero_when_no_fixtures_match_mode(tmp_path):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--fixtures", str(empty), "--mode", "verification"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "no 'verification_comparison' fixtures found" in completed.stderr
