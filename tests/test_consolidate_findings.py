"""Offline regressions for consolidation after independent Finder verification."""

import json
import subprocess
from pathlib import Path

import pytest
from test_anchor_findings import anchor_findings
from test_apply_edits import _fence, _run_main

DIFF = """diff --git a/rate.py b/rate.py
--- a/rate.py
+++ b/rate.py
@@ -0,0 +1,3 @@
+def rate(total):
+    return 1 / total
+rate(0)
"""
REQUIREMENT = "The rate helper must handle an empty input."
CODE_SUMMARY = "Empty input makes the rate helper divide by zero."
INTENT_SUMMARY = "Empty input does not meet the rate requirement."
CODE = {
    "finder": "code",
    "type": "bug",
    "path": "rate.py",
    "line": 2,
    "quote": "return 1 / total",
    "severity": "important",
    "confidence": 94,
    "body": "Calling `rate(0)` raises `ZeroDivisionError`. Guard `total == 0`.",
}
INTENT = {
    **CODE,
    "finder": "intent",
    "type": "intent",
    "confidence": 100,
    "body": "Empty input fails: `rate(0)` divides by zero. Handle `total == 0`.",
}


def _decision(index, finding):
    decision = {"action": "keep", "index": index}
    if finding["finder"] == "intent":
        return {**decision, "missing_requirement": REQUIREMENT, "description_only": False}
    return {
        **decision,
        "changed_path": {
            "path": finding["path"],
            "side": "new",
            "line": finding["line"],
            "reason": "The divisor is not checked.",
        },
    }


def _author_and_edits(findings, decisions=None, summaries=None):
    if decisions is None:
        decisions = [_decision(i, finding) for i, finding in enumerate(findings)]
    if summaries is None:
        summaries = {"code": CODE_SUMMARY, "intent": INTENT_SUMMARY}
    batches = {}
    for finding, decision in zip(findings, decisions, strict=True):
        finder = finding["finder"]
        batches.setdefault(finder, {"decisions": [], "summary": summaries.get(finder, "")})[
            "decisions"
        ].append(decision)
    return {"summary": "", "comments": findings}, [_fence(batch) for batch in batches.values()]


def _commit_source(repo, path, source):
    def git(*args):
        subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)

    git("init", "-q")
    (repo / path).write_text(source)
    git("add", "--", path)
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "HEAD")


