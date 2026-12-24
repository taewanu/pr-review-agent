"""Offline controlled comparison and rollout gate tests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parents[1] / "eval"
SCRIPT = EVAL_DIR / "controlled_eval.py"
FIXTURES = EVAL_DIR / "controlled_eval_fixtures.jsonl"

sys.path.insert(0, str(EVAL_DIR))
import controlled_eval  # noqa: E402


def cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def fixture(prefix):
    return next(
        row
        for line in FIXTURES.read_text().splitlines()
        if (row := json.loads(line))["id"].startswith(prefix)
    )


def write_fixture(tmp_path, case):
    path = tmp_path / "fixtures.jsonl"
    path.write_text(json.dumps(case) + "\n")
    return str(path)


def test_default_text_json_and_report_file(tmp_path):
    out = tmp_path / "report.json"
    text = cli("--out", str(out))
    assert text.returncode == 0, text.stderr
    assert "Baseline" in text.stdout and "Candidate" in text.stdout and "Delta" in text.stdout
    assert text.stdout.count("  PASS ") == 6
    result = cli("--json")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report == json.loads(out.read_text())
    assert report["passed"] is True
    cases = {case["id"]: case for case in report["cases"]}
    assert len(cases) == 5
    coverage = cases["pr-review-agent-152-coverage-zerodivision"]
    assert coverage["at_sha"] == "a2ce94e1bf91ba96364b447c2e318e3e9f30c38b"
    assert coverage["base_sha"] == "92191886a696bdb25c4502b894f273700060ad4a"
    assert coverage["candidate"]["recall_hits"] == 3
    assert cases["pr-review-agent-210-version-bump"]["candidate"]["total_findings"] == 0
    assert cases["pr-review-agent-210-version-bump"]["candidate"]["precision"] == 0
    labeled = cases["sounds-abroad-561-review-noise"]["candidate"]
    assert labeled["recall_hits"] == 9
    assert labeled["duplicates"] == 2
    assert labeled["false_positives"] == 3
    assert labeled["description_mismatches"] == 9
    assert labeled["total_findings"] == 23
    assert labeled["precision"] == pytest.approx(18 / 23)
    assert labeled["fp_rate"] == pytest.approx(3 / 23)
    assert labeled["duplicate_rate"] == pytest.approx(2 / 23)
    assert all(
        case["matched_run_ids"] == ["sample-1", "sample-2", "sample-3"] for case in cases.values()
    )
    assert report["baseline"]["runs"] == report["candidate"]["runs"] == 15
    assert report["candidate"]["missed_bugs"] == {}
    assert report["candidate"]["missed_critical_bugs"] == {}


def test_exact_usage_wall_time_and_deltas():
    result = cli("--json", "--filter", "152-coverage")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert len(report["cases"]) == 1
    base, cand, delta = (report[key] for key in ("baseline", "candidate", "delta"))
    assert base["total_tokens"] == 40578
    assert cand["total_tokens"] == 28332
    assert cand["uncached_tokens"] == 15732
    assert cand["cache_read_tokens"] == 12600
    assert cand["wall_time_ms"] == 23610
    assert cand["mean_wall_time_ms"] == 7870
    assert cand["cost_usd"] == pytest.approx(0.048)
    assert delta["cost_usd"] == pytest.approx(-0.024)
    assert delta["total_tokens"] == -12246
    assert delta["uncached_tokens"] == -9246
    assert delta["cache_read_tokens"] == -3000
    assert delta["wall_time_ms"] == -4500
    assert delta["mean_wall_time_ms"] == -1500
    assert delta["recall_rate"] == 0
    assert base["roles"]["intent"]["total_tokens"] == 12246
    assert "intent" not in cand["roles"]


def test_claude_token_counters_do_not_subtract_cache_reads():
    raw = controlled_eval.Usage(
        harness="claude",
        input_tokens=100,
        output_tokens=25,
        cache_read_input_tokens=60,
        cache_creation_input_tokens=10,
        elapsed_ms=250,
    )
    assert controlled_eval.normalize_usage("code", raw) == {
        "total_tokens": 195,
        "uncached_tokens": 125,
        "cache_read_tokens": 60,
        "elapsed_ms": 250,
        "cost_usd": None,
    }


def test_recall_regression_from_skipping_intent(tmp_path):
    case = fixture("pr-review-agent-152")
    case["pr_title"] = "Report coverage even when no files changed."
    for sample in case["runs"]:
        sample["finders"]["code"]["findings"] = []
        sample["finders"]["intent"]["findings"] = ["zero-files"]
        sample["verifiers"]["intent"] = sample["verifiers"].pop("code")
        sample["verifiers"]["intent"]["intent_quotes"] = {"zero-files": case["pr_title"]}
    result = cli("--fixtures", write_fixture(tmp_path, case), "--json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert not report["gates"]["no_recall_regression"]["passed"]
    assert report["baseline"]["recall_rate"] == 1
    assert report["candidate"]["recall_rate"] == 0
    assert report["delta"]["recall_rate"] == -1
    assert report["candidate"]["missed_bugs"] == {f"{case['id']}/zero-files": 3}


def test_critical_miss_fails_even_without_recall_regression(tmp_path):
    case = fixture("risky-policy")
    for sample in case["runs"]:
        sample["verifiers"]["security"]["drop"] = ["bad-average"]
    result = cli("--fixtures", write_fixture(tmp_path, case), "--json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["delta"]["recall_rate"] == 0
    assert report["candidate"]["missed_critical_bugs"] == {f"{case['id']}/bad-average": 3}
    assert not report["gates"]["no_recall_regression"]["passed"]
    assert report["gates"]["risk_overrides_preserved"]["passed"]


def test_commit_only_intent_quote_preserves_baseline_recall(tmp_path):
    case = fixture("pr-review-agent-152")
    requirement = "Report coverage even when no files changed."
    case["commit_messages"] = ["fix: coverage reporting\n\n" + requirement]
    for sample in case["runs"]:
        sample["finders"]["code"]["findings"] = []
        sample["finders"]["intent"]["findings"] = ["zero-files"]
        sample["verifiers"]["intent"] = sample["verifiers"].pop("code")
        sample["verifiers"]["intent"]["intent_quotes"] = {"zero-files": requirement}
    result = cli("--fixtures", write_fixture(tmp_path, case), "--json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["baseline"]["recall_hits"] == 3
    assert report["candidate"]["recall_hits"] == 0
    assert not report["gates"]["no_recall_regression"]["passed"]


def test_false_positive_and_duplicate_rate_can_regress(tmp_path):
    case = fixture("sounds-abroad")
    case["pr_title"] = case["pr_body"]
    case["pr_body"] = "N/A"
    result = cli("--fixtures", write_fixture(tmp_path, case), "--json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["delta"]["fp_rate"] > 0
    assert report["delta"]["duplicate_rate"] > 0
    assert not report["gates"]["fp_rate_within_bound"]["passed"]
    assert not report["gates"]["duplicate_rate_within_bound"]["passed"]
    assert report["gates"]["no_recall_regression"]["passed"]


def test_intent_verifier_requires_matching_frozen_claims(tmp_path):
    case = fixture("sounds-abroad")
    for sample in case["runs"]:
        quotes = sample["verifiers"]["intent"]["intent_quotes"]
        quotes.pop("5")
        quotes["6"] = "An unsupported requirement."
    result = cli("--fixtures", write_fixture(tmp_path, case), "--json")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["baseline"]["description_mismatches"] == 3
    assert report["candidate"]["description_mismatches"] == 3


@pytest.mark.parametrize(
    ("side", "line", "patch"),
    [
        (
            "old",
            1,
            "deleted file mode 100644\n--- a/example.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-guard()\n",
        ),
        ("file", None, "old mode 100755\nnew mode 100644\n"),
    ],
)
def test_verifier_keeps_old_line_and_file_evidence(tmp_path, side, line, patch):
    case = fixture("pr-review-agent-152")
    case["diff"] = "diff --git a/example.py b/example.py\n" + patch
    case["labels"][0].update(path="example.py", side=side, line=line)
    result = cli("--fixtures", write_fixture(tmp_path, case), "--json")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["baseline"]["recall_hits"] == report["candidate"]["recall_hits"] == 3


def test_github_linked_issue_metadata_activates_intent(tmp_path):
    case = fixture("pr-review-agent-152")
    case["pr_body"] = ""
    requirement = "Report coverage even when no files changed."
    case["linked_issues"] = [
        {"number": 431, "repository": {"owner": {"login": "taewanu"}, "name": "pr-review-agent"}},
        {"number": 432, "title": None, "body": requirement},
    ]
    for sample in case["runs"]:
        sample["finders"]["code"]["findings"] = []
        sample["finders"]["intent"]["findings"] = ["zero-files"]
        sample["verifiers"]["intent"] = sample["verifiers"].pop("code")
        sample["verifiers"]["intent"]["intent_quotes"] = {"zero-files": requirement}
    result = cli("--fixtures", write_fixture(tmp_path, case), "--json")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["candidate"]["recall_hits"] == 3
    assert report["candidate"]["roles"]["intent"]["calls"] == 3


@pytest.mark.parametrize("repeat_count", [0, 2])
def test_insufficient_matched_runs(tmp_path, repeat_count):
    case = fixture("pr-review-agent-210")
    case["runs"] = case["runs"][:repeat_count]
    result = cli("--fixtures", write_fixture(tmp_path, case), "--json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert not report["gates"]["matched_repeats_sufficient"]["passed"]
    assert report["cases"][0]["matched_repeats"] == repeat_count


def test_risky_fixture_preserves_security_and_full_verification(tmp_path):
    result = cli("--filter", "risky-policy", "--json")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["candidate"]["roles"]["verifier-code"]["calls"] == 3
    case = fixture("risky-policy")
    case["diff"] = case["diff"].replace("src/policy/", "src/reports/")
    for label in case["labels"]:
        label["path"] = label["path"].replace("src/policy/", "src/reports/")
    result = cli("--fixtures", write_fixture(tmp_path, case), "--json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert not report["gates"]["risk_overrides_preserved"]["passed"]
    assert report["cases"][0]["risk_override_failures"] == ["sample-1", "sample-2", "sample-3"]


@pytest.mark.parametrize(
    ("metric", "flag"),
    [
        ("input_tokens", "--max-token-regression-pct"),
        ("elapsed_ms", "--max-wall-regression-pct"),
    ],
)
def test_resource_regression_and_independent_allowances(tmp_path, metric, flag):
    case = fixture("standard-multifile")
    for sample in case["runs"]:
        record = sample["verifiers"]["code"]
        record["selective_usage"] = {**record["usage"], metric: record["usage"][metric] + 100}
    path = write_fixture(tmp_path, case)
    failure = cli("--fixtures", path, "--json")
    assert failure.returncode == 1, failure.stderr
    assert not json.loads(failure.stdout)["gates"]["cost_or_latency_improved"]["passed"]
    accepted = cli("--fixtures", path, flag, "2", "--json")
    assert accepted.returncode == 0, accepted.stderr
    assert json.loads(accepted.stdout)["gates"]["cost_or_latency_improved"]["passed"]


def test_swap_variants_and_report_reversed_delta():
    result = cli("--baseline", "candidate", "--candidate", "baseline", "--json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["variants"] == {"baseline": "candidate", "candidate": "baseline"}
    assert report["delta"]["total_tokens"] > 0


@pytest.mark.parametrize("over", [None, "input_tokens", "elapsed_ms"])
def test_resource_threshold_is_inclusive_and_exact(tmp_path, over):
    case = fixture("standard-multifile")
    for sample in case["runs"]:
        sample["overhead_ms"] = 0
        usage = {"harness": "codex", "input_tokens": 6000, "output_tokens": 0, "elapsed_ms": 6000}
        sample["finders"]["code"]["usage"] = usage
        verifier = sample["verifiers"]["code"]
        verifier["usage"] = usage
        verifier["selective_usage"] = {**usage, "input_tokens": 7560, "elapsed_ms": 7560}
        if over:
            verifier["selective_usage"][over] += 1
    result = cli(
        "--fixtures",
        write_fixture(tmp_path, case),
        "--max-token-regression-pct",
        "13",
        "--max-wall-regression-pct",
        "13",
        "--json",
    )
    assert result.returncode == (1 if over else 0), result.stderr
    report = json.loads(result.stdout)
    assert report["gates"]["cost_or_latency_improved"]["passed"] is (over is None)


@pytest.mark.parametrize(
    ("content", "error"),
    [("", "no matching cases"), ("no JSON", ":1:"), ("[]", ":1:"), ("{}", ":1:")],
)
def test_invalid_fixtures(tmp_path, content, error):
    path = tmp_path / "invalid.jsonl"
    path.write_text(content)
    result = cli("--fixtures", str(path), "--json")
    assert result.returncode == 1
    assert not result.stdout
    assert error in result.stderr
    assert "Traceback" not in result.stderr


def test_invalid_pair_data(tmp_path):
    case = fixture("pr-review-agent-152")
    case["runs"][2]["id"] = case["runs"][1]["id"]
    result = cli("--fixtures", write_fixture(tmp_path, case))
    assert result.returncode == 1
    assert "matched-run IDs must be unique" in result.stderr


@pytest.mark.parametrize("args", [("--min-repeats", "0"), ("--baseline", "unknown")])
def test_invalid_arguments_exit_one(args):
    result = cli(*args)
    assert result.returncode == 1
    assert "controlled eval:" in result.stderr


def test_missing_file_no_filter_match_or_unwritable_output(tmp_path):
    result = cli("--fixtures", str(tmp_path / "missing.jsonl"))
    assert result.returncode == 1
    assert "missing.jsonl" in result.stderr
    result = cli("--filter", "does-not-match")
    assert result.returncode == 1
    assert "no matching cases" in result.stderr
    result = cli("--out", str(tmp_path))
    assert result.returncode == 1
    assert "controlled eval:" in result.stderr
