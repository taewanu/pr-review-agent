"""Tests for daemon/apply_edits.py — apply Verifier keep/drop decisions, gate, emit (#133, #353)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

APPLY_PATH = Path(__file__).resolve().parent.parent / "daemon" / "apply_edits.py"
_spec = importlib.util.spec_from_file_location("apply_edits", APPLY_PATH)
assert _spec is not None and _spec.loader is not None
apply_edits = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(apply_edits)

ApplyError = apply_edits.ApplyError


def _author(*bodies: str) -> dict:
    return {
        "summary": "Two helpers renamed.",
        "comments": [
            {
                "path": f"f{i}.py",
                "line": i + 1,
                "severity": "nit",
                "type": "polish",
                "body": b,
                "finder": "code",
            }
            for i, b in enumerate(bodies)
        ],
    }


def _fence(obj: dict) -> str:
    return f"thinking out loud\n\n```json\n{json.dumps(obj)}\n```\n"


# --- apply_edits: keep or drop only ------------------------------------------


def test_keep_carries_author_body_by_reference():
    author = _author("**Keep me.** Unchanged body with a < bracket.")
    edits = apply_edits.EditorPayload.model_validate(
        {"summary": "One finding stands.", "decisions": [{"index": 0, "action": "keep"}]}
    )
    final = apply_edits.apply_edits(author, edits)
    assert final["comments"][0]["body"] == "**Keep me.** Unchanged body with a < bracket."
    assert final["summary"] == "One finding stands."


def test_keep_ignores_any_body_the_verifier_sends():
    author = _author("**Original.** Author wrote this.")
    edits = apply_edits.EditorPayload.model_validate(
        {
            "summary": "s",
            "decisions": [{"index": 0, "action": "keep", "body": "**Stray.** Ignore."}],
        }
    )
    final = apply_edits.apply_edits(author, edits)
    assert final["comments"][0]["body"] == "**Original.** Author wrote this."


def test_merge_combines_evidence_across_files_without_changing_anchor():
    author = _author(
        "**Stale value.** Writer delays publication.", "**Stale value.** Reader races."
    )
    combined = "**Stale value.** Reader can run before the writer publishes."
    edits = apply_edits.EditorPayload.model_validate(
        {
            "summary": "Publication races with reads.",
            "decisions": [
                {"index": 0, "action": "drop"},
                {"index": 1, "action": "keep", "merge_indices": [0], "body": combined},
            ],
        }
    )
    assert apply_edits.apply_edits(author, edits)["comments"] == [
        {**author["comments"][1], "body": combined}
    ]


def test_merge_cannot_use_a_finding_from_another_finder():
    author = _author("**First claim.** Evidence.", "**Second claim.** Evidence.")
    author["comments"][1]["finder"] = "security"
    edits = apply_edits.EditorPayload.model_validate(
        {
            "summary": "One finding stands.",
            "decisions": [
                {"index": 0, "action": "keep", "merge_indices": [1]},
                {"index": 1, "action": "drop"},
            ],
        }
    )
    with pytest.raises(ApplyError, match="invalid merge"):
        apply_edits.apply_edits(author, edits)


def test_blind_intent_decisions_do_not_inherit_description_routing_from_a_duplicate():
    author = _author("**Stale claim.**", "**Same stale claim.**", "**Unrelated bug.**")
    author["comments"][0].update(finder="intent", type="intent", description_only=True)
    claim = "Expected behavior."
    author["comments"][1].update(finder="intent", type="intent", intent_claim=claim)
    edits = apply_edits.EditorPayload.model_validate(
        {
            "summary": "Two findings stand.",
            "decisions": [
                {"index": 0, "action": "drop"},
                {"index": 1, "action": "keep", "merge_indices": [0]},
                {"index": 2, "action": "keep"},
            ],
        }
    )
    assert apply_edits.apply_edits(author, edits, intent_text=claim)["comments"] == [
        author["comments"][1],
        author["comments"][2],
    ]


def test_blind_verifier_cannot_override_description_classification():
    author = _author("**Code needs changing.**", "**Other code needs changing.**")
    claim = "Expected behavior."
    author["comments"][0].update(
        finder="intent", type="intent", description_only=True, intent_claim=claim
    )
    decisions = [
        {"index": 0, "action": "keep", "description_only": False},
        {"index": 1, "action": "keep", "description_only": True},
    ]
    edits = apply_edits._parse_edits(_fence({"summary": "Two code fixes.", "decisions": decisions}))
    assert apply_edits.apply_edits(author, edits, intent_text=claim)["comments"] == [
        author["comments"][0],
        author["comments"][1],
    ]


@pytest.mark.parametrize(
    "decision",
    [
        {"index": 0, "action": "rewrite", "body": "**Sharp.** It throws on null."},
        {"index": 0, "action": "rewrite"},
    ],
)
def test_rewrite_action_is_schema_invalid(decision):
    # #353: the Verifier output schema allows only keep and drop; rewrite is
    # rejected even when a body is supplied.
    with pytest.raises(ApplyError) as exc:
        apply_edits._parse_edits(_fence({"summary": "s", "decisions": [decision]}))
    assert exc.value.category == "edit-schema-invalid"


def test_quote_and_finder_ride_through_keep_untouched():
    # ADR 0018 boundary: the Verifier names a decision by index and never touches
    # `quote` or `finder`, so they survive via the by-reference contract.
    author = {
        "summary": "s",
        "comments": [
            {
                "path": "a.py",
                "line": 1,
                "severity": "nit",
                "type": "polish",
                "body": "**Keep.**",
                "quote": "    keep_me = 1",
                "finder": "code",
            },
        ],
    }
    edits = apply_edits.EditorPayload.model_validate(
        {"summary": "s", "decisions": [{"index": 0, "action": "keep"}]}
    )
    final = apply_edits.apply_edits(author, edits)
    assert final["comments"][0]["quote"] == "    keep_me = 1"
    assert final["comments"][0]["finder"] == "code"


def test_verification_gap_rides_through_keep_untouched():
    author = {
        "summary": "s",
        "comments": [
            {
                "path": "a.py",
                "line": 1,
                "severity": "nit",
                "type": "polish",
                "body": "**Keep.**",
                "confidence": 72,
                "verification_gap": "no caller reaching the branch",
                "finder": "code",
            },
        ],
    }
    edits = apply_edits.EditorPayload.model_validate(
        {"summary": "s", "decisions": [{"index": 0, "action": "keep"}]}
    )
    final = apply_edits.apply_edits(author, edits)
    assert final["comments"][0]["verification_gap"] == "no caller reaching the branch"
    assert final["comments"][0]["confidence"] == 72


def test_drop_omits_and_survivors_keep_order():
    author = _author("**A.** one", "**B.** two", "**C.** three")
    edits = apply_edits.EditorPayload.model_validate(
        {
            "summary": "s",
            "decisions": [
                {"index": 0, "action": "keep"},
                {"index": 1, "action": "drop"},
                {"index": 2, "action": "keep"},
            ],
        }
    )
    final = apply_edits.apply_edits(author, edits)
    assert [c["body"] for c in final["comments"]] == ["**A.** one", "**C.** three"]


def test_drop_prints_editor_drop_line_to_stderr(capsys):
    # A drop must leave a trace, matching the confidence gate and the merge cap;
    # log_degradation_warnings surfaces the `editor-drop` prefix to the log (#259).
    author = _author("**A.** one", "**B.** two", "**C.** three")
    edits = apply_edits.EditorPayload.model_validate(
        {
            "summary": "s",
            "decisions": [
                {"index": 0, "action": "keep"},
                {"index": 1, "action": "drop"},
                {"index": 2, "action": "drop"},
            ],
        }
    )
    apply_edits.apply_edits(author, edits)
    err = capsys.readouterr().err
    assert "editor-drop: dropped 2 finding(s) at author index(es) [1, 2]" in err


def test_no_drop_prints_nothing(capsys):
    author = _author("**A.** one", "**B.** two")
    edits = apply_edits.EditorPayload.model_validate(
        {
            "summary": "s",
            "decisions": [{"index": 0, "action": "keep"}, {"index": 1, "action": "keep"}],
        }
    )
    apply_edits.apply_edits(author, edits)
    assert "editor-drop" not in capsys.readouterr().err


# --- multi-batch Verifier decisions (per Finder type, #353) ------------------


def test_multi_batch_merges_decisions_and_keeps_original_order():
    author = {
        "summary": "draft",
        "comments": [
            {
                "path": "a.py",
                "line": 10,
                "severity": "important",
                "type": "bug",
                "body": "**Code A.** SQL injection.",
                "finder": "code",
            },
            {
                "path": "a.py",
                "line": 10,
                "severity": "important",
                "type": "intent",
                "body": "**Intent A.** PR says parameterized queries.",
                "finder": "intent",
                "intent_claim": "Queries use bind parameters.",
            },
            {
                "path": "a.py",
                "line": 10,
                "severity": "important",
                "type": "bug",
                "body": "**Code duplicate.** SQL injection via f-string.",
                "finder": "code",
            },
        ],
    }
    code_batch = apply_edits.EditorPayload.model_validate(
        {
            "summary": "SQL injection in `a.py`.",
            "decisions": [
                {"index": 0, "action": "keep"},
                {"index": 2, "action": "drop"},
            ],
        }
    )
    intent_batch = apply_edits.EditorPayload.model_validate(
        {
            "summary": "PR description claims parameterized queries, but raw SQL runs.",
            "decisions": [
                {"index": 1, "action": "keep"},
            ],
        }
    )
    final = apply_edits.apply_edits(
        author, [code_batch, intent_batch], intent_text="Queries use bind parameters."
    )
    assert [(c["finder"], c["body"]) for c in final["comments"]] == [
        ("code", "**Code A.** SQL injection."),
        ("intent", "**Intent A.** PR says parameterized queries."),
    ]
    assert "SQL injection in `a.py`." in final["summary"]
    assert "PR description claims parameterized queries" in final["summary"]


def test_multi_batch_summary_prefers_batches_with_survivors():
    author = _author("**Code A.** one", "**Intent B.** two")
    author["comments"][0]["finder"] = "code"
    author["comments"][1]["finder"] = "intent"
    code_batch = apply_edits.EditorPayload.model_validate(
        {"summary": "Real bug in `f0.py`.", "decisions": [{"index": 0, "action": "keep"}]}
    )
    intent_batch = apply_edits.EditorPayload.model_validate(
        {"summary": "Clean review.", "decisions": [{"index": 1, "action": "drop"}]}
    )
    final = apply_edits.apply_edits(author, [code_batch, intent_batch])
    assert final["summary"] == "Real bug in `f0.py`."


def test_multi_batch_summary_falls_back_when_all_dropped():
    author = _author("**Code A.** one", "**Intent B.** two")
    author["comments"][0]["finder"] = "code"
    author["comments"][1]["finder"] = "intent"
    code_batch = apply_edits.EditorPayload.model_validate(
        {"summary": "No findings survive.", "decisions": [{"index": 0, "action": "drop"}]}
    )
    intent_batch = apply_edits.EditorPayload.model_validate(
        {"summary": "Intent clean.", "decisions": [{"index": 1, "action": "drop"}]}
    )
    final = apply_edits.apply_edits(author, [code_batch, intent_batch])
    assert final["comments"] == []
    assert final["summary"] == "No findings survive."


def test_multi_batch_rejects_decisions_crossing_finder_boundaries():
    # A Verifier batch for `code` must only decide `code` indices; returning an
    # `intent` index even when global coverage matches is an error.
    author = _author("**Code A.** one", "**Code B.** two", "**Intent C.** three")
    author["comments"][0]["finder"] = "code"
    author["comments"][1]["finder"] = "code"
    author["comments"][2]["finder"] = "intent"
    # Swapped/mixed indices across batches: [0, 2] and [1] still cover [0, 1, 2]
    # globally, but each batch crossed into the other Finder's indices.
    bad_code_batch = apply_edits.EditorPayload.model_validate(
        {
            "summary": "s1",
            "decisions": [{"index": 0, "action": "keep"}, {"index": 2, "action": "drop"}],
        }
    )
    bad_intent_batch = apply_edits.EditorPayload.model_validate(
        {"summary": "s2", "decisions": [{"index": 1, "action": "keep"}]}
    )
    with pytest.raises(ApplyError) as exc:
        apply_edits.apply_edits(author, [bad_code_batch, bad_intent_batch])
    assert exc.value.category == "edit-coverage"


def test_multi_batch_rejects_swapped_finder_batches():
    author = _author("**Code A.** one", "**Intent B.** two")
    author["comments"][0]["finder"] = "code"
    author["comments"][1]["finder"] = "intent"
    intent_batch = apply_edits.EditorPayload.model_validate(
        {"summary": "s2", "decisions": [{"index": 1, "action": "keep"}]}
    )
    code_batch = apply_edits.EditorPayload.model_validate(
        {"summary": "s1", "decisions": [{"index": 0, "action": "keep"}]}
    )
    with pytest.raises(ApplyError) as exc:
        apply_edits.apply_edits(author, [intent_batch, code_batch])
    assert exc.value.category == "edit-coverage"


def test_multi_batch_duplicate_index_across_batches_is_coverage_error():
    author = _author("**A.** one", "**B.** two")
    b1 = apply_edits.EditorPayload.model_validate(
        {"summary": "s1", "decisions": [{"index": 0, "action": "keep"}]}
    )
    b2 = apply_edits.EditorPayload.model_validate(
        {"summary": "s2", "decisions": [{"index": 0, "action": "drop"}]}
    )
    with pytest.raises(ApplyError) as exc:
        apply_edits.apply_edits(author, [b1, b2])
    assert exc.value.category == "edit-coverage"


# --- coverage and schema -----------------------------------------------------


def test_missing_index_is_a_coverage_error():
    author = _author("**A.** one", "**B.** two")
    edits = apply_edits.EditorPayload.model_validate(
        {"summary": "s", "decisions": [{"index": 0, "action": "keep"}]}
    )
    with pytest.raises(ApplyError) as exc:
        apply_edits.apply_edits(author, edits)
    assert exc.value.category == "edit-coverage"


def test_duplicate_index_is_a_coverage_error():
    author = _author("**A.** one")
    edits = apply_edits.EditorPayload.model_validate(
        {
            "summary": "s",
            "decisions": [{"index": 0, "action": "keep"}, {"index": 0, "action": "drop"}],
        }
    )
    with pytest.raises(ApplyError) as exc:
        apply_edits.apply_edits(author, edits)
    assert exc.value.category == "edit-coverage"


def test_out_of_range_index_is_a_coverage_error():
    author = _author("**A.** one")
    edits = apply_edits.EditorPayload.model_validate(
        {"summary": "s", "decisions": [{"index": 5, "action": "keep"}]}
    )
    with pytest.raises(ApplyError) as exc:
        apply_edits.apply_edits(author, edits)
    assert exc.value.category == "edit-coverage"


def test_no_fence_is_edit_no_fence():
    with pytest.raises(ApplyError) as exc:
        apply_edits._parse_edits("just prose, no fence")
    assert exc.value.category == "edit-no-fence"


def test_bad_json_is_edit_parse_error():
    with pytest.raises(ApplyError) as exc:
        apply_edits._parse_edits("```json\n{not valid}\n```")
    assert exc.value.category == "edit-parse-error"


# --- finalize: gate ----------------------------------------------------------


def test_finalize_applies_and_gates_clean(capsys):
    author = _author("**Sharp.** It throws on null.")
    edits = _fence(
        {
            "summary": "One finding stands.",
            "decisions": [{"index": 0, "action": "keep"}],
        }
    )
    final = apply_edits.finalize(author, edits)
    assert final["comments"][0]["body"] == "**Sharp.** It throws on null."
    assert "voice-warning" not in capsys.readouterr().err


def test_finalize_accepts_voice_correction_and_preserves_metadata(capsys):
    author = _author("**The check misses null.**", "**Missing fallback.**")
    original = author["comments"][0]
    original.update(end_line=3, quote="if value:", confidence=94)
    replacement = "**Null bypasses the check.**"
    edits = _fence(
        {
            "summary": "Null bypasses validation.",
            "decisions": [
                {"index": 0, "action": "keep", "body": replacement, "path": "stray.py"},
                {"index": 1, "action": "keep"},
            ],
        }
    )
    final = apply_edits.finalize(author, edits)
    assert final["comments"] == [{**original, "body": replacement}, author["comments"][1]]
    assert original["body"] == "**The check misses null.**"
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("correction", "reason"),
    [
        ({}, "opens with forbidden prefix 'The'"),
        ({"body": "**This still misses null.**"}, "opens with forbidden prefix 'This'"),
        ({"body": "Null still bypasses the check — add a guard."}, "contains em dash"),
        ({"body": "Null bypasses the check.\n\n- Add a guard."}, "has a single bullet"),
        ({"body": "Null bypasses the check from Slice 2."}, "contains task-scoped ref"),
        ({"body": "Null bypasses `a &lt; b`."}, "HTML-escapes"),
        ({"body": "   "}, "replacement is blank"),
    ],
)
def test_finalize_drops_unfixed_or_invalid_correction(capsys, correction, reason):
    author = _author("**Missing fallback.**", "**The check misses null.**")
    edits = _fence(
        {
            "summary": "Null bypasses validation.",
            "decisions": [
                {"index": 0, "action": "keep"},
                {"index": 1, "action": "keep", **correction},
            ],
        }
    )
    final = apply_edits.finalize(author, edits)
    assert final["comments"] == author["comments"][:1]
    assert final["summary"] == ""
    assert f"voice-drop: dropped finding: comments[1].body {reason}" in capsys.readouterr().err


def test_finalize_omits_stale_summary_when_no_findings_survive():
    author = _author("**The check misses null.**")
    edits = _fence(
        {"summary": "Null bypasses validation.", "decisions": [{"index": 0, "action": "keep"}]}
    )
    assert apply_edits.finalize(author, edits) == {"summary": "", "comments": []}


@pytest.mark.parametrize(
    ("intent_action", "expected_summary"),
    [("keep", "Intent finding confirmed."), ("drop", "")],
)
def test_finalize_does_not_include_summary_from_batch_with_voice_drop(
    intent_action, expected_summary
):
    author = _author("**The check misses null.**", "**Missing fallback.**", "**Intent mismatch.**")
    claim = "Null inputs are handled."
    author["comments"][2].update(finder="intent", intent_claim=claim)
    code_edits = _fence(
        {
            "summary": "Null bypasses validation.",
            "decisions": [{"index": 0, "action": "keep"}, {"index": 1, "action": "keep"}],
        }
    )
    intent_edits = _fence(
        {
            "summary": "Intent finding confirmed." if intent_action == "keep" else "Intent clean.",
            "decisions": [{"index": 2, "action": intent_action}],
        }
    )
    final = apply_edits.finalize(author, [code_edits, intent_edits], intent_text=claim)
    assert final["summary"] == expected_summary
    assert final["comments"] == author["comments"][1 : 3 if intent_action == "keep" else 2]


def test_finalize_posts_despite_cosmetic_voice_miss_in_summary(capsys):
    # A cosmetic voice miss (em dash) must not discard a review that found a real
    # bug; the summary still posts with a stderr warning instead.
    author = _author("**Sharp.** It throws on null.")
    edits = _fence(
        {
            "summary": "One bug — check the null path.",
            "decisions": [{"index": 0, "action": "keep"}],
        }
    )
    final = apply_edits.finalize(author, edits)
    assert final["summary"] == "One bug — check the null path."
    assert "voice-warning" in capsys.readouterr().err


def test_finalize_gate_rejects_fidelity_corruption_keeps_failing():
    # Corruption (HTML-escaped char) in the emitted summary malforms what the
    # reader sees, so it stays fail-closed even as cosmetic misses warn.
    author = _author("**Sharp.** It throws on null.")
    edits = _fence(
        {
            "summary": "Cover `a &lt;= b` before merge.",
            "decisions": [{"index": 0, "action": "keep"}],
        }
    )
    with pytest.raises(ApplyError) as exc:
        apply_edits.finalize(author, edits)
    assert exc.value.category == "edit-fidelity"


def test_finalize_allows_literal_html_entity_in_verbatim_kept_body():
    # Kept bodies are passed through verbatim from the author payload (never
    # re-emitted by the Verifier), so quoting an HTML entity in a kept finding
    # must not fail edit-fidelity or undo a Verifier drop via fallback.
    author = _author(
        "**Unescaped entity.** Template emits literal &amp; instead of escaping.",
        "**Weak finding.** Should stay dropped.",
    )
    edits = _fence(
        {
            "summary": "One escaping bug in `f0.py`.",
            "decisions": [
                {"index": 0, "action": "keep"},
                {"index": 1, "action": "drop"},
            ],
        }
    )
    final = apply_edits.finalize(author, edits)
    assert len(final["comments"]) == 1
    assert "&amp;" in final["comments"][0]["body"]


def test_finalize_no_edits_is_identity_and_skips_fidelity():
    author = {"summary": "Looks clean.", "comments": []}
    final = apply_edits.finalize(author, None)
    assert final == author


def test_finalize_no_edits_posts_despite_summary_voice_miss(capsys):
    author = {"summary": "This change is risky.", "comments": []}
    final = apply_edits.finalize(author, None)
    assert final == author
    assert "voice-warning" in capsys.readouterr().err


# --- append_truncation_note (ADR 0023, post-merge cap truncation) -----------


def test_append_truncation_note_zero_is_a_no_op():
    payload = {"summary": "Clean diff.", "comments": []}
    assert apply_edits.append_truncation_note(payload, 0) == payload


def test_append_truncation_note_singular():
    payload = {"summary": "Clean diff.", "comments": []}
    result = apply_edits.append_truncation_note(payload, 1)
    expected = "Clean diff.\n\n1 additional finding omitted by the review cap."
    assert result["summary"] == expected


def test_append_truncation_note_plural():
    payload = {"summary": "Clean diff.", "comments": []}
    result = apply_edits.append_truncation_note(payload, 5)
    expected = "Clean diff.\n\n5 additional findings omitted by the review cap."
    assert result["summary"] == expected


def test_append_truncation_note_makes_no_severity_claim():
    payload = {"summary": "Clean diff.", "comments": []}
    result = apply_edits.append_truncation_note(payload, 12)
    assert "severity" not in result["summary"]


def test_append_truncation_note_does_not_mutate_the_comments():
    payload = {"summary": "s", "comments": [{"path": "a.py", "line": 1}]}
    result = apply_edits.append_truncation_note(payload, 2)
    assert result["comments"] == payload["comments"]


def test_append_truncation_note_skips_the_voice_gate():
    payload = {"summary": "This change is risky.", "comments": []}
    result = apply_edits.append_truncation_note(payload, 3)
    assert result["summary"].startswith("This change is risky.")
    assert "3 additional" in result["summary"]


# --- editor bypass note ------------------------------------------------------


def test_append_editor_bypass_note_marks_the_summary():
    payload = {"summary": "Two helpers renamed.", "comments": []}
    result = apply_edits.append_editor_bypass_note(payload)
    assert result["summary"].startswith("Two helpers renamed.\n\n")
    assert "editorial" in result["summary"].lower()


def test_append_editor_bypass_note_is_voice_clean():
    result = apply_edits.append_editor_bypass_note({"summary": "s", "comments": []})
    assert "—" not in result["summary"]


# --- main(): single, multi-batch, and post-author fallback -------------------


def _miscounting_edits(n: int) -> str:
    decisions = [{"index": i, "action": "keep"} for i in range(n + 1)]
    return _fence({"summary": "reconciled", "decisions": decisions})


def _run_main(
    tmp_path: Path,
    author: dict,
    edits_raw: str | list[str] | None,
    *flags: str,
    diff_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    author_path = tmp_path / "author.json"
    author_path.write_text(json.dumps(author))
    diff = tmp_path / "diff.txt"
    if diff_text is None:
        diff_text = (
            "--- a/trigger.py\n+++ b/trigger.py\n@@ -4,2 +8,2 @@\n"
            "-removed()\n+added()\n context()\n"
        )
    diff.write_text(diff_text)
    argv = ["python3", str(APPLY_PATH), "--author", str(author_path), "--diff", str(diff), *flags]
    if isinstance(edits_raw, str):
        edits_path = tmp_path / "edits.txt"
        edits_path.write_text(edits_raw)
        argv += ["--edits", str(edits_path)]
    elif isinstance(edits_raw, list):
        for i, raw in enumerate(edits_raw):
            edits_path = tmp_path / f"edits-{i}.txt"
            edits_path.write_text(raw)
            argv += ["--edits", str(edits_path)]
    return subprocess.run(argv, capture_output=True, text=True)


def _changed_path(side="new", line=8, path="trigger.py", reason="Controls the outcome."):
    return {"side": side, "line": line, "path": path, "reason": reason}


@pytest.mark.parametrize(
    ("action", "path", "reason", "kept"),
    [
        ("keep", {"path": "trigger.py", "side": "new", "line": 8}, "Removes the guard.", True),
        ("keep", {"path": "trigger.py", "side": "new", "line": 8}, " ", False),
        ("keep", {"path": "trigger.py", "side": "new", "line": 8}, 42, False),
        ("keep", {"path": "trigger.py", "side": "new", "line": 9}, "Removes the guard.", False),
        ("keep", _changed_path(reason=""), "Removes the guard.", False),
        ("keep", None, "Removes the guard.", False),
        ("drop", {"path": "trigger.py", "side": "new", "line": 8}, "Removes the guard.", False),
    ],
)
def test_decision_reason_only_completes_an_otherwise_valid_keep(
    tmp_path, action, path, reason, kept
):
    author = _author("**Removed guard breaks requests.**")
    decision = {"index": 0, "action": action, "changed_path": path, "reason": reason}
    edits = _fence({"summary": "Guard removed.", "decisions": [decision]})
    result = _run_main(tmp_path, author, edits)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["comments"] == (author["comments"] if kept else [])


def test_main_accepts_multiple_edits_flags(tmp_path):
    author = _author("**A.** one", "**B.** two")
    author["comments"][0]["finder"] = "code"
    author["comments"][1]["finder"] = "intent"
    e0 = _fence(
        {
            "summary": "Bug A.",
            "decisions": [{"index": 0, "action": "keep", "changed_path": _changed_path()}],
        }
    )
    e1 = _fence({"summary": "Bug B.", "decisions": [{"index": 1, "action": "drop"}]})
    result = _run_main(tmp_path, author, [e0, e1])
    assert result.returncode == 0, result.stderr
    posted = json.loads(result.stdout)
    assert [c["body"] for c in posted["comments"]] == ["**A.** one"]
    assert posted["summary"] == "Bug A."


def test_cli_malformed_voice_correction_does_not_abort_batch(tmp_path):
    author = _author("**The check misses null.**", "**Missing fallback.**")
    edits = _fence(
        {
            "summary": "Two findings confirmed.",
            "decisions": [
                {
                    "index": 0,
                    "action": "keep",
                    "body": {"text": "Null bypasses validation."},
                    "changed_path": _changed_path(),
                },
                {"index": 1, "action": "keep", "body": [], "changed_path": _changed_path()},
            ],
        }
    )
    result = _run_main(tmp_path, author, edits)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["comments"] == author["comments"][1:]
    assert "voice-drop: dropped finding: comments[0].body" in result.stderr


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        {"path": "trigger.py"},
        _changed_path(line=True),
        _changed_path(line=9),
        _changed_path(side="old", line=5),
        _changed_path(side="old", line=8),
        _changed_path(path="unchanged.py"),
        _changed_path(reason="  "),
    ],
)
def test_cli_drops_unsubstantiated_keeps_without_dropping_other_findings(tmp_path, invalid):
    author = _author("**Unsupported bug.**", "**Removed guard breaks requests.**")
    edits = _fence(
        {
            "summary": "Unsupported bug is present.",
            "decisions": [
                {"index": 0, "action": "keep", "changed_path": invalid},
                {"index": 1, "action": "keep", "changed_path": _changed_path(side="old", line=4)},
            ],
        }
    )
    result = _run_main(tmp_path, author, edits, "--on-editor-error", "post-author")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"summary": "", "comments": author["comments"][1:]}
    assert "editor-drop: finding 0 has no valid changed-path evidence" in result.stderr
    assert "editor-bypassed" not in result.stderr


@pytest.mark.parametrize(
    ("diff", "filename"),
    [
        (
            "diff --git a/bin/start here b/bin/start here\nold mode 100755\nnew mode 100644\n",
            "bin/start here",
        ),
        (
            "diff --git a/old.py b/new.py\nsimilarity index 100%\n"
            "rename from old.py\nrename to new.py\n",
            "old.py",
        ),
        (
            "diff --git a/old.py b/new.py\nsimilarity index 100%\n"
            "rename from old.py\nrename to new.py\n",
            "new.py",
        ),
    ],
)
def test_cli_keeps_file_level_evidence_only_for_metadata_changes(tmp_path, diff, filename):
    author = _author("**Metadata regression.**", "**Unrelated content change.**")
    edits = _fence(
        {
            "summary": "Two findings confirmed.",
            "decisions": [
                {
                    "index": index,
                    "action": "keep",
                    "changed_path": {"path": path, "side": "file", "reason": "Changes invocation."},
                }
                for index, path in enumerate((filename, "content.py"))
            ],
        }
    )
    diff += (
        "diff --git a/content.py b/content.py\n--- a/content.py\n+++ b/content.py\n"
        "@@ -1 +1 @@\n-a\n+b\n"
    )
    result = _run_main(tmp_path, author, edits, diff_text=diff)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"summary": "", "comments": author["comments"][:1]}
    assert "editor-drop: finding 1 has no valid changed-path evidence" in result.stderr


def test_cli_drops_intent_omissions_without_a_finder_claim_even_if_verifier_quotes_one(tmp_path):
    claim = "Authenticated users can export CSV."
    intent = tmp_path / "intent.txt"
    intent.write_text(f"## PR description\n\n{claim}\n")
    author = _author("**CSV export is missing.**", "**Invented promise.**", "**Code bug.**")
    for comment in author["comments"][:2]:
        comment.update(finder="intent", type="intent")
    edits = _fence(
        {
            "summary": "Three findings confirmed.",
            "decisions": [
                {"index": index, "action": "keep", "missing_requirement": quote}
                for index, quote in enumerate((claim, "CSV exports are signed.", claim))
            ],
        }
    )
    result = _run_main(tmp_path, author, edits, "--intent", str(intent))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"summary": "", "comments": []}
    assert result.stderr.count("has no valid intent evidence") == 2
    assert result.stderr.count("has no valid changed-path evidence") == 1


@pytest.mark.parametrize("finder", ["intent", None])
def test_valid_verifier_evidence_does_not_replace_a_missing_intent_claim(tmp_path, finder):
    intent = tmp_path / "intent.txt"
    intent.write_text("Users can export CSV.\n")
    author = _author("**CSV export is missing.**")
    comment = author["comments"][0]
    comment.update(type="intent", path="trigger.py", line=8)
    if finder is not None:
        comment["finder"] = finder
    else:
        del comment["finder"]
    keep = _fence(
        {
            "summary": "CSV export is missing.",
            "decisions": [
                {
                    "index": 0,
                    "action": "keep",
                    "changed_path": {
                        "path": "trigger.py",
                        "side": "new",
                        "line": 8,
                        "reason": "No export.",
                    },
                }
            ],
        }
    )
    result = _run_main(tmp_path, author, keep, "--intent", str(intent))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"summary": "", "comments": []}
    assert "has no valid intent evidence" in result.stderr


@pytest.mark.parametrize(
    ("claim", "path", "changed_path", "kept"),
    [
        ("Users can export CSV.", "trigger.py", True, True),
        ("Users can export CSV.", "trigger.py", False, False),
        ("Users can export CSV.", "invalid.py", True, False),
        ("Invented promise.", "trigger.py", True, False),
    ],
)
def test_private_intent_requires_validated_location_causal_change_and_quoted_claim(
    tmp_path, claim, path, changed_path, kept
):
    intent = tmp_path / "intent.txt"
    intent.write_text("## PR description\n\nUsers can export CSV.\n")
    author = _author("**CSV export is missing.**")
    author["comments"][0].update(
        finder="intent", type="intent", intent_claim=claim, path=path, line=8
    )
    decision = {"index": 0, "action": "keep"}
    if changed_path:
        decision["changed_path"] = {
            "path": "trigger.py",
            "side": "new",
            "line": 8,
            "reason": "The added path does not support exports.",
        }
    else:
        decision["missing_requirement"] = claim
    edits = _fence(
        {
            "summary": "CSV export is missing.",
            "decisions": [decision],
        }
    )
    result = _run_main(tmp_path, author, edits, "--intent", str(intent))
    assert result.returncode == 0, result.stderr
    comments = json.loads(result.stdout)["comments"]
    assert bool(comments) is kept
    if kept:
        assert comments[0]["body"] == author["comments"][0]["body"]
        assert "intent_claim" not in comments[0]


def test_post_author_fallback_posts_the_draft_when_the_editor_miscounts(tmp_path):
    author = _author("**A.** one", "**B.** two")
    result = _run_main(tmp_path, author, _miscounting_edits(2), "--on-editor-error", "post-author")
    assert result.returncode == 0, result.stderr
    posted = json.loads(result.stdout)
    assert [c["body"] for c in posted["comments"]] == ["**A.** one", "**B.** two"]
    assert "editorial" in posted["summary"].lower()
    assert "warning=editor-bypassed category=edit-coverage" in result.stderr
    assert "edit-coverage" not in posted["summary"]


@pytest.mark.parametrize("bypass_editor", [False, True])
def test_author_only_paths_still_check_private_intent_claims(tmp_path, bypass_editor):
    intent = tmp_path / "intent.txt"
    intent.write_text("Users can export CSV.\n")
    author = _author("**CSV export is missing.**", "**Invented mismatch.**", "**No claim.**")
    for comment, claim in zip(
        author["comments"][:2], ["Users can export CSV.", "Invented promise."], strict=True
    ):
        comment.update(finder="intent", type="intent", intent_claim=claim)
    author["comments"][2].update(finder="intent", type="intent")
    edits = _miscounting_edits(3) if bypass_editor else None
    result = _run_main(
        tmp_path, author, edits, "--intent", str(intent), "--on-editor-error", "post-author"
    )
    assert result.returncode == 0, result.stderr
    assert [c["body"] for c in json.loads(result.stdout)["comments"]] == [
        "**CSV export is missing.**"
    ]


def test_published_intent_evidence_is_not_relocated_again_to_a_diff_duplicate(tmp_path):
    intent = tmp_path / "intent.txt"
    intent.write_text("Users can export CSV.\n")
    (tmp_path / "trigger.py").write_text("\n" * 2 + "added()\n" + "\n" * 4 + "added()\n")
    author = _author("**CSV export is missing.**")
    author["comments"][0].update(
        finder="intent",
        type="intent",
        intent_claim="Users can export CSV.",
        path="trigger.py",
        line=3,
        quote="added()",
    )
    edits = _fence(
        {
            "summary": "",
            "decisions": [
                {"index": 0, "action": "keep", "changed_path": _changed_path()},
            ],
        }
    )
    result = _run_main(tmp_path, author, edits, "--intent", str(intent), "--repo", str(tmp_path))
    assert result.returncode == 0, result.stderr
    [comment] = json.loads(result.stdout)["comments"]
    assert comment["line"] == 3
    assert "quote" not in comment


def test_discard_is_the_default_and_still_fails(tmp_path):
    author = _author("**A.** one", "**B.** two")
    result = _run_main(tmp_path, author, _miscounting_edits(2))
    assert result.returncode == 1
    assert "category=edit-coverage" in result.stderr


def test_post_author_fallback_composes_with_the_voice_warning(tmp_path):
    author = {
        "summary": "This change is risky.",
        "comments": [{"path": "a.py", "line": 1, "severity": "nit", "type": "polish", "body": "b"}],
    }
    result = _run_main(tmp_path, author, _miscounting_edits(1), "--on-editor-error", "post-author")
    assert result.returncode == 0, result.stderr
    assert "voice-warning" in result.stderr
    assert "warning=editor-bypassed" in result.stderr
    assert "editorial" in json.loads(result.stdout)["summary"].lower()


@pytest.mark.parametrize("bypass", [False, True])
def test_cli_filters_voice_violations_even_without_usable_verifier_output(tmp_path, bypass):
    author = _author("**Missing fallback.**", "**The check misses null.**")
    author["summary"] = "Null bypasses validation."
    edits = _miscounting_edits(2) if bypass else None
    flags = ["--on-editor-error", "post-author"] if bypass else []
    result = _run_main(tmp_path, author, edits, *flags)
    assert result.returncode == 0, result.stderr
    posted = json.loads(result.stdout)
    assert posted["comments"] == author["comments"][:1]
    assert "Null bypasses validation." not in posted["summary"]
    assert "voice-drop: dropped finding: comments[1].body opens with forbidden prefix 'The'" in (
        result.stderr
    )
    assert ("warning=editor-bypassed" in result.stderr) == bypass


def test_bounded_intent_keep_requires_the_claim_and_changed_code(tmp_path):
    claim = "Exports retain their original file names."
    intent = tmp_path / "intent.txt"
    intent.write_text(claim)
    author = _author(
        "**Names change.**",
        "**Unpromised format.**",
        "**Missing evidence.**",
        "**No changed line.**",
        "**Code bug.**",
    )
    for c in author["comments"][:-1]:
        c.update(finder="intent", type="intent")
    decisions = [
        {
            "index": i,
            "action": "keep",
            "changed_path": _changed_path(line=4, side="old"),
            "intent_quote": q,
        }
        for i, q in enumerate((claim, "All exports are compressed.", None, claim, None))
    ]
    del decisions[3]["changed_path"]
    raw = _fence({"summary": "Five findings.", "decisions": decisions})
    result = _run_main(tmp_path, author, raw, "--intent", str(intent), "--require-intent-quote")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "summary": "",
        "comments": [author["comments"][0], author["comments"][4]],
    }
    assert result.stderr.count("lacks a matching intent quote") == 2


def test_merge_preserves_description_routing_if_only_duplicate_was_marked():
    author = _author("**Stale claim.**", "**Same stale claim.**", "**Unrelated bug.**")
    author["comments"][0].update(finder="intent", type="intent", description_only=True)
    author["comments"][1].update(finder="intent", type="intent")
    edits = apply_edits.EditorPayload.model_validate(
        {
            "summary": "Two findings stand.",
            "decisions": [
                {"index": 0, "action": "drop"},
                {"index": 1, "action": "keep", "merge_indices": [0]},
                {"index": 2, "action": "keep"},
            ],
        }
    )
    assert apply_edits.apply_edits(author, edits, bounded=True)["comments"] == [
        {**author["comments"][1], "description_only": True},
        author["comments"][2],
    ]


def test_description_classification_can_only_be_overridden_for_intent_findings():
    author = _author("**Code needs changing.**", "**Other code needs changing.**")
    author["comments"][0].update(finder="intent", type="intent", description_only=True)
    decisions = [
        {"index": 0, "action": "keep", "description_only": False},
        {"index": 1, "action": "keep", "description_only": True},
    ]
    edits = apply_edits._parse_edits(_fence({"summary": "Two code fixes.", "decisions": decisions}))
    assert apply_edits.apply_edits(author, edits, bounded=True)["comments"] == [
        {**author["comments"][0], "description_only": False},
        author["comments"][1],
    ]


def test_cli_keeps_only_intent_omissions_quoting_a_supplied_claim(tmp_path):
    claim = "Authenticated users can export CSV."
    intent = tmp_path / "intent.txt"
    intent.write_text(f"## PR description\n\n{claim}\n")
    author = _author("**CSV export is missing.**", "**Invented promise.**", "**Code bug.**")
    for comment in author["comments"][:2]:
        comment.update(finder="intent", type="intent")
    edits = _fence(
        {
            "summary": "Three findings confirmed.",
            "decisions": [
                {"index": index, "action": "keep", "missing_requirement": quote}
                for index, quote in enumerate((claim, "CSV exports are signed.", claim))
            ],
        }
    )
    result = _run_main(tmp_path, author, edits, "--intent", str(intent), "--bounded")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"summary": "", "comments": author["comments"][:1]}
    assert result.stderr.count("has no valid changed-path evidence") == 2
