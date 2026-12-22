"""Tests for daemon/merge_findings.py (ADR 0023, #353).

Covers: union across an arbitrary number of Finder payloads without dedup
(dedup moved to the Verifier in #353), Finder-type stamping on every finding,
the post-merge confidence gate, and cap truncation (by severity then confidence)
in place of a single-payload hard-fail."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

MERGE_PATH = Path(__file__).resolve().parent.parent / "daemon" / "merge_findings.py"
_spec = importlib.util.spec_from_file_location("merge_findings", MERGE_PATH)
assert _spec is not None and _spec.loader is not None
merge_findings = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(merge_findings)

ExtractError = merge_findings.ExtractError


def _wrap(payload: dict) -> str:
    return f"lens prose\n\n```json\n{json.dumps(payload)}\n```\n"


def _finding(**overrides) -> dict:
    f = {
        "path": "src/main.py",
        "line": 42,
        "severity": "important",
        "type": "bug",
        "body": "**Diverging state.** The row and rank disagree while browsing.",
    }
    f.update(overrides)
    return f


def _lens(*findings: dict, summary: str = "lens summary") -> str:
    return _wrap({"summary": summary, "comments": list(findings)})


@pytest.fixture(autouse=True)
def _default_threshold(monkeypatch):
    monkeypatch.delenv("CONFIDENCE_THRESHOLD", raising=False)  # gate runs at its default


def _below_gate() -> int:
    return merge_findings.extract_json.DEFAULT_CONFIDENCE_THRESHOLD - 10


def _above_gate() -> int:
    return merge_findings.extract_json.DEFAULT_CONFIDENCE_THRESHOLD + 10


def test_union_distinct_locations_keeps_all():
    a = _lens(_finding(line=10, confidence=90))
    b = _lens(_finding(line=20, path="src/other.py", confidence=90))
    merged = merge_findings.merge([a, b], labels=["code", "intent"])
    locations = {(c.path, c.line, c.finder) for c in merged.comments}
    assert locations == {("src/main.py", 10, "code"), ("src/other.py", 20, "intent")}


def test_merge_does_not_dedup_within_same_finder_type():
    # #353: dedup moved out of merge_findings to the Verifier; two findings
    # from the same Finder type at the same (path, line) both survive merge
    # with their Finder label intact so the Verifier collapses them.
    a = _lens(_finding(line=10, confidence=90))
    b = _lens(_finding(line=10, confidence=85))
    merged = merge_findings.merge([a, b], labels=["code", "code"])
    assert len(merged.comments) == 2
    assert [(c.finder, c.confidence) for c in merged.comments] == [("code", 90), ("code", 85)]


def test_merge_keeps_same_issue_from_two_finder_types_separate():
    # #353: identical location and body from two Finder types must both survive
    # merge with distinct `finder` labels so the Verifier judges them separately.
    a = _lens(_finding(line=10, confidence=90))
    b = _lens(_finding(line=10, confidence=88))
    merged = merge_findings.merge([a, b], labels=["code", "security"])
    assert len(merged.comments) == 2
    assert [c.finder for c in merged.comments] == ["code", "security"]


def test_merge_stamps_finder_from_labels_not_payload():
    # A Finder payload cannot spoof another Finder's type.
    spoofed = _lens(_finding(line=10, confidence=90, finder="intent"))
    merged = merge_findings.merge([spoofed], labels=["code"])
    assert merged.comments[0].finder == "code"


def test_merge_has_no_dedup_helper():
    assert not hasattr(merge_findings, "_dedup")


def test_lone_low_confidence_finding_is_gated():
    merged = merge_findings.merge([_lens(_finding(line=10, confidence=_below_gate()))])
    assert merged.comments == []


def test_unscored_none_survives_merge_and_gate():
    merged = merge_findings.merge([_lens(_finding(line=10, confidence=None))])
    assert len(merged.comments) == 1
    assert merged.comments[0].confidence is None


def test_gate_runs_once_post_merge():
    a = _lens(_finding(line=10, confidence=_above_gate()))
    b = _lens(_finding(line=20, confidence=_below_gate()))
    merged = merge_findings.merge([a, b], labels=["code", "intent"])
    assert [(c.line, c.confidence, c.finder) for c in merged.comments] == [
        (10, _above_gate(), "code")
    ]


def test_cap_truncates_instead_of_failing_post_merge():
    left = [_finding(line=i, confidence=90) for i in range(1, 7)]
    right = [_finding(line=i, confidence=90) for i in range(7, 12)]
    merged = merge_findings.merge([_lens(*left), _lens(*right)])
    assert len(merged.comments) == 10


def test_merge_cap_follows_max_findings_env(monkeypatch):
    monkeypatch.setenv("MAX_FINDINGS", "3")
    findings = [_finding(line=i, confidence=90) for i in range(1, 6)]
    merged = merge_findings.merge([_lens(*findings)])
    assert len(merged.comments) == 3


def test_cap_truncation_emits_a_parseable_count(capsys):
    left = [_finding(line=i, confidence=90) for i in range(1, 7)]
    right = [_finding(line=i, confidence=90) for i in range(7, 12)]
    merge_findings.merge([_lens(*left), _lens(*right)])
    assert "truncated_count=1\n" in capsys.readouterr().err


def test_cap_truncation_ranks_important_over_nit_over_pre_existing():
    important = [_finding(line=i, confidence=90, severity="important") for i in range(1, 6)]
    nits = [_finding(line=i, confidence=90, severity="nit") for i in range(6, 11)]
    pre_existing = [_finding(line=11, confidence=90, severity="pre_existing")]
    merged = merge_findings.merge([_lens(*important, *nits, *pre_existing)])
    assert len(merged.comments) == 10
    assert all(c.severity != "pre_existing" for c in merged.comments)


def test_cap_truncation_ranks_by_confidence_within_same_severity():
    findings = [_finding(line=i, confidence=100 - i) for i in range(1, 12)]
    merged = merge_findings.merge([_lens(*findings)])
    assert len(merged.comments) == 10
    assert min(c.confidence for c in merged.comments) == 90


def test_cap_truncation_ranks_unscored_after_scored_at_same_severity():
    scored = [_finding(line=i, confidence=90) for i in range(1, 11)]
    unscored = [_finding(line=11, confidence=None)]
    merged = merge_findings.merge([_lens(*scored, *unscored)])
    assert len(merged.comments) == 10
    assert all(c.confidence is not None for c in merged.comments)


def test_empty_raw_list_raises_empty_stdout():
    with pytest.raises(ExtractError) as exc:
        merge_findings.merge([])
    assert exc.value.category == "empty-stdout"


def test_one_lens_parse_failure_does_not_sink_the_others(capsys):
    good = _lens(_finding(confidence=90))
    bad = "lens produced prose but no json fence at all\n"
    merged = merge_findings.merge([good, bad])
    assert len(merged.comments) == 1
    assert merged.comments[0].confidence == 90
    assert "merge-skip: lens 1 payload failed (no-fence)" in capsys.readouterr().err


@pytest.mark.parametrize("invalid", ["", "invalid", _lens().replace("comments", "other")])
def test_strict_council_requires_a_complete_response_from_each_member(invalid):
    with pytest.raises(ExtractError):
        merge_findings.merge(
            [invalid, _lens()],
            labels=["code", "code"],
            require_each_lens=True,
            strict_findings=True,
        )


def test_strict_findings_rejects_a_partly_valid_lens():
    raw = _lens(_finding(confidence=90), _finding(line="not-a-line"))

    with pytest.raises(ExtractError) as exc:
        merge_findings.merge([raw], labels=["code"], strict_findings=True)

    assert exc.value.category == "schema-invalid"
    assert "comments[1] failed validation" in str(exc.value)


def test_strict_findings_validates_a_failed_council_member_before_discarding_it():
    malformed = _lens(_finding(line="not-a-line"))

    with pytest.raises(ExtractError) as exc:
        merge_findings.merge(
            [malformed, _lens()],
            labels=["code", "code"],
            require_each_lens=True,
            failed_indices={0},
            strict_findings=True,
        )

    assert exc.value.category == "schema-invalid"


@pytest.mark.parametrize("failed_indices", [None, {0}])
def test_short_council_payload_quoting_session_limit_is_not_a_sentinel(failed_indices):
    summary = "Quotes the message: You've hit your session limit · resets 5pm"
    quoted = _lens(summary=summary)
    assert merge_findings.session_limit_reset(quoted) is not None
    merged = merge_findings.merge(
        [quoted, _lens(summary="Nothing to flag")],
        labels=["code", "code"],
        require_each_lens=True,
        failed_indices=failed_indices,
    )
    assert merged.summary == ("Nothing to flag" if failed_indices else summary)


def test_labels_name_the_failed_role_in_the_skip_message(capsys):
    good = _lens(_finding(confidence=90))
    bad = "no fence here\n"
    merge_findings.merge([good, bad], labels=["code", "intent"])
    assert "merge-skip: intent payload failed" in capsys.readouterr().err


def test_all_lenses_failing_raises_a_distinct_category():
    bad_a = "no fence here either\n"
    bad_b = "still no fence\n"
    with pytest.raises(ExtractError) as exc:
        merge_findings.merge([bad_a, bad_b])
    assert exc.value.category == "all-lenses-failed"


def test_summary_is_first_nonempty_lens_summary():
    a = _lens(_finding(confidence=90), summary="found a real divergence bug")
    b = _lens(summary="nothing to flag")
    merged = merge_findings.merge([a, b])
    assert merged.summary == "found a real divergence bug"


# --- _label_from_path ---------------------------------------------------


def test_label_from_path_base_role():
    assert merge_findings._label_from_path("/scratch/.pr-review-raw.txt") == "code"


def test_label_from_path_named_lens():
    assert merge_findings._label_from_path("/scratch/.pr-review-raw-perf.txt") == "perf"


def test_label_from_path_unrecognized_name_passes_through():
    assert merge_findings._label_from_path("/scratch/something-else.txt") == "something-else.txt"
