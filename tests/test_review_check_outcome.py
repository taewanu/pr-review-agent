"""Exercise the review stages and EXIT trap without a live PR or agent CLI."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parent.parent / "daemon"


def _fenced(payload: dict) -> str:
    return f"```json\n{json.dumps(payload)}\n```\n"


def _run_review(tmp_path: Path, harness: str, scenario: str) -> subprocess.CompletedProcess:
    review = (DAEMON / "review-pr.sh").read_text()
    handlers = review[
        review.index("log_total_review_cost()") : review.index("# Parse the `file_level_failed")
    ]
    helpers = review[review.index("extract_truncated_count()") : review.index("# resolution:")]
    routing = review[
        review.index("# Line-numbered diff for the agents") : review.index("GUIDANCE_BASENAME=")
    ]
    stages = review[review.index("# Wall-clock backstop (#76)") :].replace(
        'bash "$SCRIPT_DIR/create-review.sh"', "submit_review"
    )
    trap = next(line for line in review.splitlines() if line.startswith("trap 'on_exit "))
    good = {
        "summary": "One finding.",
        "comments": [
            {
                "path": "src/main.py",
                "line": 42,
                "severity": "important",
                "type": "bug",
                "confidence": 100,
                "body": "**Diverging state.** The row and rank disagree while browsing.",
            }
        ],
    }
    (tmp_path / "code").write_text(_fenced(good))
    (tmp_path / "intent").write_text(_fenced({"summary": "No intent findings.", "comments": []}))
    (tmp_path / "editor").write_text(
        _fenced({"summary": "No findings.", "decisions": [{"index": 0, "action": "drop"}]})
    )
    diff = ""
    if scenario == "security-healthy":
        path = "src/auth.py"
        diff = (
            f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"
        )
        security_finding = good["comments"][0] | {
            "path": path,
            "body": "**Missing permission check.**",
        }
        (tmp_path / "security").write_text(_fenced({"summary": "", "comments": [security_finding]}))
        (tmp_path / "security-editor").write_text(
            _fenced({"summary": "No findings.", "decisions": [{"index": 1, "action": "drop"}]})
        )
    (tmp_path / "diff").write_text(diff)
    setup = r"""
