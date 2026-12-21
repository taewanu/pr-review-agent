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
import random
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
SAMPLE_PATCH = (
    "--- a/src/db.py\n+++ b/src/db.py\n@@ -6 +10 @@\n"
    "-    query = bound_sql(uid)\n" + SAMPLE_DIFF.split("│", 1)[1]
)
PARSED_DIFF = verifier_prompt.Diff.parse(SAMPLE_PATCH)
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
    prompt = verifier_prompt.build_prompt(finder, payload, PARSED_DIFF, intent_text=SAMPLE_INTENT)
    assert "WHAT THE CHANGE SAYS IT DOES" not in prompt
    assert "Use parameterized queries" not in prompt
    assert "Switches all SQL to bound params." not in prompt
    assert "PR claims bound params." not in prompt


def test_pr_description_is_omitted_for_security_findings():
    author = {"summary": "s", "comments": [_finding("security")]}
    finder, payload = verifier_prompt.partition_batches(author)[0]
    prompt = verifier_prompt.build_prompt(finder, payload, PARSED_DIFF, intent_text=SAMPLE_INTENT)
    assert "WHAT THE CHANGE SAYS IT DOES" not in prompt
    assert "Switches all SQL to bound params." not in prompt


def test_pr_description_is_included_for_intent_findings():
    author = {"summary": "s", "comments": [_finding("intent")]}
    finder, payload = verifier_prompt.partition_batches(author)[0]
    prompt = verifier_prompt.build_prompt(finder, payload, PARSED_DIFF, intent_text=SAMPLE_INTENT)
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
    prompt = verifier_prompt.build_prompt("intent", batches["intent"], PARSED_DIFF)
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
        author, PARSED_DIFF, tmp_path, intent_text=SAMPLE_INTENT
    )
    by_finder = {finder: path.read_text() for finder, path in written}
    assert set(by_finder) == {"code", "intent"}
    assert "WHAT THE CHANGE SAYS IT DOES" not in by_finder["code"]
    assert "Switches all SQL to bound params." not in by_finder["code"]
    assert "=== WHAT THE CHANGE SAYS IT DOES (for intent findings) ===" in by_finder["intent"]
    assert "Switches all SQL to bound params." in by_finder["intent"]


def test_write_batch_prompts_scope_exact_svg_evidence_to_its_batch(tmp_path):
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
        author, verifier_prompt.Diff.parse(diff), tmp_path
    )
    prompts = {finder: path.read_text() for finder, path in written}

    assert geometry in prompts["code"]
    assert "[… " not in prompts["code"]
    assert "src/db.py" not in prompts["code"]
    assert "icon.svg" not in prompts["security"]
    assert "`.pr-review-diff.txt`" not in prompts["security"]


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
        "default", batches["default"], PARSED_DIFF, intent_text=SAMPLE_INTENT
    )
    intent_prompt = verifier_prompt.build_prompt(
        "intent", batches["intent"], PARSED_DIFF, intent_text=SAMPLE_INTENT
    )
    assert "WHAT THE CHANGE SAYS IT DOES" not in default_prompt
    assert "WHAT THE CHANGE SAYS IT DOES" in intent_prompt


def test_excerpt_union_covers_every_citation_without_out_of_bounds_or_duplicate_rows():
    rng = random.Random(0)
    context = verifier_prompt.CONTEXT_ROWS
    for _ in range(200):
        size = rng.randint(1, 100)
        citations = sorted(rng.choices(range(1, size + 1), k=rng.randint(1, 7)))
        ends = [rng.randint(start, min(size, start + 5)) for start in citations]
        patch = f"--- /dev/null\n+++ b/src/db.py\n@@ -0,0 +1,{size} @@\n"
        patch += "".join(f"+source_{line}\n" for line in range(1, size + 1))
        candidates = [
            _finding(index=i, line=start, end_line=end)
            for i, (start, end) in enumerate(zip(citations, ends, strict=True))
        ]
        for finder in ("code", "security"):
            prompt = verifier_prompt.build_prompt(
                finder,
                {"comments": candidates},
                verifier_prompt.Diff.parse(patch),
                intent_text=SAMPLE_INTENT,
            )
            assert SAMPLE_INTENT not in prompt
            actual = [int(row.split("│")[0]) for row in prompt.splitlines() if "│+source_" in row]
            expected = {
                line
                for start, end in zip(citations, ends, strict=True)
                for line in range(max(1, start - context), min(size, end + context) + 1)
            }
            assert actual == sorted(expected)


def test_excerpts_exclude_other_paths_and_hunks_and_mark_missing_citations():
    patch = SAMPLE_PATCH + (
        "@@ -79 +83 @@\n-uncited_old\n+uncited_new\n"
        "diff --git a/only-security.py b/only-security.py\n"
        "--- a/only-security.py\n+++ b/only-security.py\n@@ -1 +1 @@\n-old\n+security_only\n"
    )
    author = {
        "comments": [
            _finding("code", line=11, quote="query = f'SELECT * FROM users WHERE id = {uid}'"),
            _finding("code", line=0),
            _finding("code", line=10, end_line=11),
            _finding("code", path="absent.py"),
            _finding("security", path="only-security.py", line=1),
        ]
    }
    diff = verifier_prompt.Diff.parse(patch)
    batches = dict(verifier_prompt.partition_batches(author))
    code = verifier_prompt.build_prompt("code", batches["code"], diff)
    security = verifier_prompt.build_prompt("security", batches["security"], diff)
    assert SAMPLE_DIFF in code and "6│-    query = bound_sql(uid)" in code
    assert "uncited" not in code and "security_only" not in code
    assert "No cited code or file metadata available for indices: 1, 2, 3" in code
    assert "security_only" in security and "bound_sql" not in security


