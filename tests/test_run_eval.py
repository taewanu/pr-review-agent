"""Tests for the eval harness's pure helpers (eval/run_eval.py, #209 A1c).

Only the token-free helpers are covered: contract parsing, cost summing, judge-
reply JSON extraction, and the fixture_recall collapse policy. run_review/judge
spend tokens and are exercised by a real operator-triggered run, not here.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("run_eval", REPO_ROOT / "eval" / "run_eval.py")
run_eval = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_eval)


def test_parse_dryrun_contract_pulls_only_dryrun_lines():
    stdout = (
        "some log line\n"
        "dryrun_payload=/scratch/.pr-review-payload.json\n"
        "dryrun_count=3\n"
        "[pr-review-agent] unrelated=noise\n"
    )
    contract = run_eval.parse_dryrun_contract(stdout)
    assert contract == {
        "dryrun_payload": "/scratch/.pr-review-payload.json",
        "dryrun_count": "3",
    }


def test_parse_dryrun_contract_keeps_paths_with_equals():
    contract = run_eval.parse_dryrun_contract("dryrun_payload=/a/b=c.json\n")
    assert contract["dryrun_payload"] == "/a/b=c.json"


def test_sum_cost_adds_sidecars(tmp_path):
    (tmp_path / ".pr-review-raw.txt.cost").write_text("1.25")
    (tmp_path / ".pr-review-raw-perf.txt.cost").write_text("0.75")
    (tmp_path / "not-a-cost.txt").write_text("99")
    assert run_eval.sum_cost(tmp_path) == 2.0


def test_sum_cost_tolerates_empty_or_garbage(tmp_path):
    (tmp_path / "a.cost").write_text("")
    (tmp_path / "b.cost").write_text("nan-ish garbage")
    (tmp_path / "c.cost").write_text("0.5")
    assert run_eval.sum_cost(tmp_path) == 0.5


def test_sum_tokens_adds_sidecars(tmp_path):
    (tmp_path / ".pr-review-raw.txt.tokens").write_text("120000")
    (tmp_path / ".pr-review-raw-perf.txt.tokens").write_text("80000")
    (tmp_path / "not-a-token.txt").write_text("99")
    assert run_eval.sum_tokens(tmp_path) == 200000


def test_sum_tokens_tolerates_empty_or_garbage(tmp_path):
    (tmp_path / "a.tokens").write_text("")
    (tmp_path / "b.tokens").write_text("garbage")
    (tmp_path / "c.tokens").write_text("500")
    assert run_eval.sum_tokens(tmp_path) == 500


def test_sum_cost_is_unknown_when_no_agent_reported_one(tmp_path):
    # A harness that reports no cost must not read as a free review.
    assert run_eval.sum_cost(tmp_path) is None


def test_mean_cost_counts_only_runs_with_a_known_cost():
    assert run_eval.mean_cost([1.0, None, 3.0]) == 2.0
    assert run_eval.mean_cost([None, None]) is None
    assert run_eval.dollars(None) == "unknown"


def _put_claude_on_path(monkeypatch, bindir: Path) -> None:
    bindir.mkdir()
    (bindir / "claude").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.parametrize("harness", ["codex", "agy"])
def test_max_cost_refuses_to_run_when_the_harness_reports_no_cost(
    monkeypatch, capsys, tmp_path, harness
):
    # The cap could never trigger, so running would spend without the bound asked for.
    _put_claude_on_path(monkeypatch, tmp_path / "bin")
    monkeypatch.setenv("REVIEW_HARNESS", harness)

    def no_review(_fixture):
        raise AssertionError("a review ran despite an unenforceable cap")

    monkeypatch.setattr(run_eval, "run_review", no_review)
    assert run_eval.main(["--max-cost", "5"]) == 2
    assert "--max-cost" in capsys.readouterr().err


def test_no_review_runs_when_the_judge_cannot(monkeypatch, capsys, tmp_path):
    # A review spends before grading starts, so a judge missing at grading time
    # would waste the review it was meant to grade.
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    def no_review(_fixture):
        raise AssertionError("a review ran with no judge to grade it")

    monkeypatch.setattr(run_eval, "run_review", no_review)
    assert run_eval.main([]) == 2
    assert run_eval.main(["--check-judge"]) == 2
    assert "claude is not on PATH" in capsys.readouterr().err


def test_pr561_baseline_scores_human_labels():
    [fixture] = run_eval.load_fixtures(
        REPO_ROOT / "eval/labeled_fixtures.jsonl", "sounds-abroad-561"
    )
    baseline = [{**f, "body": f["summary"], "delivery": "anchored"} for f in fixture["findings"]]
    score = run_eval.score_labeled(fixture, baseline, list(range(1, 9)))
    assert score["bugs_found"] == score["bugs_expected"] == 3
    assert score["duplicate_count"] == score["overcall_count"] == 1
    assert (
        score["description_mismatches_found"] == score["description_mismatches_outside_note"] == 3
    )
    assert score["description_mismatches_in_note"] == score["unclassified_count"] == 0


def test_labeled_rerun_scores_distinct_bugs_and_summary_delivery(monkeypatch, tmp_path, capsys):
    _put_claude_on_path(monkeypatch, tmp_path / "bin")
    manifest = REPO_ROOT / "eval/labeled_fixtures.jsonl"
    [fixture] = run_eval.load_fixtures(manifest, "sounds-abroad-561")
    matches = [1, 7, 8, 3, 5, 6, None]
    findings = [
        {
            **label,
            "body": label["summary"],
            "delivery": "description_note" if label["id"] in (3, 5, 6) else "anchored",
        }
        for label in fixture["findings"]
        if label["id"] in matches
    ]
    findings += [{"body": "An unrelated finding.", "delivery": "anchored"}]
    payload = SimpleNamespace(
        returncode=0, stdout=json.dumps({"matches": [1, 3, 5, 6, 7, 8, None]})
    )
    monkeypatch.setattr(run_eval.subprocess, "run", lambda *args, **kwargs: payload)
    monkeypatch.setattr(
        run_eval,
        "run_review",
        lambda _fixture: {
            "ok": True,
            "findings": findings,
            "cost": None,
            "tokens": 0,
            "clone_holder": None,
        },
    )
    out = tmp_path / "scores.json"
    assert run_eval.main(["--fixtures", str(manifest), "--out", str(out)]) == 0
    [result] = json.loads(out.read_text())["results"]
    [score] = result["verdicts"]
    assert result["mode"] == "labeled"
    assert score["bugs_found"] == score["bugs_expected"] == 3
    assert score["duplicate_count"] == score["overcall_count"] == 0
    assert score["description_mismatches_in_note"] == 3
    assert score["description_mismatches_outside_note"] == 0
    assert score["unclassified_count"] == 1
    assert "bugs=3/3 duplicates=0 overcalls=0" in capsys.readouterr().err


def test_labeled_judge_excludes_invalid_matches(monkeypatch):
    [fixture] = run_eval.load_fixtures(
        REPO_ROOT / "eval/labeled_fixtures.jsonl", "sounds-abroad-561"
    )
    payload = SimpleNamespace(returncode=0, stdout='{"matches": [true]}')
    monkeypatch.setattr(run_eval.subprocess, "run", lambda *args, **kwargs: payload)
    assert run_eval.judge_labeled(fixture, [{"body": "A finding."}])["error"] is True


def test_the_config_record_reads_dotenv_dials_the_way_review_pr_sh_does(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("REVIEW_HARNESS=codex\nREVIEW_MODEL=example-model\nSKIP_EDITOR=1\n")
    config = run_eval.review_config_env({"REVIEW_EFFORT": "low"}, dotenv)
    # SKIP_EDITOR is read from the environment only, so .env does not set it.
    assert config == {
        "REVIEW_HARNESS": "codex",
        "REVIEW_MODEL": "example-model",
        "REVIEW_EFFORT": "low",
    }
    # The environment wins over .env, as it does for review-pr.sh.
    assert (
        run_eval.review_config_env({"REVIEW_HARNESS": "claude"}, dotenv)["REVIEW_HARNESS"]
        == "claude"
    )


def test_the_harness_is_resolved_the_way_review_pr_sh_resolves_it(monkeypatch):
    monkeypatch.setenv("REVIEW_HARNESS", "claude")
    assert run_eval.resolved_harness() == "claude"
    monkeypatch.setenv("REVIEW_HARNESS", "codex")
    assert run_eval.resolved_harness() == "codex"


def test_extract_json_object_from_fenced_reply():
    reply = 'Here is my verdict:\n```json\n{"caught": true, "matched_index": 1}\n```\n'
    assert run_eval.extract_json_object(reply) == {"caught": True, "matched_index": 1}


def test_extract_json_object_from_bare_reply():
    assert run_eval.extract_json_object('{"caught": false, "rationale": "x"}') == {
        "caught": False,
        "rationale": "x",
    }


def test_extract_json_object_raises_without_json():
    with pytest.raises(ValueError):
        run_eval.extract_json_object("no json here at all")


def test_fixture_recall_is_the_fraction_caught():
    verdicts = [
        {"caught": True},
        {"caught": False},
        {"caught": True},
        {"caught": True},
        {"caught": False},
    ]
    assert run_eval.fixture_recall(verdicts) == 0.6


def test_fixture_recall_all_and_none():
    assert run_eval.fixture_recall([{"caught": True}, {"caught": True}]) == 1.0
    assert run_eval.fixture_recall([{"caught": False}, {"caught": False}]) == 0.0


def test_fixture_recall_single_run():
    assert run_eval.fixture_recall([{"caught": True}]) == 1.0
    assert run_eval.fixture_recall([{"caught": False}]) == 0.0


def test_should_stop_for_cost_disabled_when_no_cap():
    assert run_eval.should_stop_for_cost(9999.0, None) is False


def test_should_stop_for_cost_under_cap():
    assert run_eval.should_stop_for_cost(12.0, 20.0) is False


def test_should_stop_for_cost_at_or_over_cap():
    assert run_eval.should_stop_for_cost(20.0, 20.0) is True
    assert run_eval.should_stop_for_cost(21.5, 20.0) is True


def test_fixture_recall_treats_missing_caught_as_false():
    # A judge verdict may lack "caught" (parse quirk); absent the error flag it
    # still counts as a miss. A failed *review* is marked error instead (below).
    assert run_eval.fixture_recall([{"rationale": "judge quirk"}, {"caught": True}]) == 0.5


def test_fixture_recall_excludes_errored_runs():
    # A review that never completed (timeout/crash, error=True) is dropped from
    # both numerator and denominator, not scored as a miss: 1 error + 1 caught is
    # full recall over the one run that actually ran.
    verdicts = [{"caught": True}, {"caught": False, "error": True}]
    assert run_eval.fixture_recall(verdicts) == 1.0


def test_fixture_recall_partial_error_keeps_valid_miss():
    # An error alongside a real miss scores the miss (0/1), not 0/2.
    verdicts = [{"caught": False}, {"caught": False, "error": True}]
    assert run_eval.fixture_recall(verdicts) == 0.0


def test_fixture_recall_all_errored_is_none():
    # Every run failed: recall is undefined, so the fixture is reported but left
    # out of the corpus mean rather than counted as a 0.
    assert run_eval.fixture_recall([{"error": True}, {"error": True}]) is None


def test_precision_fp_is_mean_judged_noise_count():
    # The score counts judged-noise findings, not every finding: a run whose three
    # findings were all ruled legitimate scores 0, same as a silent run.
    verdicts = [{"findings_count": 3, "noise_count": 0}, {"findings_count": 2, "noise_count": 2}]
    assert run_eval.precision_fp(verdicts) == 1.0


def test_precision_fp_excludes_errored_runs():
    # A failed review is dropped, not counted as zero noise (which would flatter the
    # score): 1 error + 1 run with 2 noisy findings scores 2.0, not 1.0.
    verdicts = [{"findings_count": 2, "noise_count": 2}, {"error": True}]
    assert run_eval.precision_fp(verdicts) == 2.0


def test_precision_fp_all_errored_is_none():
    assert run_eval.precision_fp([{"error": True}, {"error": True}]) is None


@pytest.mark.parametrize("findings", [[], [{"body": "A verified description correction."}]])
def test_run_review_scores_verified_findings_not_rendered_comments(tmp_path, monkeypatch, findings):
    verified = tmp_path / ".pr-review-findings.json"
    verified.write_text(json.dumps({"summary": "", "comments": findings}))
    stub = tmp_path / "review.sh"
    output = f"printf 'dryrun_findings=%s\\ndryrun_count=%s\\n' '{verified}' '{len(findings)}'\n"
    if findings:
        payload = tmp_path / ".pr-review-payload.json"
        payload.write_text(json.dumps({"body": findings[0]["body"], "comments": []}))
        output += f"printf 'dryrun_payload=%s\\n' '{payload}'\n"
    stub.write_text(output)
    monkeypatch.setattr(run_eval, "REVIEW_PR", stub)

    result = run_eval.run_review({"pr_url": "https://example/pull/1"})
    assert result["ok"]
    assert result["findings"] == findings
    assert result["count"] == len(findings)


def test_run_review_kills_a_review_over_the_wall_clock_ceiling(tmp_path, monkeypatch):
    # A review-pr.sh whose own timeout fails to reap its child (a fanout run's
    # stuck subagent hung the tree for an hour) must not hang the eval: the harness
    # enforces its own wall-clock ceiling, kills the process group, and records the
    # run as errored (ok=False, rc=-1), which fixture_recall then excludes.
    slow = tmp_path / "slow-review.sh"
    slow.write_text("#!/bin/bash\nsleep 60\n")
    slow.chmod(0o755)
    monkeypatch.setattr(run_eval, "REVIEW_PR", slow)
    monkeypatch.setattr(run_eval, "_REVIEW_TIMEOUT_SECONDS", 1)

    import time

    start = time.monotonic()
    # A full 40-character sha, the only shape review-pr.sh admits. The stub
    # replaces the script so the guard never runs here, which is exactly why the
    # fixture has to carry a shape that would survive it.
    result = run_eval.run_review(
        {
            "pr_url": "https://example/pull/1",
            "at_sha": "8f1d0134327fed8c52b90b6f399aae6808b15aba",
        }
    )
    elapsed = time.monotonic() - start

    assert result["ok"] is False
    assert result["rc"] == -1
    assert elapsed < 10  # killed near the 1s ceiling, not after sleep 60


@pytest.mark.parametrize(
    ("key", "flag", "mode"),
    [
        ("base_sha", "--base-sha", "code-only"),
        ("replay_snapshot", "--replay-snapshot", "frozen-intent"),
    ],
)
def test_run_review_passes_pinned_inputs_and_returns_provenance(
    tmp_path, monkeypatch, key, flag, mode
):
    stub = tmp_path / "review.sh"
    findings = tmp_path / "findings.json"
    findings.write_text('{"comments":[]}')
    provenance = {"mode": mode, "base_sha": "b" * 40, "head_sha": "a" * 40}
    (tmp_path / ".pr-review-replay.json").write_text(json.dumps(provenance))
    value = "b" * 40 if mode == "code-only" else str(tmp_path / "snapshot.json")
    stub.write_text(
        f'test "$1" = --at-sha && test "$2" = {"a" * 40} && '
        f'test "$3" = {flag} && test "$4" = "{value}" || exit 1\n'
        f"printf 'dryrun_findings=%s\\n' '{findings}'\n"
    )
    monkeypatch.setattr(run_eval, "REVIEW_PR", stub)
    result = run_eval.run_review(
        {"pr_url": "https://example/pull/1", "at_sha": "a" * 40, key: value}
    )
    assert result["ok"]
    assert result["replay"] == provenance


def test_summarize_finding_carries_the_score_and_its_reason():
    # The per-PR clone is deleted after every review, so a field absent from this
    # summary cannot be read back off a results file at all (#302).
    summary = run_eval.summarize_finding(
        {
            "path": "daemon/poll.sh",
            "line": 118,
            "confidence": 72,
            "verification_gap": "no caller found reaching the branch",
            "body": "**The guard trusts a code the resume path can desync.**\n\n- one\n- two",
        }
    )
    assert summary["confidence"] == 72
    assert summary["verification_gap"] == "no caller found reaching the branch"
    assert summary["claim"] == "**The guard trusts a code the resume path can desync.**"


def test_summarize_finding_tolerates_a_finding_with_no_reason():
    # The field is optional at the schema, so the summarizer cannot assume it.
    summary = run_eval.summarize_finding({"path": "a.py", "line": 1, "confidence": 88})
    assert summary["verification_gap"] is None
    assert summary["claim"] == ""


@pytest.mark.parametrize("raw", [True, False, None, "1", 1.0, -1, 3])
def test_matched_index_rejects_anything_that_is_not_an_index(raw):
    # One normalisation feeds both the recording guard and the `others` filter,
    # so a reply that records nothing cannot also drop a finding from grading.
    # `bool` is an `int` here, which is how `true` came to select findings[1].
    assert run_eval.matched_index(raw, 3) is None


@pytest.mark.parametrize("raw", [0, 1, 2])
def test_matched_index_passes_a_real_index_through(raw):
    assert run_eval.matched_index(raw, 3) == raw