def test_frozen_requirement_and_code_keep_independently_but_publish_one_finding(tmp_path):
    intent = tmp_path / "intent.txt"
    intent.write_text(REQUIREMENT)
    for findings in ([CODE, INTENT], [INTENT, CODE]):
        author, edits = _author_and_edits(findings)
        result = _run_main(
            tmp_path,
            author,
            edits,
            "--intent",
            str(intent),
            "--require-intent-quote",
            diff_text=DIFF,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {
            "summary": CODE_SUMMARY,
            "comments": [{**CODE, "confidence": 100}],
        }


@pytest.mark.parametrize("source", ["selected", "findings"])
def test_saved_pr152_candidates_produce_one_comment_and_one_summary_mention(tmp_path, source):
    fixture = json.loads((Path(__file__).parent / "fixtures/pr152-cross-role.json").read_text())
    findings = fixture[source]["comments"]
    code_summary, intent_summary = fixture["findings"]["summary"].split("\n\n")
    evidence = _decision(0, findings[0])["changed_path"]
    decisions = [
        {"action": "keep", "index": i, "changed_path": evidence} for i in range(len(findings))
    ]
    # The archived Verifier reworded the selected Intent comment for voice.
    if source == "selected":
        decisions[1]["body"] = fixture["findings"]["comments"][1]["body"]
    author, edits = _author_and_edits(
        findings, decisions, summaries={"code": code_summary, "intent": intent_summary}
    )
    diagnostics = tmp_path / "diagnostics.json"
    result = _run_main(
        tmp_path,
        author,
        edits,
        "--diagnostics",
        str(diagnostics),
        diff_text=fixture["diff"],
    )
    assert result.returncode == 0, result.stderr
    assert "cross-role-consolidate: merged 1 duplicate(s) across 1 group(s)" in result.stderr
    assert json.loads(result.stdout) == {
        "summary": code_summary,
        "comments": [{**findings[0], "confidence": 100}],
    }
    assert json.loads(diagnostics.read_text()) == {
        "merges": [
            {
                "kept_index": 0,
                "anchor_index": 0,
                "merged_indices": [1],
                "matched_facts": {
                    "failure": "zero_division",
                    "trigger": "coverage_percent(0,0)",
                    "remedy": "guard:total==0",
                },
                "sources": [
                    {
                        "index": i,
                        "batch": i,
                        "finder": finding["finder"],
                        "severity": "important",
                        "type": finding["type"],
                        "confidence": finding["confidence"],
                        "finding": {**finding, "body": decisions[i].get("body", finding["body"])},
                        "decision": {**decisions[i], "merge_indices": []},
                    }
                    for i, finding in enumerate(findings)
                ],
            }
        ]
    }


@pytest.mark.parametrize(
    "change",
    [
        {"body": "Invalid rate truncates fractional results. Fix the rounding."},
        {"body": INTENT["body"].replace("rate(0)", "other_rate(0)")},
        {"body": INTENT["body"].replace("rate(0)", "rate(0, 0)")},
        {"body": INTENT["body"].replace("total == 0", "count == 0")},
        {"body": INTENT["body"].replace("Handle", "Reject")},
        {"body": INTENT["body"].replace("divides by zero", "throws an error")},
        {"body": INTENT["body"].replace("divides by zero", "divides by zero in recovery mode")},
        {"body": "Empty input must yield zero rather than no value."},
        {"body": "Rate divides by zero."},
        {"finder": "code", "type": "bug"},
        {"finder": "security", "type": "bug"},
        {"severity": "pre_existing"},
        {"path": "other.py"},
        {"line": 3},
        {"line": 0},
        {"quote": "rate(0)"},
    ],
)
def test_location_and_partial_facts_are_not_enough_to_merge(tmp_path, change):
    other = {**INTENT, **change}
    author, edits = _author_and_edits([CODE, other])
    intent = tmp_path / "intent.txt"
    intent.write_text(REQUIREMENT)
    result = _run_main(tmp_path, author, edits, "--intent", str(intent), diff_text=DIFF)
    assert result.returncode == 0, result.stderr
    expected = 1 if change in ({"path": "other.py"}, {"line": 0}) else 2
    assert len(json.loads(result.stdout)["comments"]) == expected
    assert "cross-role-consolidate:" not in result.stderr


def test_consolidation_prefers_an_inline_anchor_to_a_head_corroborated_off_diff_quote(tmp_path):
    _commit_source(tmp_path, "head.py", "".join(f"committed_{n}\n" for n in (*range(1, 14), 7, 8)))
    code = {**CODE, "path": "head.py", "line": 8, "end_line": 14, "quote": "", "severity": "nit"}
    intent = {**INTENT, "path": "head.py", "line": 7, "end_line": 8, "quote": "committed_7"}
    diff = "--- a/head.py\n+++ b/head.py\n@@ -8,0 +8,8 @@\n" + "".join(
        f"+committed_{line}\n" for line in (*range(8, 14), 7, 8)
    )
    requirement = tmp_path / "intent.txt"
    requirement.write_text(REQUIREMENT)
    author, edits = _author_and_edits([code, intent])
    result = _run_main(
        tmp_path,
        author,
        edits,
        "--checkout",
        str(tmp_path),
        "--intent",
        str(requirement),
        diff_text=diff,
    )
    assert result.returncode == 0, result.stderr
    [finding] = json.loads(result.stdout)["comments"]
    assert finding["finder"] == "intent"
    assert (finding["line"], finding["end_line"], finding["quote"]) == (8, 14, "")


def test_description_only_is_never_absorbed(tmp_path):
    author, edits = _author_and_edits(
        [CODE, INTENT], [_decision(0, CODE), {**_decision(1, INTENT), "description_only": True}]
    )
    intent = tmp_path / "intent.txt"
    intent.write_text(REQUIREMENT)
    result = _run_main(tmp_path, author, edits, "--intent", str(intent), diff_text=DIFF)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["comments"] == [CODE, {**INTENT, "description_only": True}]


@pytest.mark.parametrize(("expr", "count"), [("2 / total", 2), ("1  / total", 1)])
def test_failing_expressions_must_agree_when_both_are_named(tmp_path, expr, count):
    quote = "return 1 / total, 2 / total"
    code = {
        **CODE,
        "quote": quote,
        "body": CODE["body"].replace("raises", "reaches `1 / total` and raises"),
    }
    intent_finding = {
        **INTENT,
        "quote": quote,
        "body": INTENT["body"].replace("divides by zero", f"reaches `{expr}` and divides by zero"),
    }
    author, edits = _author_and_edits([code, intent_finding])
    intent = tmp_path / "intent.txt"
    intent.write_text(REQUIREMENT)
    result = _run_main(
        tmp_path,
        author,
        edits,
        "--intent",
        str(intent),
        diff_text=DIFF.replace(CODE["quote"], quote),
    )
    assert result.returncode == 0, result.stderr
    comments = json.loads(result.stdout)["comments"]
    assert len(comments) == count
    if count == 2:
        assert comments == [code, {**intent_finding, "description_only": False}]


def test_strongest_severity_and_valid_quote_based_anchor_survive_in_any_order(tmp_path):
    code = {**CODE, "severity": "nit", "end_line": 3}
    _commit_source(tmp_path, "rate.py", "def rate(total):\n    return 1 / total\nrate(0)\n# EOF\n")
    intent_finding = {**INTENT, "end_line": 4}
    requirement = tmp_path / "intent.txt"
    requirement.write_text(REQUIREMENT)
    for findings in ([code, intent_finding], [intent_finding, code]):
        author, edits = _author_and_edits(findings)
        result = _run_main(
            tmp_path,
            author,
            edits,
            "--checkout",
            str(tmp_path),
            "--intent",
            str(requirement),
            diff_text=DIFF,
        )
        assert result.returncode == 0, result.stderr
        final = json.loads(result.stdout)
        assert final == {
            "summary": INTENT_SUMMARY,
            "comments": [{**intent_finding, "line": 2, "end_line": 3, "description_only": False}],
        }
        assert anchor_findings.split_findings(
            final["comments"], anchor_findings.Diff.parse(DIFF)
        ) == (
            final["comments"],
            [],
            [],
        )


@pytest.mark.parametrize(
    ("code_score", "intent_score", "expected"), [(94, 100, 100), (None, 100, 100), (None, None, 98)]
)
def test_strongest_merged_confidence_ranks_at_cap(
    tmp_path, monkeypatch, code_score, intent_score, expected
):
    monkeypatch.setenv("MAX_FINDINGS", "1")
    code = {**CODE, "confidence": code_score}
    other = {
        **CODE,
        "line": 3,
        "quote": "rate(0)",
        "confidence": 98,
        "body": "Remove the stray call.",
    }
    author, edits = _author_and_edits([code, other, {**INTENT, "confidence": intent_score}])
    intent = tmp_path / "intent.txt"
    intent.write_text(REQUIREMENT)
    result = _run_main(
        tmp_path, author, edits, "--intent", str(intent), "--cap-findings", diff_text=DIFF
    )
    assert result.returncode == 0, result.stderr
    assert "cross-role-consolidate: merged 1 duplicate(s)" in result.stderr
    assert "truncated_count=1" in result.stderr
    [winner] = json.loads(result.stdout)["comments"]
    assert (winner["confidence"], winner["body"]) == (
        expected,
        CODE["body"] if expected == 100 else other["body"],
    )


@pytest.mark.parametrize(("path", "surface"), [("rate.py", 1), ("untouched.py", 2)])
def test_consolidation_preserves_file_or_body_delivery(tmp_path, path, surface):
    _commit_source(tmp_path, path, "def rate(total):\n    return 1 / total\nrate(0)\n# EOF\n")
    diff = DIFF
    evidence = _decision(0, CODE)
    if path == "untouched.py":
        diff = (
            "diff --git a/previous.py b/untouched.py\n"
            "similarity index 100%\nrename from previous.py\nrename to untouched.py\n"
        )
        evidence["changed_path"] = {"path": path, "side": "file", "reason": "Renamed file."}
    code, intent_finding = (
        {**finding, "path": path, "end_line": 4, "quote": None} for finding in (CODE, INTENT)
    )
    author, edits = _author_and_edits(
        [code, intent_finding], [evidence, _decision(1, intent_finding)]
    )
    intent = tmp_path / "intent.txt"
    intent.write_text(REQUIREMENT)
    result = _run_main(
        tmp_path,
        author,
        edits,
        "--checkout",
        str(tmp_path),
        "--intent",
        str(intent),
        diff_text=diff,
    )
    assert result.returncode == 0, result.stderr
    final = json.loads(result.stdout)
    assert final["comments"] == [{**code, "confidence": 100}]
    split = anchor_findings.split_findings(
        final["comments"], anchor_findings.Diff.parse(diff), anchor_findings.HeadSource(tmp_path)
    )
    assert split[surface] == final["comments"]
    assert sum(map(len, split)) == 1


def test_three_batches_keep_security_and_a_partially_absorbed_batch_summary(tmp_path):
    security = {**CODE, "finder": "security", "body": "Debug output exposes customer data."}
    other = {**INTENT, "body": "Fractional input must retain precision.", "line": 3}
    summaries = {
        "code": CODE_SUMMARY,
        "intent": "Retain fractional precision.",
        "security": "Hide customer data.",
    }
    author, edits = _author_and_edits([CODE, INTENT, security, other], summaries=summaries)
    intent = tmp_path / "intent.txt"
    intent.write_text(REQUIREMENT)
    result = _run_main(tmp_path, author, edits, "--intent", str(intent), diff_text=DIFF)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "summary": "\n\n".join(summaries.values()),
        "comments": [{**CODE, "confidence": 100}, security, {**other, "description_only": False}],
    }