def test_rename_and_removed_rows_use_the_old_path_and_line():
    diff = verifier_prompt.Diff.parse(
        "diff --git a/old.py b/new.py\nrename from old.py\nrename to new.py\n"
        "--- a/old.py\n+++ b/new.py\n@@ -8 +12 @@\n-guard()\n+return_ok()\n"
    )
    finding = _finding(path="new.py", line=12, index=0)
    excerpt = verifier_prompt.cited_snippets(diff, [finding])
    assert 'old: "old.py", new: "new.py"' in excerpt
    assert "rename from old.py\nrename to new.py" in excerpt
    assert "8│-guard()\n12│+return_ok()" in excerpt
    assert verifier_prompt.cited_changes(diff, finding) == {
        ("old.py", "old", 8),
        ("new.py", "new", 12),
        ("new.py", "file", None),
    }


def test_cross_hunk_citation_keeps_changed_evidence_from_both_hunks():
    diff = verifier_prompt.Diff.parse(
        SAMPLE_PATCH + "@@ -79 +83 @@\n-second_old\n+second_new\n"
        "@@ -109 +113 @@\n-unrelated_old\n+unrelated_new\n"
    )
    finding = _finding(line=10, end_line=83, index=0)
    excerpt = verifier_prompt.cited_snippets(diff, [finding])
    assert SAMPLE_DIFF in excerpt
    assert "79│-second_old\n83│+second_new" in excerpt
    assert "unrelated" not in excerpt
    assert verifier_prompt.cited_changes(diff, finding) == {
        ("src/db.py", "old", 6),
        ("src/db.py", "new", 10),
        ("src/db.py", "old", 79),
        ("src/db.py", "new", 83),
    }


def _head_source(tmp_path):
    source = tmp_path / "head.py"
    source.write_text("".join(f"committed_{line}\n" for line in (*range(1, 14), 7)))
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", "head.py"], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.com",
            "commit",
            "-qm",
            "Fixture",
        ],
        cwd=tmp_path,
        check=True,
    )
    source.write_text("uncommitted_content\n")
    return verifier_prompt.HeadSource(tmp_path)


def test_head_excerpt_for_intent_citations_outside_the_diff_uses_only_committed_source(tmp_path):
    head = _head_source(tmp_path)
    diff = verifier_prompt.Diff.parse(
        "--- a/head.py\n+++ b/head.py\n@@ -14 +14 @@\n-old\n+committed_7\n"
    )
    author = {
        "comments": [
            _finding("intent", path="head.py", line=7, quote="committed_7"),
            _finding("intent", path="head.py", line=8, quote="wrong_quote"),
            _finding("intent", path="head.py", line=15),
        ]
    }
    [(finder, batch)] = verifier_prompt.partition_batches(author)
    prompt = verifier_prompt.build_prompt(finder, batch, diff, head=head, intent_text=SAMPLE_INTENT)
    assert 'HEAD: "head.py"\n4│committed_4' in prompt
    assert "14│+committed_7" not in prompt
    assert "10│committed_10" in prompt
    assert not any(s in prompt for s in ("3│committed_3", "11│committed_11", "uncommitted_content"))
    assert "No cited code or file metadata available for indices: 1, 2" in prompt
    decisions = apply_edits.EditorPayload.model_validate(
        {
            "summary": "Bound parameters are missing.",
            "decisions": [
                {
                    "index": i,
                    "action": "keep",
                    "missing_requirement": "Switches all SQL to bound params.",
                }
                for i in range(3)
            ],
        }
    )
    finalized = apply_edits.apply_edits(
        author, decisions, diff=diff, intent_text=SAMPLE_INTENT, head=head
    )
    assert finalized["comments"] == author["comments"][:1]
    finding = author["comments"][0]
    assert not verifier_prompt.cited_changes(diff, finding, head)
    anchor = _load("anchor_findings")
    assert anchor.resolve_finding(finding, diff, head) == (anchor.FILE_LEVEL, finding)


def test_head_quote_preserves_diff_evidence_inside_original_span(tmp_path):
    head = _head_source(tmp_path)
    diff = verifier_prompt.Diff.parse(
        "--- a/head.py\n+++ b/head.py\n@@ -11 +11 @@\n-old_inside\n+committed_11\n"
        "@@ -14 +14 @@\n-old_outside\n+committed_7\n"
    )
    finding = _finding(path="head.py", line=7, end_line=12, quote="committed_7", index=0)

    snippet = verifier_prompt.cited_snippets(diff, [finding], head)
    assert 'HEAD: "head.py"\n4│committed_4' in snippet
    assert "7│committed_7" in snippet
    assert "11│-old_inside\n11│+committed_11" in snippet
    assert "14│+committed_7" not in snippet
    assert verifier_prompt.cited_changes(diff, finding, head) == {
        ("head.py", "new", 11),
        ("head.py", "old", 11),
    }


def test_file_type_change_does_not_count_old_and_new_line_as_two_lines(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    path = tmp_path / "entry.py"
    path.symlink_to("target.py")
    subprocess.run(["git", "add", "entry.py"], cwd=tmp_path, check=True)
    path.unlink()
    path.write_text("regular_file()\n")
    patch = subprocess.check_output(["git", "diff", "--no-ext-diff"], cwd=tmp_path, text=True)
    diff = verifier_prompt.Diff.parse(patch)
    finding = _finding(path="entry.py", line=1, end_line=2, index=0)

    assert verifier_prompt.cited_changes(diff, finding) == set()
    assert verifier_prompt.cited_changes(diff, _finding(path="entry.py", line=1)) == {
        ("entry.py", "new", 1),
        ("entry.py", "old", 1),
    }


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
    diff_file.write_text(SAMPLE_PATCH)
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
