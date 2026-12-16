"""Tests for daemon/merge_findings.py (ADR 0023, multi-lens union + dedup).

Covers: union across an arbitrary number of lens payloads, same-(path, line)
dedup via body-similarity clustering (a same-defect merge keeps the max scored
confidence; a distinct-defect pair both survive, as does one defect reported at
two lines of one file), the post-merge confidence gate, and cap truncation (by
severity then confidence) in place of a single-payload hard-fail."""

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

from anchor_findings import split_findings  # noqa: E402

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
    merged = merge_findings.merge([a, b])
    locations = {(c.path, c.line) for c in merged.comments}
    assert locations == {("src/main.py", 10), ("src/other.py", 20)}


def test_repeat_union_counts_distinct_runs_and_requires_a_diff_anchor(capsys):
    plan = {
        "patterns": {"best-of-n": "", "council": ""},
        "review": {
            "jobs": [
                {"id": "code", "agent": "code"},
                {"id": "code-repeat-2", "agent": "code"},
            ]
        },
    }
    diff = merge_findings.Diff.parse(
        "diff --git a/src/main.py b/src/main.py\n--- a/src/main.py\n+++ b/src/main.py\n"
        "@@ -10,1 +10,2 @@\n-old\n+one\n+two\n"
    )
    common = _finding(line=10, quote="one")
    merged = merge_findings.merge(
        [
            _lens(common, _finding(path="other.py"), summary="code role"),
            _lens(common, _finding(line=11, quote="two"), summary="second run"),
        ],
        labels=["code", "code-repeat-2"],
        plan=plan,
        diff=diff,
    )
    assert [(f.path, f.line) for f in merged.comments] == [
        ("src/main.py", 10),
        ("src/main.py", 11),
    ]
    assert "1 candidate(s) from multiple code runs" in capsys.readouterr().err
    assert merged.summary == "Reviewed the selected changes."
    assert all(
        "role" not in f.model_dump() and "run" not in f.model_dump() for f in merged.comments
    )


def test_repeated_findings_dedup_after_quote_corrects_both_ranges(capsys):
    labels = ["code", "code-repeat-2"]
    plan = {
        "patterns": {"best-of-n": ""},
        "review": {"jobs": [{"id": label, "agent": "code"} for label in labels]},
    }
    diff = merge_findings.Diff.parse(
        "diff --git a/src/main.py b/src/main.py\n--- a/src/main.py\n+++ b/src/main.py\n"
        "@@ -10,1 +10,2 @@\n-old\n+one\n+two\n"
    )
    merged = merge_findings.merge(
        [
            _lens(_finding(line=9, end_line=10, quote="one", confidence=70)),
            _lens(_finding(line=20, end_line=21, quote="one", confidence=90)),
        ],
        labels=labels,
        plan=plan,
        diff=diff,
    )
    assert [(f.line, f.end_line, f.confidence) for f in merged.comments] == [(10, 11, 90)]
    assert "1 candidate(s) from multiple code runs" in capsys.readouterr().err


def test_file_level_nominal_line_cannot_displace_corrected_inline_anchor(capsys):
    labels = ["code", "code-repeat-2"]
    plan = {
        "patterns": {"best-of-n": ""},
        "review": {"jobs": [{"id": label, "agent": "code"} for label in labels]},
    }
    diff = merge_findings.Diff.parse(
        "diff --git a/src/main.py b/src/main.py\n--- a/src/main.py\n+++ b/src/main.py\n"
        "@@ -10,1 +10,2 @@\n-old\n+one\n+two\n"
    )
    merged = merge_findings.merge(
        [
            _lens(_finding(line=9, quote="one", confidence=70)),
            _lens(_finding(line=10, quote="not in diff", confidence=90)),
        ],
        labels=labels,
        plan=plan,
        diff=diff,
    )
    inline, file_level, advisory = split_findings([f.model_dump() for f in merged.comments], diff)
    assert [(f["line"], f["confidence"]) for f in inline] == [(10, 70)]
    assert [f["confidence"] for f in file_level] == [90]
    assert not advisory
    assert "0 candidate(s) from multiple code runs" in capsys.readouterr().err


def test_advanced_merge_rejects_partial_payloads():
    with pytest.raises(ExtractError) as error:
        merge_findings.merge([_lens(), ""], plan={"patterns": {}, "review": {"jobs": []}})
    assert error.value.category == "advanced-incomplete"


def test_component_lane_outputs_cannot_escape_their_assigned_paths():
    plan = {
        "patterns": {"parallel-lanes": ""},
        "review": {"jobs": [{"id": "code-lane-1", "agent": "code", "paths": ["src/main.py"]}]},
    }
    merged = merge_findings.merge(
        [_lens(_finding(), _finding(path="other.py"))],
        labels=["code-lane-1"],
        plan=plan,
    )
    assert [f.path for f in merged.comments] == ["src/main.py"]


