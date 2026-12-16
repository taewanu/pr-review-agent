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
        (_diff("docs/a.md") + _diff("docs/main.py"), "behaviour", "standard"),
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
    assert set(plan["not_selected"]) == {"parallel-lanes", "best-of-n", "council"}
    assert all(plan["not_selected"].values())


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("src/oauth.py", "value"),
        (".github/workflows/ci.yml", "jobs:"),
        ("daemon/lib.sh", "<!-- pr-review-agent:sha:example -->"),
        ("daemon/create-review.sh", "value"),
        ("state/cache.py", "value"),
        ("docs/github-app.md", "value"),
        ("src/settings.py", "GITHUB_APP_ID = config.id"),
        (".claude/agents/reviewer.md", "instructions"),
    ],
)
def test_risk_selects_contract_and_repeated_code(path, text):
    plan = select_plan(_diff(path).replace("+new", "+" + text), scope="full", has_claims=True)
    assert {"specialist-review", "best-of-n"} <= plan["patterns"].keys()
    assert {job["id"] for job in plan["review"]["jobs"]} == {
        "code",
        "intent",
        "contract",
        "code-repeat-2",
    }


def test_broad_components_shard_unless_references_or_root_files_couple_them():
    one, two = _diff("alpha/model.py", 400), _diff("beta/worker.py")
    plan = select_plan(one + two, scope="increment", has_claims=True, dry_run=True)
    assert {"parallel-lanes", "council"} <= plan["patterns"].keys()
    assert plan["parameters"]["code_lanes"] == 2
    assert [job["paths"] for job in plan["review"]["jobs"] if "paths" in job] == [
        ["alpha/model.py"],
        ["beta/worker.py"],
    ]
    assert plan["later_commits"]["mode"] == "none"
    for coupled in (
        one + two.replace("+new", "+from alpha.model import Value"),
        one + two + _diff("pyproject.toml"),
    ):
        plan = select_plan(coupled, scope="increment", has_claims=True)
        assert "parallel-lanes" not in plan["patterns"]
        assert plan["review"]["jobs"][0]["id"] == "code"


def test_adr_selects_blind_council_even_without_claims():
    plan = select_plan(_diff("docs/adr/0042-test.md"), scope="full", has_claims=False)
    assert "council" in plan["patterns"]
    assert "best-of-n" not in plan["patterns"]
    assert any(job["id"] == "code-repeat-2" for job in plan["review"]["jobs"])


@pytest.mark.parametrize("settings", [{"baseline": True}, {"generator_cap": 5}, {"slot_cap": 3}])
def test_cap_and_kill_switch_use_baseline(settings):
    plan = select_plan(_diff("src/auth.py"), scope="full", has_claims=True, **settings)
    assert not plan["review"]["advanced"]
    assert plan["review"]["fallback_reason"]
    assert [job["id"] for job in plan["review"]["jobs"]] == ["code", "intent"]


def test_configured_attempt_count_and_baseline_reserve():
    plan = select_plan(
        _diff("src/auth.py"), scope="full", has_claims=True, best_of_n=3, generator_cap=7
    )
    assert plan["parameters"]["best_of_n"] == 3
    assert plan["parameters"]["generator_runs"] == 5
    assert plan["parameters"]["fallback_reserve"] == 2


@pytest.mark.parametrize("failure", ["contract", "editor", None, "baseline"])
def test_dry_run_generation_uses_plan_and_falls_back_once(tmp_path, failure, monkeypatch):
    monkeypatch.setenv("REVIEW_BASELINE", "1" if failure == "baseline" else "0")
    scratch = tmp_path / "clone"
    scratch.mkdir()
    diff = tmp_path / "diff"
    diff.write_text(_diff(".claude/agents/example.md"))
    body = (DAEMON / "review-pr.sh").read_text()
    selection = body[body.index('intent_body_len="') : body.index("# Line-numbered diff")]
    truncation_helper = body.split("extract_truncated_count() {", 1)[1].split("\n}", 1)[0]
    generation = body[
        body.index("activate_baseline()") : body.index('log_step "anchoring findings"')
    ]
    draft = json.dumps(
        {
            "summary": "proposal",
            "comments": [
                {
                    "path": ".claude/agents/example.md",
                    "line": 1,
                    "severity": "important",
                    "type": "bug",
                    "body": "**Bad instructions.** They select the wrong file.",
                    "confidence": 90,
                }
            ],
        }
    )
    edits = json.dumps({"summary": "edited", "decisions": [{"index": 0, "action": "drop"}]})
    script = rf"""
    set -euo pipefail
    SCRIPT_DIR="$1" DIFF_FILE="$2" SCRATCH="$3" FAILURE="$4"
    source "$SCRIPT_DIR/lib.sh"
    REVIEW_HARNESS=codex REVIEW_AGENT_TIMEOUT=1
    LAST_SHA="" DRY_RUN=1 diff_scoped=0 META=""
    RAW_FILE="$SCRATCH/.pr-review-raw.txt"
    AUTHOR_FILE="$SCRATCH/author.json" EXTRACT_ERR="$SCRATCH/extract.err"
    AUTHOR_INDEXED_BASENAME=.pr-review-author-indexed.json
    PAYLOAD_FILE="$SCRATCH/final.json" EDIT_ERR="$SCRATCH/edit.err"
    EDIT_RAW_FILE="$SCRATCH/editor.txt" INTENT_FILE="$SCRATCH/intent.md"
    NUMBERED_BASENAME=diff.txt INTENT_BASENAME=intent.md
    cp "$DIFF_FILE" "$SCRATCH/$NUMBERED_BASENAME"
    meta='{{"body":"","closingIssuesReferences":[]}}'
    log_step() {{ :; }}
    extract_truncated_count() {{{truncation_helper}
    }}
    acquire_claude_slot() {{ :; }}
    release_claude_slot() {{ :; }}
    run_role_agents() {{
      shift
      while [[ "$#" -gt 0 ]]; do
        printf '%s\n' "$1"
        if [[ "$1" != "$FAILURE" ]]; then
          printf '```json\n%s\n```\n' '{draft}' >"$3"
        fi
        shift 4
      done
    }}
    run_agent() {{
      if [[ "$FAILURE" == editor ]] && grep -q 'Reviewed the selected changes' "$3"; then
        return 1
      fi
      printf '```json\n%s\n```\n' '{edits}' >"$4"
    }}
    {selection}
    {generation}
    jq -r .summary "$PAYLOAD_FILE"
    """
    result = subprocess.run(
        ["bash", "-c", script, "_", str(DAEMON), str(diff), str(scratch), failure or ""],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    expected = [
        "code",
        "contract",
        "code-repeat-2",
        *(["code"] if failure else []),
        "edited",
    ]
    assert result.stdout.splitlines() == (["code", "edited"] if failure == "baseline" else expected)
    assert ("orchestration fallback" in result.stderr) is (failure in {"contract", "editor"})