set -euo pipefail
SCRIPT_DIR="$1" SCRATCH="$2" REVIEW_HARNESS="$3" scenario="$4"
source "$SCRIPT_DIR/lib.sh"
BASE_OWNER=owner BASE_REPO=repo PR_NUMBER=1
PRA_APP_ID=1 PRA_INSTALLATION_ID=2 PRA_BOT_LOGIN_GQL=app
HEAD_OID=deadbeef HEAD_REPO_URL=https://github.com/owner/repo
PR_URL="$HEAD_REPO_URL/pull/1"
CHECK_RUN_ID=42 CHECK_RUN_CONCLUDED=0
STATUS_COMMENT_ID=21 STATUS_DONE=0 STATUS_TRAIL_PRIOR=""
STATUS_SCOPE=full STATUS_FILE_COUNT=1 STATUS_FILES=""
KEEP_SCRATCH=1 DRY_RUN=0 LAST_SHA=""
REVIEW_MODEL=test SKIP_EDITOR=0
GUIDANCE_BASENAME=""
INTENT_DIR="" INTENT_FILE=""
meta='{"body":"PR claims"}'
[[ "$scenario" != code-only ]] || meta='{}'
build_intent_file() { printf 'PR claims\n' >"$INTENT_FILE"; }
NUMBERED_BASENAME=numbered DIFF_FILE="$SCRATCH/diff"
NUMBERED_FILE="$SCRATCH/$NUMBERED_BASENAME"
RAW_FILE="$SCRATCH/.pr-review-raw.txt" EXTRACT_ERR="$SCRATCH/merge.err"
EDIT_RAW_FILE="$SCRATCH/edit.raw" EDIT_ERR="$SCRATCH/edit.err"
PAYLOAD_FILE="$SCRATCH/payload" ANCHOR_OUT="$SCRATCH/anchor.out"
ANCHORED_FILE="$SCRATCH/anchored" FILE_LEVEL_FILE="$SCRATCH/file_level"
UNANCHORED_FILE="$SCRATCH/unanchored" SUMMARY_FILE="$SCRATCH/summary"
POST_OUT="$SCRATCH/post.out" POST_ERR="$SCRATCH/post.err"
resolve_tunable() { [[ "$1" != CONFIDENCE_THRESHOLD ]] || printf 0; }
resolve_review_effort() { printf low; }
acquire_claude_slot() { printf slot; }
release_claude_slot() { :; }
edit_status_comment() { :; }
fetch_open_review_threads() { printf '[]'; }
submit_review() { printf '{}'; }
run_with_app_token() {
  [[ "$*" == *"gh api -X PATCH repos/owner/repo/check-runs/42 --input -" ]] || return 1
  cat >>"$SCRATCH/check.json"
}
run_agent() {
  printf '%s\n' "$5" >>"$SCRATCH/calls"
  case "$5:$scenario" in
    code:code-exits) return 1 ;;
    code:code-output-then-exit) cp code "$4"; return 1 ;;
    intent:finder-timeout) return "$TIMEOUT_EXIT" ;;
    intent:finder-exits) return 1 ;;
    intent:finder-partial-output) cp intent "$4"; return 1 ;;
    intent:finder-empty) return 0 ;;
    intent:finder-invalid|editor:editor-invalid) printf 'no JSON here\n' >"$4" ;;
    editor:editor-timeout) return "$TIMEOUT_EXIT" ;;
    editor:editor-partial-output) cp editor "$4"; return 1 ;;
    editor:security-healthy)
      case "$3" in
        *-security.txt)
          grep -qF '"finder": "security"' "$3" || return 1
          if grep -qE 'PR claims|Diverging state' "$3"; then return 1; fi
          cp security-editor "$4"
          ;;
        *-code.txt)
          grep -qF '"finder": "code"' "$3" || return 1
          if grep -qF 'Missing permission check' "$3"; then return 1; fi
          cp editor "$4"
          ;;
        *) return 1 ;;
      esac
      ;;
    code:code-only) cp intent "$4" ;;
    *) cp "$5" "$4" ;;
  esac
}
"""
    return subprocess.run(
        [
            "bash",
            "-c",
            "\n".join((setup, handlers, helpers, trap, routing, stages)),
            "_",
            DAEMON,
            tmp_path,
            harness,
            scenario,
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )


@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize(
    ("scenario", "category", "calls"),
    [
        ("finder-exits", "partial-lenses-failed", {"code", "intent"}),
        ("finder-partial-output", "review-agent-failed", {"code", "intent"}),
        ("finder-empty", "partial-lenses-failed", {"code", "intent"}),
        ("finder-invalid", "partial-lenses-failed", {"code", "intent"}),
        ("code-exits", "partial-lenses-failed", {"code", "intent"}),
        ("code-output-then-exit", "review-agent-failed", {"code", "intent"}),
        ("finder-timeout", "review-timeout", {"code", "intent"}),
        ("editor-invalid", "edit-no-fence", {"code", "intent", "editor"}),
        ("editor-timeout", "edit-timeout", {"code", "intent", "editor"}),
        ("editor-partial-output", "edit-agent-failed", {"code", "intent", "editor"}),
        ("healthy", None, {"code", "intent", "editor"}),
        ("security-healthy", None, {"code", "intent", "security", "editor"}),
        ("code-only", None, {"code"}),
    ],
)
def test_check_conclusion_after_finders_and_editor(tmp_path, harness, scenario, category, calls):
    result = _run_review(tmp_path, harness, scenario)
    assert (tmp_path / "calls").is_file(), result.stderr
    assert set((tmp_path / "calls").read_text().splitlines()) == calls, result.stderr
    check = json.loads((tmp_path / "check.json").read_text())
    assert check["status"] == "completed"
    if category is not None:
        assert result.returncode != 0
        assert f"failure: {category} " in result.stderr
        assert check["conclusion"] == "neutral"
        assert check["output"]["title"] == "Review did not complete"
    else:
        assert result.returncode == 0, result.stderr
        assert check["conclusion"] == "success"
        assert check["output"]["title"] == "No findings open on this commit"
        if scenario == "security-healthy":
            assert (tmp_path / "calls").read_text().splitlines().count("editor") == 2