def test_dedup_same_location_collapses_to_one():
    a = _lens(_finding(line=10, confidence=90))
    b = _lens(_finding(line=10, confidence=85))
    merged = merge_findings.merge([a, b])
    assert len(merged.comments) == 1
    assert (merged.comments[0].path, merged.comments[0].line) == ("src/main.py", 10)


def test_overlap_keeps_max_confidence():
    # Two lenses flag the same location; the merged score is the higher one, so
    # overlap raises effective confidence rather than averaging it down.
    a = _lens(_finding(line=10, confidence=70))
    b = _lens(_finding(line=10, confidence=88))
    merged = merge_findings.merge([a, b])
    assert merged.comments[0].confidence == 88


def test_overlap_carries_the_winning_role_s_own_reason():
    # The merged score comes from one role, so the reason must come from the same
    # one. Pairing 88 with the other role's limit would describe a verification
    # that never happened (#302).
    a = _lens(_finding(line=10, confidence=70, verification_gap="no caller found"))
    b = _lens(_finding(line=10, confidence=88, verification_gap="the trigger needs running to see"))
    merged = merge_findings.merge([a, b])
    assert merged.comments[0].confidence == 88
    assert merged.comments[0].verification_gap == "the trigger needs running to see"


def test_distinct_defects_at_same_line_both_survive():
    # Two lenses flag the SAME line but genuinely different bugs, worded
    # nothing alike: the dedup must not silently drop one just because they
    # share a (path, line) key.
    null_deref = _lens(
        _finding(
            line=10,
            confidence=90,
            body="**Null pointer dereference.** Crashes when the cache misses.",
        )
    )
    off_by_one = _lens(
        _finding(
            line=10,
            confidence=85,
            body="**Loop bound is off by one.** The last element is never processed.",
        )
    )
    merged = merge_findings.merge([null_deref, off_by_one])
    assert len(merged.comments) == 2
    assert {c.confidence for c in merged.comments} == {90, 85}


def test_paraphrased_same_defect_at_same_line_still_merges():
    # Two lenses independently describe the SAME defect at one line, worded
    # differently: similarity clustering must still recognize these as one
    # defect and merge them (this is the recall-boosting overlap case ADR 0023
    # depends on; a naive exact-body-match dedup would wrongly keep both).
    a = _lens(
        _finding(
            line=10,
            confidence=70,
            body="**Cache entries can be null.** A missing lookup crashes the handler.",
        )
    )
    b = _lens(
        _finding(
            line=10,
            confidence=88,
            body="**Null cache entries crash the handler.** A missing lookup is not handled.",
        )
    )
    merged = merge_findings.merge([a, b])
    assert len(merged.comments) == 1
    assert merged.comments[0].confidence == 88


def test_same_defect_at_different_lines_of_one_file_both_survive():
    # Pinned by decision, not by omission (ADR 0023 as amended by #268): no
    # body-text ratio separates a cross-role duplicate from two distinct
    # defects, and merging keeps one body, so a wrong merge would delete a
    # true finding silently.
    defect_report = _lens(
        _finding(
            line=10,
            confidence=80,
            body=(
                "**The handler crashes on a missing cache entry.** "
                "The lookup result is dereferenced with no null check."
            ),
        )
    )
    claim_mismatch = _lens(
        _finding(
            line=14,
            confidence=88,
            body=(
                "**The commit message promises a null guard the diff never adds.** "
                "It says the missing-entry case is handled, and the lookup is "
                "still dereferenced unchecked."
            ),
        )
    )
    merged = merge_findings.merge([defect_report, claim_mismatch])
    assert len(merged.comments) == 2
    assert {(c.path, c.line) for c in merged.comments} == {
        ("src/main.py", 10),
        ("src/main.py", 14),
    }


def test_five_lens_union_keeps_max_across_all_of_them():
    # Production shape (ADR 0023/0034): default + perf + security + tests +
    # intent, five raw payloads. Two agree on the location; the merge is not
    # hardcoded to a pair, the max holds regardless of how many lenses ran.
    lenses = [
        _lens(_finding(line=10, confidence=60)),
        _lens(_finding(line=20, path="other.py", confidence=90)),  # distinct location
        _lens(_finding(line=10, confidence=91)),  # same location as the first, higher
        _lens(),  # a lens with nothing to flag
        _lens(_finding(line=10, confidence=55)),  # same location, lower still
    ]
    merged = merge_findings.merge(lenses)
    by_location = {(c.path, c.line): c.confidence for c in merged.comments}
    assert by_location == {("src/main.py", 10): 91, ("other.py", 20): 90}


def test_overlap_survives_gate_when_one_lens_is_confident():
    # The recall win: a location one lens scored below the gate but another
    # scored above it is kept, because the max clears the threshold. Both scores
    # are placed relative to the gate so moving its default cannot quietly turn
    # this into two passing scores testing nothing.
    below, above = _below_gate(), _above_gate()
    a = _lens(_finding(line=10, confidence=below))
    b = _lens(_finding(line=10, confidence=above))
    merged = merge_findings.merge([a, b])
    assert len(merged.comments) == 1
    assert merged.comments[0].confidence == above


