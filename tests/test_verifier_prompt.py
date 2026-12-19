"""Tests for daemon/verifier_prompt.py and the Verifier batching pipeline (#353).

Covers the acceptance criteria for #353:
- PR description reaches the Verifier ONLY for Intent finder comments (never for
  Code or Security findings, even when an intent file exists on the same PR).
- Duplicates within one Finder type arrive in the same batch and collapse to one
  when the Verifier keeps one and drops the rest.
- The same issue from two Finder types lands in separate batches so each Finder
  type is judged separately.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DAEMON = REPO_ROOT / "daemon"


def _load(name: str):
    path = DAEMON / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


verifier_prompt = _load("verifier_prompt")
merge_findings = _load("merge_findings")
apply_edits = _load("apply_edits")

SAMPLE_DIFF = "10│+    query = f'SELECT * FROM users WHERE id = {uid}'\n"
SAMPLE_INTENT = (
    "# PR Title: Use parameterized queries\n\n## Description\nSwitches all SQL to bound params.\n"
)


def _finding(finder: str | None = "code", **overrides) -> dict:
    f = {
        "path": "src/db.py",
        "line": 10,
        "severity": "important",
        "type": "intent" if finder == "intent" else "bug",
        "body": "**SQL injection.** `uid` is interpolated into the query string.",
        "confidence": 90,
    }
    if finder is not None:
        f["finder"] = finder
    f.update(overrides)
    return f


def _wrap(payload: dict) -> str:
    return f"```json\n{json.dumps(payload)}\n```\n"


# --- PR description isolation ------------------------------------------------


def test_pr_description_is_omitted_for_code_findings():
    author = {"summary": "PR claims bound params.", "comments": [_finding("code")]}
    batches = verifier_prompt.partition_batches(author)
    assert len(batches) == 1
    finder, payload = batches[0]
    assert payload["summary"] == ""
    prompt = verifier_prompt.build_prompt(finder, payload, SAMPLE_DIFF, intent_text=SAMPLE_INTENT)
    assert "WHAT THE CHANGE SAYS IT DOES" not in prompt
    assert "Use parameterized queries" not in prompt
    assert "Switches all SQL to bound params." not in prompt
    assert "PR claims bound params." not in prompt


def test_pr_description_is_omitted_for_security_findings():
    author = {"summary": "s", "comments": [_finding("security")]}
    finder, payload = verifier_prompt.partition_batches(author)[0]
    prompt = verifier_prompt.build_prompt(finder, payload, SAMPLE_DIFF, intent_text=SAMPLE_INTENT)
    assert "WHAT THE CHANGE SAYS IT DOES" not in prompt
    assert "Switches all SQL to bound params." not in prompt


def test_pr_description_is_included_for_intent_findings():
    author = {"summary": "s", "comments": [_finding("intent")]}
    finder, payload = verifier_prompt.partition_batches(author)[0]
    prompt = verifier_prompt.build_prompt(finder, payload, SAMPLE_DIFF, intent_text=SAMPLE_INTENT)
    assert "=== WHAT THE CHANGE SAYS IT DOES (for intent findings) ===" in prompt
    assert "Switches all SQL to bound params." in prompt


def test_prompt_lists_voice_violations_for_the_batch_at_original_indices():
    author = {
        "summary": "The draft summary fails voice but is not a finding.",
        "comments": [
            _finding("code", body="**The first finding fails voice.**"),
            _finding("intent"),
            _finding("intent", body="**The last finding fails voice.**"),
        ],
    }
    batches = dict(verifier_prompt.partition_batches(author))
    prompt = verifier_prompt.build_prompt("intent", batches["intent"], SAMPLE_DIFF)
    section = prompt.split("=== INLINE COMMENT VOICE VIOLATIONS ===\n")[1].split("\n\n===")[0]
    assert section == "comments[2].body opens with forbidden prefix 'The'"


def test_mixed_pr_sends_pr_description_only_to_intent_batch(tmp_path):
    # A PR with both Code and Intent findings: the Code Verifier batch must not
    # see the PR description, while the Intent Verifier batch receives it.
    author = {
        "summary": "s",
        "comments": [
            _finding("code", body="**SQL injection.** Raw f-string query."),
            _finding("intent", body="**Description mismatch.** PR claims bound params."),
        ],
    }
    written = verifier_prompt.write_batch_prompts(
        author, SAMPLE_DIFF, tmp_path, intent_text=SAMPLE_INTENT
    )
    by_finder = {finder: path.read_text() for finder, path in written}
    assert set(by_finder) == {"code", "intent"}
    assert "WHAT THE CHANGE SAYS IT DOES" not in by_finder["code"]
    assert "Switches all SQL to bound params." not in by_finder["code"]
    assert "=== WHAT THE CHANGE SAYS IT DOES (for intent findings) ===" in by_finder["intent"]
    assert "Switches all SQL to bound params." in by_finder["intent"]


def test_write_batch_prompts_scopes_and_reduces_each_batch(tmp_path):
    geometry = "M 10 20 " + "L 30 40 " * 20 + "Z"
    diff = (
        "diff --git a/icon.svg b/icon.svg\n"
        "--- a/icon.svg\n"
        "+++ b/icon.svg\n"
        "@@ -1 +1 @@\n"
        f'-<path d="{geometry}"/>\n+<path d="{geometry}" fill="red"/>\n'
        "diff --git a/src/db.py b/src/db.py\n"
        "--- a/src/db.py\n"
        "+++ b/src/db.py\n"
        "@@ -1 +1 @@\n-old\n+new\n"
    )
    author = {
        "summary": "",
        "comments": [
            _finding("code", path="icon.svg", line=1),
            _finding("security", path="src/db.py", line=1),
        ],
    }

    written = verifier_prompt.write_batch_prompts(
        author, diff, tmp_path, full_diff_path=".pr-review-diff.txt"
    )
    prompts = {finder: path.read_text() for finder, path in written}

    assert geometry not in prompts["code"]
    assert "[… " in prompts["code"]
    assert "src/db.py" not in prompts["code"]
    assert "icon.svg" not in prompts["security"]
    assert "`.pr-review-diff.txt`" in prompts["security"]


# --- Finder-type batching and duplicate handling -----------------------------


def test_duplicates_within_one_finder_type_share_a_batch_and_preserve_indices():
    author = {
        "summary": "s",
        "comments": [
            _finding("code", body="**SQL injection.** Model 1 report."),
            _finding("intent", body="**Claim mismatch.** Intent report."),
            _finding("code", body="**SQL injection.** Model 2 duplicate."),
        ],
    }
    batches = dict(verifier_prompt.partition_batches(author))
    assert [c["index"] for c in batches["code"]["comments"]] == [0, 2]
    assert [c["index"] for c in batches["intent"]["comments"]] == [1]
    # Input author is not mutated with `index`.
    assert all("index" not in c for c in author["comments"])


def test_same_issue_from_two_finder_types_gets_separate_batches():
    same_body = "**SQL injection.** `uid` is interpolated into the query string."
    author = {
        "summary": "s",
        "comments": [
            _finding("code", body=same_body),
            _finding("security", body=same_body),
        ],
    }
    batches = verifier_prompt.partition_batches(author)
    assert [finder for finder, _ in batches] == ["code", "security"]
    assert [c["index"] for c in batches[0][1]["comments"]] == [0]
    assert [c["index"] for c in batches[1][1]["comments"]] == [1]


def test_legacy_finding_without_finder_falls_back_by_type():
    author = {
        "summary": "s",
        "comments": [
            _finding(None, type="bug"),
            _finding(None, type="intent"),
        ],
    }
    batches = dict(verifier_prompt.partition_batches(author))
    assert set(batches) == {"default", "intent"}
    default_prompt = verifier_prompt.build_prompt(
        "default", batches["default"], SAMPLE_DIFF, intent_text=SAMPLE_INTENT
    )
    intent_prompt = verifier_prompt.build_prompt(
        "intent", batches["intent"], SAMPLE_DIFF, intent_text=SAMPLE_INTENT
    )
    assert "WHAT THE CHANGE SAYS IT DOES" not in default_prompt
    assert "WHAT THE CHANGE SAYS IT DOES" in intent_prompt


# --- End-to-end: merge -> verifier_prompt CLI -> apply_edits CLI -------------


def test_end_to_end_dedup_within_finder_and_separate_across_finders(tmp_path):
    # Two Code finders report the same SQL injection (indices 0 and 1);
    # Security finder reports the same location (index 2);
    # Intent finder reports a description mismatch at the same location (index 3).
    code_1 = _wrap(
        {
            "summary": "SQL injection.",
            "comments": [_finding(None, type="bug", body="**SQL injection.** Model 1.")],
        }
    )
    code_2 = _wrap(
        {
            "summary": "SQL injection.",
            "comments": [_finding(None, type="bug", body="**SQL injection.** Model 2 duplicate.")],
        }
    )
    sec = _wrap(
        {
            "summary": "Security issue.",
            "comments": [_finding(None, type="bug", body="**SQL injection.** OWASP A03.")],
        }
    )
    intent = _wrap(
        {
            "summary": "Intent mismatch.",
            "comments": [
                _finding(
                    None, type="intent", body="**Description mismatch.** Bound params missing."
                )
            ],
        }
    )

    merged = merge_findings.merge(
        [code_1, code_2, sec, intent], labels=["code", "code", "security", "intent"]
    )
    assert len(merged.comments) == 4
    assert [c.finder for c in merged.comments] == ["code", "code", "security", "intent"]

    author_file = tmp_path / ".pr-review-author.json"
    diff_file = tmp_path / ".pr-review-diff.txt"
    intent_file = tmp_path / ".pr-review-intent.md"
    author_file.write_text(merged.model_dump_json())
    diff_file.write_text(
        "--- a/src/db.py\n+++ b/src/db.py\n@@ -6 +10 @@\n"
        "-    query = bound_sql(uid)\n" + SAMPLE_DIFF.split("│", 1)[1]
    )
    intent_file.write_text(SAMPLE_INTENT)

    prompt_run = subprocess.run(
        [
            "python3",
            str(DAEMON / "verifier_prompt.py"),
            "--author",
            str(author_file),
            "--diff",
            str(diff_file),
            "--intent",
            str(intent_file),
            "--out-dir",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    batch_rows = [line.split("\t") for line in prompt_run.stdout.strip().splitlines()]
    assert [r[0] for r in batch_rows] == ["code", "security", "intent"]

    # PR description reaches ONLY the intent prompt.
    for finder, prompt_path in batch_rows:
        text = Path(prompt_path).read_text()
        assert "6│-    query = bound_sql(uid)" in text
        assert SAMPLE_DIFF in text
        if finder == "intent":
            assert "Switches all SQL to bound params." in text
        else:
            assert "Switches all SQL to bound params." not in text

    # Simulated Verifier outputs:
    # - code batch collapses duplicate (keeps 0, drops 1)
    # - security batch judges index 2 separately (keeps 2)
    # - intent batch judges index 3 separately (keeps 3)
    code_edit = tmp_path / "edit-code.txt"
    sec_edit = tmp_path / "edit-sec.txt"
    intent_edit = tmp_path / "edit-intent.txt"
    changed_path = {
        "path": "src/db.py",
        "side": "new",
        "line": 10,
        "reason": "Replacing a bound parameter with interpolation allows raw input in the query.",
    }
    code_edit.write_text(
        _wrap(
            {
                "summary": "SQL injection in `src/db.py`.",
                "decisions": [
                    {"index": 0, "action": "keep", "changed_path": changed_path},
                    {"index": 1, "action": "drop"},
                ],
            }
        )
    )
    sec_edit.write_text(
        _wrap(
            {
                "summary": "OWASP A03 injection in `src/db.py`.",
                "decisions": [{"index": 2, "action": "keep", "changed_path": changed_path}],
            }
        )
    )
    intent_edit.write_text(
        _wrap(
            {
                "summary": "PR claims parameterized queries, but raw SQL runs.",
                "decisions": [{"index": 3, "action": "keep", "changed_path": changed_path}],
            }
        )
    )

    apply_run = subprocess.run(
        [
            "python3",
            str(DAEMON / "apply_edits.py"),
            "--author",
            str(author_file),
            "--diff",
            str(diff_file),
            "--edits",
            str(code_edit),
            "--edits",
            str(sec_edit),
            "--edits",
            str(intent_edit),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    final = json.loads(apply_run.stdout)
    # Code duplicate collapsed to 1; security and intent findings each survived independently.
    assert [(c["finder"], c["body"]) for c in final["comments"]] == [
        ("code", "**SQL injection.** Model 1."),
        ("security", "**SQL injection.** OWASP A03."),
        ("intent", "**Description mismatch.** Bound params missing."),
    ]
