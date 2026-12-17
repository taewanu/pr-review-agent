"""Exercise the review stages and EXIT trap without a live PR or agent CLI."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parent.parent / "daemon"


def _fenced(payload: dict) -> str:
    return f"```json\n{json.dumps(payload)}\n```\n"


def _run_review(tmp_path: Path, scenario: str) -> subprocess.CompletedProcess:
    review = (DAEMON / "review-pr.sh").read_text()
    handlers = review[
        review.index("log_total_review_cost()") : review.index("# Parse the `file_level_failed")
    ]
    helpers = review[review.index("extract_truncated_count()") : review.index("# resolution:")]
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
    (tmp_path / "diff").write_text("")
    setup = r"""
set -euo pipefail
SCRIPT_DIR="$1" SCRATCH="$2" scenario="$3"
source "$SCRIPT_DIR/lib.sh"
BASE_OWNER=owner BASE_REPO=repo PR_NUMBER=1
PRA_APP_ID=1 PRA_INSTALLATION_ID=2 PRA_BOT_LOGIN_GQL=app
HEAD_OID=deadbeef HEAD_REPO_URL=https://github.com/owner/repo
PR_URL="$HEAD_REPO_URL/pull/1"
CHECK_RUN_ID=42 CHECK_RUN_CONCLUDED=0
STATUS_COMMENT_ID=21 STATUS_DONE=0 STATUS_TRAIL_PRIOR=""
STATUS_SCOPE=full STATUS_FILE_COUNT=1 STATUS_FILES=""
KEEP_SCRATCH=1 DRY_RUN=0 LAST_SHA=""
REVIEW_MODEL=test REVIEW_HARNESS=codex SKIP_EDITOR=0
if [[ "$scenario" == claude-* ]]; then REVIEW_HARNESS=claude; fi
LENS_LABELS=(code intent)
LENS_RAW_FILES=("$SCRATCH/code.raw" "$SCRATCH/intent.raw")
if [[ "$scenario" == code-only ]]; then
  LENS_LABELS=(code)
  LENS_RAW_FILES=("${LENS_RAW_FILES[0]}")
fi
NUMBERED_BASENAME=diff DIFF_FILE="$SCRATCH/diff"
INTENT_BASENAME=intent-input INTENT_FILE="$SCRATCH/$INTENT_BASENAME"
GUIDANCE_BASENAME=""
AUTHOR_FILE="$SCRATCH/author" EXTRACT_ERR="$SCRATCH/merge.err"
EDIT_RAW_FILE="$SCRATCH/edit.raw" EDIT_ERR="$SCRATCH/edit.err"
PAYLOAD_FILE="$SCRATCH/payload" ANCHOR_OUT="$SCRATCH/anchor.out"
ANCHORED_FILE="$SCRATCH/anchored" FILE_LEVEL_FILE="$SCRATCH/file_level"
UNANCHORED_FILE="$SCRATCH/unanchored" SUMMARY_FILE="$SCRATCH/summary"
POST_OUT="$SCRATCH/post.out" POST_ERR="$SCRATCH/post.err"
resolve_tunable() { [[ "$1" != CONFIDENCE_THRESHOLD ]] || printf 0; }
resolve_review_effort() { printf low; }
acquire_claude_slot() { printf slot; }
release_claude_slot() { :; }
acquire_claude_slots() { printf slots; }
release_claude_slots() { :; }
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
    review:claude-*)
      cp code "${LENS_RAW_FILES[0]}"
      cp intent "${LENS_RAW_FILES[1]}"
      case "$scenario" in
        claude-finder-failed) printf 'code: ok\nintent: failed\n' >"$4" ;;
        claude-dash-bullet) printf '%s\n' '- code: ok' '- intent: failed' >"$4" ;;
        claude-star-bullet) printf '  * code: ok\n  * intent: failed (agent error)\n' >"$4" ;;
        claude-healthy) printf '  * code: ok\n  * intent: ok (no failed checks)\n' >"$4" ;;
      esac
      ;;
    intent:finder-exits) return 1 ;;
    intent:finder-partial-output) cp intent "$4"; return 1 ;;
    intent:finder-empty) return 0 ;;
    intent:finder-invalid|editor:editor-invalid) printf 'no JSON here\n' >"$4" ;;
    editor:editor-timeout) return "$TIMEOUT_EXIT" ;;
    editor:editor-partial-output) cp editor "$4"; return 1 ;;
    code:code-only) cp intent "$4" ;;
    *) cp "$5" "$4" ;;
  esac
}
"""
    return subprocess.run(
        [
            "bash",
            "-c",
            "\n".join((setup, handlers, helpers, trap, stages)),
            "_",
            DAEMON,
            tmp_path,
            scenario,
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )


@pytest.mark.parametrize(
    ("scenario", "category", "calls"),
    [
        ("finder-exits", "partial-lenses-failed", {"code", "intent"}),
        ("finder-partial-output", "review-agent-failed", {"code", "intent"}),
        ("finder-empty", "partial-lenses-failed", {"code", "intent"}),
        ("finder-invalid", "partial-lenses-failed", {"code", "intent"}),
        ("claude-finder-failed", "review-agent-failed", {"review"}),
        ("claude-dash-bullet", "review-agent-failed", {"review"}),
        ("claude-star-bullet", "review-agent-failed", {"review"}),
        ("claude-healthy", None, {"review", "editor"}),
        ("editor-invalid", "edit-no-fence", {"code", "intent", "editor"}),
        ("editor-timeout", "edit-timeout", {"code", "intent", "editor"}),
        ("editor-partial-output", "edit-agent-failed", {"code", "intent", "editor"}),
        ("healthy", None, {"code", "intent", "editor"}),
        ("code-only", None, {"code"}),
    ],
)
def test_check_conclusion_after_finders_and_editor(tmp_path, scenario, category, calls):
    result = _run_review(tmp_path, scenario)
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
