import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "daemon"))
import apply_edits  # noqa: E402
import review_reflection  # noqa: E402

SCRIPT = Path(review_reflection.__file__)


def candidate(**overrides):
    value = {
        "path": "src/settings.ts",
        "line": 4,
        "severity": "nit",
        "type": "bug",
        "body": "**`feature_enabled` is set to `true`.**",
        "quote": "const feature_enabled = false;",
        "finder": "code",
        "verification_gap": review_reflection.VERIFIED_GAP,
    }
    value.update(overrides)
    return value


def changed_diff(line="const feature_enabled = false;"):
    return f"""diff --git a/src/settings.ts b/src/settings.ts
--- a/src/settings.ts
+++ b/src/settings.ts
@@ -4 +4 @@
-const feature_enabled = true;
+{line}
"""


def edits(*decisions):
    raw = "```json\n" + json.dumps({"summary": "checked", "decisions": decisions}) + "\n```"
    return apply_edits._parse_edits(raw)


def test_exact_added_quote_directly_contradicts_precise_claim():
    report = review_reflection.reflect({"comments": [candidate()]}, changed_diff())
    assert report["verify_indices"] == []
    assert report["contradicted_indices"] == [0]


def test_every_failed_safeguard_still_verifies():
    comments = [
        candidate(line=5),
        candidate(path="src/settings.py"),
        candidate(end_line=4),
        candidate(verification_gap="The runtime state was not verified."),
        candidate(quote="const feature_enabled = false;\nother = true"),
        candidate(quote="const feature_enabled = true;"),
        candidate(finder="security"),
        candidate(finder="intent", type="intent"),
        candidate(severity="important"),
        candidate(type="unknown"),
        candidate(body="`feature_enabled` is set to `true`", verification_gap=None),
        candidate(body="**`feature_enabled` is set to `true`.** Additional context."),
        candidate(body="**The feature may be enabled.**"),
        {"body": "malformed"},
    ]
    report = review_reflection.reflect({"comments": comments}, changed_diff())
    assert report["verify_indices"] == list(range(len(comments)))
    assert report["contradicted_indices"] == []


def test_context_or_duplicate_quote_does_not_prove_contradiction():
    context = changed_diff("other = false") + " const feature_enabled = false;\n"
    duplicate = changed_diff() + " const feature_enabled = false;\n"
    assert review_reflection.reflect({"comments": [candidate()]}, context)["verify_indices"] == [0]
    duplicate_report = review_reflection.reflect({"comments": [candidate()]}, duplicate)
    assert duplicate_report["verify_indices"] == [0]


def test_risky_forces_verification():
    report = review_reflection.reflect({"comments": [candidate()]}, changed_diff(), risky=True)
    assert report["verify_indices"] == [0]
    assert report["contradicted_indices"] == []


def test_real_edit_contract_reports_kept_and_merged_original_indices():
    payload = edits(
        {"index": 0, "action": "keep", "merge_indices": [1]},
        {"index": 1, "action": "drop"},
    )
    report = review_reflection.reflect(
        {"comments": [candidate(), candidate()]}, changed_diff(), edits=[payload]
    )
    assert report["contradicted_indices"] == [0, 1]
    assert report["kept_by_verifier"] == [0, 1]


def test_cli_accepts_repeated_edits(tmp_path):
    author_path = tmp_path / "author.json"
    diff_path = tmp_path / "review.diff"
    edits_path = tmp_path / "edits.txt"
    author_path.write_text(json.dumps({"comments": [candidate()]}))
    diff_path.write_text(changed_diff())
    edits_path.write_text(
        "```json\n"
        + json.dumps({"summary": "checked", "decisions": [{"index": 0, "action": "keep"}]})
        + "\n```"
    )
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--author",
            str(author_path),
            "--diff",
            str(diff_path),
            "--edits",
            str(edits_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(completed.stdout)["kept_by_verifier"] == [0]
