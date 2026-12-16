import json
import subprocess
import sys
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parent.parent / "daemon"
sys.path.insert(0, str(DAEMON))
from review_plan import changed_line_count, select_plan  # noqa: E402


def _diff(path: str, lines: int = 2) -> str:
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -1 +1,{lines - 1} @@\n-old\n" + "+new\n" * (lines - 1)
    )


@pytest.mark.parametrize(
    ("diff", "classification", "depth"),
    [
        (_diff("docs/a.md"), "prose-only", "prose"),
        (_diff("AGENTS.md"), "behaviour", "standard"),
        (_diff("docs/a.md") + _diff("src/main.py"), "behaviour", "standard"),
        (_diff("src/main.py", 399), "behaviour", "standard"),
        (_diff("src/main.py", 400), "behaviour", "deep"),
        ("".join(_diff(f"{i}.md") for i in range(9)), "prose-only", "prose"),
        ("".join(_diff(f"{i}.md") for i in range(10)), "prose-only", "deep"),
        ("", "behaviour", "deep"),
        (
            _diff("a.md") + "diff --git a/x b/x\nBinary files a/x and b/x differ\n",
            "prose-only",
            "deep",
        ),
    ],
)
def test_depth_depends_on_diff_not_claims(diff, classification, depth):
    for claims in (False, True):
        plan = select_plan(diff, scope="full", has_claims=claims)
        assert plan["diff"]["classification"] == classification
        assert plan["review"]["depth"] == depth
        assert plan["review"]["roles"] == (["code", "intent"] if claims else ["code"])


def test_changed_line_count_counts_only_hunk_additions_and_deletions():
    diff = _diff("a.py").replace("-old\n+new\n", " context\n--- a/fake\n+++ b/fake\n")
    pure_rename = "diff --git a/old.md b/new.md\nrename from old.md\nrename to new.md\n"
    assert changed_line_count(diff + pure_rename) == 2


@pytest.mark.parametrize(
    ("scope", "prior", "dry_run", "mode"),
    [
        ("full", False, False, "none"),
        ("full", True, False, "all-open"),
        ("increment", True, False, "targeted"),
        ("increment", True, True, "none"),
    ],
)
def test_later_commit_policy(scope, prior, dry_run, mode):
    plan = select_plan(
        _diff("a.py"), scope=scope, has_claims=True, prior_review=prior, dry_run=dry_run
    )
    assert plan["later_commits"]["mode"] == mode
    assert plan["later_commits"]["reason"]


def test_cli_outputs_only_counts_scope_and_fixed_policy(tmp_path):
    diff = tmp_path / "diff"
    diff.write_text(_diff("private-path.md").replace("+new", "+private-source-text"))
    result = subprocess.run(
        [
            sys.executable,
            str(DAEMON / "review_plan.py"),
            str(diff),
            "--scope",
            "full",
            "--has-claims",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    plan = json.loads(result.stdout)
    assert "private-" not in result.stdout
    assert plan["diff"] == {"classification": "prose-only", "files": 1, "changed_lines": 2}
    assert plan["scope"] == "full"
    assert plan["review"]["pattern"] == "specialist-parallel-lanes"
    assert plan["filter_edit"]["pattern"] == "builder-verifier"
    assert plan["filter_edit"]["otherwise"] == "no-op"
    assert plan["replies"]["pattern"] == "batch-judge"
    assert plan["replies"]["otherwise"] == "no-op"
    assert plan["status"]["pattern"] == "deterministic"
    assert set(plan["not_selected"]) == {"best-of-n", "council"}
    assert all(plan["not_selected"].values())