def test_ambiguous_overlap_does_not_absorb_either_same_role_finding(tmp_path):
    code_range = {**CODE, "line": 1, "end_line": 2}
    author, edits = _author_and_edits([CODE, code_range, INTENT])
    intent = tmp_path / "intent.txt"
    intent.write_text(REQUIREMENT)
    result = _run_main(tmp_path, author, edits, "--intent", str(intent), diff_text=DIFF)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["comments"] == [
        CODE,
        code_range,
        {**INTENT, "description_only": False},
    ]


@pytest.mark.parametrize("case", ["missing", "repeated", "cross_role_merge"])
def test_invalid_decision_coverage_still_fails_closed(tmp_path, case):
    decisions = [_decision(0, CODE), _decision(1, INTENT)]
    if case == "repeated":
        decisions[1]["index"] = 0
    if case == "cross_role_merge":
        decisions[0]["merge_indices"] = [1]
        decisions[1]["action"] = "drop"
    author, edits = _author_and_edits([CODE, INTENT], decisions)
    diagnostics = tmp_path / "diagnostics.json"
    result = _run_main(
        tmp_path,
        author,
        edits[:1] if case == "missing" else edits,
        "--diagnostics",
        str(diagnostics),
        diff_text=DIFF,
    )
    assert result.returncode == 1
    assert "category=edit-coverage" in result.stderr
    assert not result.stdout and not diagnostics.exists()


@pytest.mark.parametrize("case", ["description", "voice", "changed_path", "skip", "empty"])
def test_consolidation_does_not_bypass_verification_or_author_gates(tmp_path, case):
    findings = [CODE, INTENT]
    if case == "voice":
        findings[1] = {**INTENT, "body": "The bug is real. " + INTENT["body"]}
    decisions = [_decision(i, f) for i, f in enumerate(findings)]
    if case == "changed_path":
        decisions[0]["changed_path"]["reason"] = ""
    author, edits = _author_and_edits(findings, decisions)
    intent = tmp_path / "intent.txt"
    intent.write_text(REQUIREMENT if case != "description" else "A different requirement.")
    diagnostics = tmp_path / "diagnostics.json"
    if case == "empty":
        author["comments"] = []
        edits = _fence({"summary": "", "decisions": []})
    result = _run_main(
        tmp_path,
        author,
        None if case == "skip" else edits,
        "--intent",
        str(intent),
        "--require-intent-quote",
        "--diagnostics",
        str(diagnostics),
        diff_text=DIFF,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(diagnostics.read_text()) == {"merges": []}
    assert len(json.loads(result.stdout)["comments"]) == {"skip": 2, "empty": 0}.get(case, 1)