def test_lone_low_confidence_finding_is_gated():
    # A single lens, single low score, no overlap to lift it: the gate drops it.
    merged = merge_findings.merge([_lens(_finding(line=10, confidence=_below_gate()))])
    assert merged.comments == []


def test_unscored_none_survives_merge_and_gate():
    # None means not-scored, never gated; a lone unscored finding is kept.
    merged = merge_findings.merge([_lens(_finding(line=10, confidence=None))])
    assert len(merged.comments) == 1
    assert merged.comments[0].confidence is None


def test_scored_and_unscored_at_same_location_keeps_the_score():
    # Mixed None + real score at one location: the real score represents the
    # location (None must not be read as a low number that hides the 88).
    a = _lens(_finding(line=10, confidence=None))
    b = _lens(_finding(line=10, confidence=88))
    merged = merge_findings.merge([a, b])
    assert len(merged.comments) == 1
    assert merged.comments[0].confidence == 88


def test_gate_runs_once_post_merge():
    a = _lens(_finding(line=10, confidence=90))
    b = _lens(_finding(line=20, confidence=40))  # distinct location, below gate
    merged = merge_findings.merge([a, b])
    assert [(c.line, c.confidence) for c in merged.comments] == [(10, 90)]


def test_cap_truncates_instead_of_failing_post_merge():
    # 11 distinct high-confidence locations across two lenses exceed MAX_FINDINGS
    # (10). Unlike extract_json.enforce_cap's single-payload hard-fail, a merged
    # multi-lens set truncates: every individual lens obeyed its own "at most 10"
    # instruction, so exceeding the cap post-merge is an expected byproduct of
    # union, not evidence of a misbehaving agent that should sink the review.
    left = [_finding(line=i, confidence=90) for i in range(1, 7)]
    right = [_finding(line=i, confidence=90) for i in range(7, 12)]
    merged = merge_findings.merge([_lens(*left), _lens(*right)])
    assert len(merged.comments) == 10


def test_merge_cap_follows_max_findings_env(monkeypatch):
    # #199: the post-merge truncation reads the same MAX_FINDINGS tunable as
    # extract_json's single-payload hard cap, so the two stay one knob.
    monkeypatch.setenv("MAX_FINDINGS", "3")
    findings = [_finding(line=i, confidence=90) for i in range(1, 6)]
    merged = merge_findings.merge([_lens(*findings)])
    assert len(merged.comments) == 3


def test_cap_truncation_emits_a_parseable_count(capsys):
    # review-pr.sh greps this exact line out of merge_findings.py's stderr and
    # passes the count on to apply_edits.py, which surfaces it in the posted
    # summary (mirrors ExtractError's `category=` line convention).
    left = [_finding(line=i, confidence=90) for i in range(1, 7)]
    right = [_finding(line=i, confidence=90) for i in range(7, 12)]
    merge_findings.merge([_lens(*left), _lens(*right)])
    assert "truncated_count=1\n" in capsys.readouterr().err


def test_cap_truncation_ranks_important_over_nit_over_pre_existing():
    # All 11 at distinct locations, same confidence, so severity is the only
    # differentiator: the single pre_existing finding is the one dropped.
    important = [_finding(line=i, confidence=90, severity="important") for i in range(1, 6)]
    nits = [_finding(line=i, confidence=90, severity="nit") for i in range(6, 11)]
    pre_existing = [_finding(line=11, confidence=90, severity="pre_existing")]
    merged = merge_findings.merge([_lens(*important, *nits, *pre_existing)])
    assert len(merged.comments) == 10
    assert all(c.severity != "pre_existing" for c in merged.comments)


def test_cap_truncation_ranks_by_confidence_within_same_severity():
    # 11 same-severity findings at distinct locations: the lowest-confidence
    # one is dropped, the 10 highest survive.
    findings = [_finding(line=i, confidence=100 - i) for i in range(1, 12)]
    merged = merge_findings.merge([_lens(*findings)])
    assert len(merged.comments) == 10
    assert (
        min(c.confidence for c in merged.comments) == 90
    )  # line=1..10 survive; line=11 (conf=89) dropped


def test_cap_truncation_ranks_unscored_after_scored_at_same_severity():
    # 10 scored + 1 unscored, all same severity, distinct locations: forced to
    # drop one, the unscored finding goes first since it never demonstrated a
    # score (it is still never *gated*, this is truncation-order only).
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
    # Dogfood-observed bug: one lens's malformed payload (schema-invalid
    # severity, missing fence, etc.) used to crash the whole merge, discarding
    # every other already-completed lens's valid findings. It must not.
    good = _lens(_finding(confidence=90))
    bad = "lens produced prose but no json fence at all\n"
    merged = merge_findings.merge([good, bad])
    assert len(merged.comments) == 1
    assert merged.comments[0].confidence == 90
    assert "merge-skip: lens 1 payload failed (no-fence)" in capsys.readouterr().err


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
