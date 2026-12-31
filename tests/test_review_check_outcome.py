"""Exercise the review stages and EXIT trap without a live PR or agent CLI."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from review_script_fixture import review_script_text

DAEMON = Path(__file__).resolve().parent.parent / "daemon"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--dry-run"], "missing PR URL"),
        (
            ["https://github.com/owner/repo/pull/1", "extra", "two words"],
            r"2 extra argument(s) after the PR URL: extra two\ words",
        ),
    ],
)
def test_review_usage_explains_pr_url_argument_errors(args, message):
    result = subprocess.run(
        ["bash", str(DAEMON / "review-pr.sh"), *args],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 1
    assert message in result.stderr
    assert "usage: review-pr.sh" in result.stderr
    assert "Example: bash daemon/review-pr.sh https://github.com/" in result.stderr
    assert "harness:" not in result.stderr


@pytest.mark.parametrize(("stop", "status"), [("INT", 130), ("TERM", 143)])
def test_interrupted_review_releases_pr_and_neutralizes_check_before_rerun(tmp_path, stop, status):
    checkout = (DAEMON / "review-stage-checkout.sh").read_text()
    handlers = "\n".join(line for line in checkout.splitlines() if line.startswith("trap "))
    result = subprocess.run(
        [
            "bash",
            "-c",
            r"""
set -euo pipefail
SCRIPT_DIR="$1" PR_REVIEW_STATE_DIR="$2/state" STOP="$3"
source "$SCRIPT_DIR/lib.sh"
require_commands() { :; }
require_review_harness() { :; }
require_app_key() { :; }
set -- https://github.com/owner/repo/pull/1
REVIEW_HARNESS=claude
source "$SCRIPT_DIR/review-stage-init.sh"
LOCK_FILE="$(acquire_pr_lock owner repo 1)"
acquire_claude_slot >/dev/null
SCRATCH="${PR_REVIEW_STATE_DIR%/*}/work/clone"
CODE_DIR="${PR_REVIEW_STATE_DIR%/*}/code"
INTENT_DIR="${PR_REVIEW_STATE_DIR%/*}/intent"
mkdir -p "$SCRATCH" "$CODE_DIR" "$INTENT_DIR"
CHECK_RUN_ID=42 STATUS_COMMENT_ID=17 STATUS_SCOPE=full STATUS_FILE_COUNT=1 STATUS_FILES=""
HEAD_OID=deadbeef HEAD_REPO_URL=https://github.com/owner/repo
complete_check_run() { printf 'check %s %s\n' "$3" "$4"; }
edit_status_comment() { printf '%s\n' "$4"; }
"""
            + handlers
            + '\nkill -s "$STOP" "$$"',
            "bash",
            str(DAEMON),
            str(tmp_path),
            stop,
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == status, result.stderr
    assert "check 42 neutral" in result.stdout
    assert "Review failed" in result.stdout
    assert "pr-review-agent:sha:" not in result.stdout
    for path in ("state/owner-repo-1.lock", "state/daemon.pid", "work", "code", "intent"):
        assert not (tmp_path / path).exists()

    rerun = subprocess.run(
        [
            "bash",
            "-c",
            'set -euo pipefail; source "$1/lib.sh"; PR_REVIEW_STATE_DIR="$2/state"; '
            "CLAUDE_SLOT_POOL_SIZE=1; acquire_pr_lock owner repo 1; acquire_claude_slot",
            "bash",
            str(DAEMON),
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert rerun.returncode == 0, rerun.stderr
    assert [Path(line).name for line in rerun.stdout.splitlines()] == [
        "owner-repo-1.lock",
        "claude-slot-1.lock",
    ]


def _fenced(payload: dict) -> str:
    return f"```json\n{json.dumps(payload)}\n```\n"


def _run_review(
    tmp_path: Path,
    harness: str,
    scenario: str,
    *,
    threads: tuple[dict, ...] = (),
    thread_read_fails: bool = False,
    results_state: Path | None = None,
    dry_run: bool = False,
    live_head: str = "",
) -> subprocess.CompletedProcess:
    review = review_script_text(DAEMON / "review-pr.sh")
    handlers = review[
        review.index("log_total_review_cost()") : review.index("# Parse the `file_level_failed")
    ]
    helpers = review[review.index("extract_file_level_failed()") : review.index("# resolution:")]
    routing = review[review.index("# Post (or reuse)") : review.index("GUIDANCE_BASENAME=")]
    stages = review[review.index("# Wall-clock backstop (#76)") :]
    if not scenario.startswith("description-note"):
        stages = stages.replace('bash "$SCRIPT_DIR/create-review.sh"', "submit_review")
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
        (tmp_path / "code-2").write_text(_fenced(good))
        (tmp_path / "editor").write_text(
            _fenced(
                {
                    "summary": "No findings.",
                    "decisions": [{"index": i, "action": "drop"} for i in (0, 2)],
                }
            )
        )
    if scenario == "council":
        original = good["comments"][0]
        diff = (
            "diff --git a/src/main.py b/src/main.py\n"
            "--- a/src/main.py\n+++ b/src/main.py\n@@ -42 +42 @@\n-sync(row)\n+show(row)\n"
        )
        changed_path = {
            "path": "src/main.py",
            "side": "new",
            "line": 42,
            "reason": "Showing the row without syncing leaves the rank stale.",
        }
        (tmp_path / "code-2").write_text(
            _fenced(
                {
                    "summary": "Second model's summary.",
                    "comments": [
                        {**original, "finder": "model-two", "confidence": 85},
                        {**original, "confidence": 40},
                        {**original, "line": 43, "confidence": 75, "body": "Another bug."},
                    ],
                }
            )
        )
        (tmp_path / "editor").write_text(
            _fenced(
                {
                    "summary": "Verified findings.",
                    "decisions": [
                        {"index": index, "action": "drop"}
                        if index == 1
                        else {"index": index, "action": "keep", "changed_path": changed_path}
                        for index in range(3)
                    ],
                }
            )
        )
    if scenario.startswith("description-note"):
        path = "src/main.py"
        diff = (
            f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            "@@ -42,3 +42,3 @@\n-old_hold()\n-old_owner()\n-old_pick()\n"
            "+landing_hold()\n+pen_owner()\n+pick_last()\n"
        )
        (tmp_path / "code").write_text(_fenced({"summary": "", "comments": []}))
        (tmp_path / "intent").write_text(
            _fenced(
                {
                    "summary": "Landing and pointer behavior differ from the PR claims.",
                    "comments": [
                        {
                            "path": path,
                            "line": line,
                            "quote": quote,
                            "type": "intent",
                            "severity": "nit",
                            "confidence": 95,
                            "verification_gap": "Checked the supplied claims against HEAD.",
                            "body": body,
                            **classification,
                        }
                        for line, quote, body, classification in [
                            (
                                42,
                                "landing_hold()",
                                "**Hold only arms on landing.** Correct the PR description.",
                                {"description_only": True},
                            ),
                            (
                                43,
                                "pen_owner()",
                                "**Pen ownership is already isolated.** Update the PR description.",
                                {},
                            ),
                            (
                                44,
                                "pick_last()",
                                "**Picking reuses a stale target.** Pick the current target.",
                                {"description_only": False},
                            ),
                        ]
                    ],
                }
            )
        )
        (tmp_path / "editor").write_text(
            _fenced(
                {
                    "summary": "Picking can reuse a stale target.",
                    "decisions": [
                        {
                            "index": index,
                            "action": "keep",
                            "changed_path": {
                                "path": path,
                                "side": "new",
                                "line": 42 + index,
                                "reason": "HEAD behavior contradicts the cited PR claim here.",
                            },
                            **({"description_only": True} if index == 1 else {}),
                        }
                        for index in range(3)
                    ],
                }
            )
        )
    if scenario == "bounded-risky":
        (tmp_path / "editor").write_text(
            _fenced(
                {
                    "summary": "The flag defaults to false.",
                    "decisions": [{"index": 0, "action": "drop"}],
                }
            )
        )
    if scenario.startswith("bounded"):
        diff = (
            "diff --git a/src/main.ts b/src/main.ts\n--- a/src/main.ts\n+++ b/src/main.ts\n"
            "@@ -1 +1 @@\n-const enabled = true;\n+const enabled = false;\n"
        )
        finding = good["comments"][0] | {
            "path": "src/main.ts",
            "line": 1,
            "severity": "nit",
            "quote": "const enabled = false;",
            "body": "**`enabled` is set to `true`.**",
            "verification_gap": "The changed line was verified in the reviewed diff.",
        }
        (tmp_path / "code").write_text(_fenced({"summary": "Stale.", "comments": [finding]}))
    (tmp_path / "diff").write_text(diff)
    (tmp_path / "threads.json").write_text(
        json.dumps(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": threads,
                            }
                        }
                    }
                }
            }
        )
    )
    if thread_read_fails:
        (tmp_path / "threads.FAIL").touch()
    setup = r"""
set -euo pipefail
SCRIPT_DIR="$1" SCRATCH="$2" REVIEW_HARNESS="$3" scenario="$4"
default_harness="$REVIEW_HARNESS"
source "$SCRIPT_DIR/lib.sh"
BASE_OWNER=owner BASE_REPO=repo PR_NUMBER=1
APP_ID=1 PRA_APP_ID=1 PRA_INSTALLATION_ID=2 PRA_BOT_LOGIN_GQL=app
HEAD_OID=deadbeef HEAD_REPO_URL=https://github.com/owner/repo
PR_URL="$HEAD_REPO_URL/pull/1"
CHECK_RUN_ID=42 CHECK_RUN_CONCLUDED=0
STATUS_COMMENT_ID=21 STATUS_DONE=0 STATUS_TRAIL_PRIOR=""
STATUS_SCOPE=full STATUS_FILE_COUNT=1 STATUS_FILES=""
KEEP_SCRATCH=1 DRY_RUN=0 LAST_SHA=""
if [[ -n "$7" ]]; then
  LAST_SHA=old-head
  LIVE_HEAD="$7"
fi
if [[ "$6" == dry ]]; then
  DRY_RUN=1 CHECK_RUN_ID="" STATUS_COMMENT_ID=""
fi
REVIEW_MODEL=test REVIEW_EFFORT=low SKIP_EDITOR=0
CODE_FINDER_MODELS=1
CODE_FINDER_COUNCIL_MODELS=
GUIDANCE_BASENAME=""
INTENT_DIR="" INTENT_FILE=""
LENS_LABELS=(code)
LENS_RAW_FILES=("$SCRATCH/code.raw")
if [[ "$scenario" == bounded* ]]; then
  CODE_DIR="$(mktemp -d /tmp/pr-review-test-code.XXXXXX)"
  LENS_RAW_FILES=("$CODE_DIR/.pr-review-raw.txt")
  NUMBERED_FILE="$SCRATCH/diff" PR_RISKY=false RUN_SECURITY_FINDER=false
  BOUNDED_STATE="$CODE_DIR/budget.sqlite"
  PRA_BOUNDED_REVIEW=selective
  [[ "$scenario" != bounded-shadow ]] || PRA_BOUNDED_REVIEW=shadow
  [[ "$scenario" != bounded-risky ]] || PR_RISKY=true
  if [[ "$scenario" == bounded-council ]]; then
    CODE_FINDER_MODELS=2 CODE_FINDER_COUNCIL_MODELS=model-one,model-two
  fi
  PYTHONPATH="$SCRIPT_DIR" python3 -c 'import review_budget,sys
from pathlib import Path
limits = (8, 16384) if sys.argv[2] == "bounded-unread" else (0, 128)
review_budget.create(Path(sys.argv[1]), *limits)' "$BOUNDED_STATE" "$scenario"
elif [[ "$scenario" == unset-council ]]; then
  CODE_FINDER_MODELS=2
elif [[ "$scenario" == council* ]]; then
  CODE_FINDER_MODELS=2 CODE_FINDER_COUNCIL_MODELS=model-one,codex:model-two
  if [[ "$REVIEW_HARNESS" == agy ]]; then
    CODE_FINDER_COUNCIL_MODELS=claude:model-one,agy:model-two
  fi
  if [[ "$scenario" == council-agy-quota ]]; then
    CODE_FINDER_COUNCIL_MODELS=agy:model-one,agy:model-two
  fi
  CODE_DIR="$(mktemp -d /tmp/pr-review-test-code.XXXXXX)"
  LENS_RAW_FILES=("$CODE_DIR/.pr-review-raw.txt")
elif [[ "$scenario" == security-healthy || "$scenario" == blocked-finder ]]; then
  CHECK_RUN_ID="" BASE_REF=main diff_scoped=0 PRA_BOT_LOGIN_REST=app
  find_status_comment() { printf 21; }
  status_comment_body() { :; }
  start_check_run() { printf 42; }
  CODE_FINDER_COUNCIL_MODELS=model-one,model-two,model-three
  if [[ "$scenario" == blocked-finder ]]; then
    CODE_FINDER_COUNCIL_MODELS=claude:unavailable
  fi
  CODE_DIR="$(mktemp -d /tmp/pr-review-test-code.XXXXXX)"
  review_meta='{"body":"PR claims"}'
  build_intent_file() { printf 'PR claims\n' >"$INTENT_FILE"; }
  NUMBERED_BASENAME=numbered DIFF_FILE="$SCRATCH/diff"
  NUMBERED_FILE="$SCRATCH/$NUMBERED_BASENAME"
  RAW_FILE="$CODE_DIR/.pr-review-raw.txt"
elif [[ "$scenario" == description-note* ]]; then
  if [[ "$scenario" != description-note-post ]]; then
    DRY_RUN=1 CHECK_RUN_ID="" STATUS_COMMENT_ID=""
  fi
  INTENT_DIR="$(mktemp -d /tmp/pr-review-test-intent.XXXXXX)"
  INTENT_FILE="$INTENT_DIR/intent-input"
  printf '%s\n' '## PR description' 'Hold arms on all releases.' 'Pen isolation is unfixed.' \
    'Always pick the current target.' >"$INTENT_FILE"
  LENS_LABELS+=(intent)
  LENS_RAW_FILES=("$SCRATCH/.pr-review-raw.txt" "$INTENT_DIR/.pr-review-raw-intent.txt")
elif [[ "$scenario" != code-only ]]; then
  INTENT_DIR="$(mktemp -d /tmp/pr-review-test-intent.XXXXXX)"
  INTENT_FILE="$INTENT_DIR/intent-input"
  printf 'PR claims\n' >"$INTENT_FILE"
  LENS_LABELS+=(intent)
  LENS_RAW_FILES+=("$INTENT_DIR/intent.raw")
fi
if [[ -n "$5" ]]; then
  DRY_RUN=1 CHECK_RUN_ID="" STATUS_COMMENT_ID=""
  KEEP_SCRATCH=0 PR_REVIEW_STATE_DIR="$5"
  HEAD_OID=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
fi
NUMBERED_BASENAME="${NUMBERED_BASENAME:-diff}" DIFF_FILE="$SCRATCH/diff"
AUTHOR_FILE="$SCRATCH/author" EXTRACT_ERR="$SCRATCH/merge.err"
EDIT_RAW_FILE="$SCRATCH/edit.raw" EDIT_ERR="$SCRATCH/edit.err"
PAYLOAD_FILE="$SCRATCH/.pr-review-payload.json" FINDINGS_FILE="$SCRATCH/.pr-review-findings.json"
ANCHOR_OUT="$SCRATCH/anchor.out"
ANCHORED_FILE="$SCRATCH/anchored" FILE_LEVEL_FILE="$SCRATCH/file_level"
UNANCHORED_FILE="$SCRATCH/unanchored" SUMMARY_FILE="$SCRATCH/summary"
POST_OUT="$SCRATCH/post.out" POST_ERR="$SCRATCH/post.err"
resolve_tunable() {
  case "$1" in
    CODE_FINDER_COUNCIL_MODELS) printf '%s' "$CODE_FINDER_COUNCIL_MODELS" ;;
    CONFIDENCE_THRESHOLD) [[ "$scenario" == council ]] && printf 60 || printf 0 ;;
    MAX_FINDINGS) [[ "$scenario" != council ]] || printf 1 ;;
  esac
}
require_real_codex() { :; }
require_claude_version() { :; }
check_claude_sandbox() { [[ "$scenario" != blocked-finder ]]; }
require_commands() { :; }
acquire_claude_slot() { printf slot; }
release_claude_slot() { :; }
edit_status_comment() { printf '%s\n' "$4" >"$SCRATCH/status.txt"; }
submit_review() {
  while [[ $# -gt 0 ]]; do
    [[ "$1" != --dry-run ]] || break
    if [[ "$1" == --token-usage ]]; then
      printf '%s\n' "$2" >"$SCRATCH/token-usage"
    fi
    shift 2
  done
  printf '{}'
}
run_with_app_token() {
  if [[ "${*:3}" == "--timeout "*' gh api repos/owner/repo/pulls/1 --jq .head.sha' ]]; then
    [[ "${LIVE_HEAD:-}" != unavailable ]] || return 1
    printf '%s\n' "${LIVE_HEAD:-}"
    return
  fi
  if [[ "$3 $4" == "gh api" && "$5" == graphql ]]; then
    [[ ! -e "$SCRATCH/threads.FAIL" ]] || return 1
    cat "$SCRATCH/threads.json"
    return
  fi
  [[ "$*" == *"gh api -X PATCH repos/owner/repo/check-runs/42 --input -" ]] || return 1
  cat >>"$SCRATCH/check.json"
}
resolution() { touch "$SCRATCH/resolution-called"; }
if [[ "$scenario" == description-note* ]]; then
  export _GH_TOKEN_CACHE_2="test-token 9999999999" SCRATCH
  gh() {
    [[ "$#" -eq 6 && "$*" == "api --method POST repos/owner/repo/pulls/1/reviews --input "* ]] ||
      return 1
    printf '%s\n' "$6" >"$SCRATCH/posted-path"
    cp "$6" "$SCRATCH/posted.json"
    printf '{"id":7}'
  }
  export -f gh
fi
run_agent() {
  printf '%s\n' "$5" >>"$SCRATCH/calls"
  case "$5:$scenario" in
    code-2:bounded-council|editor:bounded-risky)
      PYTHONPATH="$SCRIPT_DIR" python3 -c 'import review_budget,sys
from pathlib import Path
state = Path(sys.argv[1])
review_budget.run(state, None, sys.argv[2], "file_read", path="target")' "$BOUNDED_STATE" "$5"
      if [[ "$5" == editor ]]; then cp editor "$4"; else cp intent "$4"; fi
      ;;
    code:council)
      cp "$3" "$SCRATCH/finder-input"
      [[ "$REVIEW_MODEL" == model-one ]] || return 1
      cp code "$4"
      printf 'first finder diagnostic\n' >"$4.stderr"
      printf '0.01\n' >"$4.cost"
      printf '1000\n' >"$4.tokens"
      ;;
    code-2:council)
      case "$REVIEW_HARNESS:$REVIEW_MODEL" in
        codex:model-two|agy:model-two) ;;
        *) return 1 ;;
      esac
      cp code-2 "$4"
      printf 'second finder diagnostic\n' >"$4.stderr"
      printf '100\n' >"$4.tokens"
      ;;
    code:code-exits) return 1 ;;
    code:code-output-then-exit) cp code "$4"; return 1 ;;
    intent:finder-timeout) return "$TIMEOUT_EXIT" ;;
    intent:finder-exits) return 1 ;;
    intent:finder-partial-output) cp intent "$4"; return 1 ;;
    intent:finder-empty) return 0 ;;
    intent:finder-invalid|editor:editor-invalid) printf 'no JSON here\n' >"$4" ;;
    editor:editor-timeout) return "$TIMEOUT_EXIT" ;;
    editor:editor-partial-output) cp editor "$4"; return 1 ;;
    security:security-healthy)
      [[ "$REVIEW_HARNESS:$REVIEW_MODEL" == "$default_harness:test" ]] || return 1
      [[ "$4" == "$CODE_DIR/"* ]] || return 1
      cp security "$4"
      ;;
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
    code:code-only|code:unset-council) cp intent "$4" ;;
    code:council-empty|code-2:council-empty) cp intent "$4" ;;
    code:council-failed|code:council-timeout|code:council-all-failed)
      printf 'first finder failed\n' >"$4.stderr"
      if [[ "$scenario" == council-timeout ]]; then return "$TIMEOUT_EXIT"; fi
      cp code "$4"
      return 1
      ;;
    code-2:council-failed|code-2:council-timeout)
      printf 'successful finder warning\n' >"$4.stderr"
      cp intent "$4"
      ;;
    code-2:council-all-failed) return 1 ;;
    code:council-session-limit) printf "You've hit your session limit · resets 5pm\n" >"$4" ;;
    code-2:council-session-limit) cp intent "$4" ;;
    code:council-account)
      printf 'Antigravity CLI could not authenticate.\n' >"$4.account"
      return 1
      ;;
    code-2:council-account) cp intent "$4" ;;
    code:council-agy-quota) cp intent "$4" ;;
    code-2:council-agy-quota)
      cp intent "$4"
      printf '%s\n' 'AGY_ERROR: {"error_code":429}' >"$4.stderr"
      write_run_file "$4.quota" "$(($(date +%s) + 60))"
      return 1
      ;;
    editor:council)
      [[ "$REVIEW_MODEL" == test ]] || return 1
      [[ ! -e .pr-review-raw.txt && ! -e .pr-review-raw-code-2.txt ]] || return 1
      cp "$3" "$SCRATCH/verifier-input"
      cp editor "$4"
      printf '300\n' >"$4.tokens"
      ;;
    *) cp "$5" "$4" ;;
  esac
}
"""
    return subprocess.run(
        [
            "bash",
            "-c",
            "\n".join(
                (
                    setup,
                    handlers,
                    helpers,
                    trap,
                    routing if scenario in ("security-healthy", "blocked-finder") else "",
                    stages,
                )
            ),
            "_",
            DAEMON,
            tmp_path,
            harness,
            scenario,
            str(results_state) if results_state else "",
            "dry" if dry_run else "live",
            live_head,
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )


@pytest.mark.parametrize("harness", ["codex", "claude"])
def test_blocked_finder_concludes_the_live_check_before_any_prompt(tmp_path, harness):
    result = _run_review(tmp_path, harness, "blocked-finder")
    assert result.returncode != 0
    assert not (tmp_path / "calls").exists()
    assert json.loads((tmp_path / "check.json").read_text())["conclusion"] == "neutral"
    assert "Review failed" in (tmp_path / "status.txt").read_text()


def test_dry_run_renders_verified_intent_corrections_in_one_body_note(tmp_path):
    result = _run_review(tmp_path, "codex", "description-note")
    assert result.returncode == 0, result.stderr
    contract = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    assert contract["dryrun_count"] == "3"
    review = json.loads(Path(contract["dryrun_preview"]).read_text())
    assert review["body"].startswith("Picking can reuse a stale target.")
    assert review["body"].count("## PR description corrections") == 1
    assert review["body"].count("Hold only arms on landing.") == 1
    assert review["body"].count("Pen ownership is already isolated.") == 1
    assert [comment["line"] for comment in review["comments"]] == [44]
    assert "Picking reuses a stale target." in review["comments"][0]["body"]
    assert json.loads(Path(contract["dryrun_payload"]).read_text()) == review
    assert contract["dryrun_preview"] == contract["dryrun_payload"]
    findings = json.loads(Path(contract["dryrun_findings"]).read_text())
    assert [finding["line"] for finding in findings["comments"]] == [42, 43, 44]
    assert not (tmp_path / "posted.json").exists()
    assert not (tmp_path / "check.json").exists()
    assert not (tmp_path / "status.txt").exists()


def test_posting_payload_contains_grouped_intent_corrections_and_no_duplicate_threads(tmp_path):
    dry_run = _run_review(tmp_path, "codex", "description-note")
    assert dry_run.returncode == 0, dry_run.stderr
    path = tmp_path / ".pr-review-payload.json"
    preview = path.read_bytes()

    result = _run_review(tmp_path, "codex", "description-note-post")
    assert result.returncode == 0, result.stderr
    review = json.loads(path.read_text())
    assert review["body"].startswith("Picking can reuse a stale target.")
    assert review["body"].count("## PR description corrections") == 1
    assert review["body"].count("Hold only arms on landing.") == 1
    assert review["body"].count("Pen ownership is already isolated.") == 1
    assert [comment["line"] for comment in review["comments"]] == [44]
    assert (tmp_path / "posted-path").read_text().strip() == str(path)
    assert path.read_bytes() == (tmp_path / "posted.json").read_bytes() == preview


def test_live_dry_run_saves_results_before_removing_checkout(tmp_path):
    scratch = tmp_path / "scratch" / "clone"
    scratch.mkdir(parents=True)
    state_dir = tmp_path / "state"
    result = _run_review(scratch, "codex", "description-note", results_state=state_dir)
    assert result.returncode == 0, result.stderr
    latest = state_dir / "dry-run-results" / "owner" / "repo" / "1" / ("a" * 40) / "latest"
    assert f"Dry-run results: {latest}" in result.stderr
    assert not scratch.parent.exists()
    findings = json.loads((latest / ".pr-review-findings.json").read_text())
    assert [finding["line"] for finding in findings["comments"]] == [42, 43, 44]
    payload = json.loads((latest / ".pr-review-payload.json").read_text())
    assert [comment["line"] for comment in payload["comments"]] == [44]
    assert "submitted review" not in result.stderr


def test_live_dry_run_saves_failed_finder_stderr_even_before_publish(tmp_path):
    state = tmp_path / "state"
    saved = state / "dry-run-results" / "owner" / "repo" / "1" / ("a" * 40)
    for scenario, pointer_name, expected_code in [
        ("council-failed", "latest", 0),
        ("council-all-failed", "latest-failed", 1),
    ]:
        scratch = tmp_path / scenario / "clone"
        scratch.mkdir(parents=True)
        result = _run_review(scratch, "claude", scenario, results_state=state)
        assert result.returncode == expected_code, result.stderr
        assert not scratch.parent.exists()
        pointer = saved / pointer_name
        assert f"Dry-run results: {pointer}" in result.stderr
        stderr = pointer / ".pr-review-raw.txt.stderr"
        assert stderr.read_text() == "first finder failed\n"
        assert stderr.stat().st_mode & 0o777 == 0o600
        assert not (pointer / ".pr-review-raw-code-2.txt.stderr").exists()
    assert list((saved / "latest-failed").iterdir()) == [
        saved / "latest-failed" / ".pr-review-raw.txt.stderr"
    ]
    assert (saved / "latest" / ".pr-review-findings.json").is_file()


@pytest.mark.parametrize("harness", ["claude", "codex", "agy"])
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
        ("security-healthy", None, {"code", "code-2", "intent", "security", "editor"}),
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


@pytest.mark.parametrize(
    ("scenario", "is_resolved", "thread_read_fails", "conclusion", "title"),
    [
        ("healthy", True, False, "success", "No findings open on this commit"),
        ("healthy", False, False, "failure", "Findings open on this commit"),
        ("healthy", False, True, "failure", "Could not verify open review threads"),
        ("council", False, True, "failure", "Could not verify open review threads"),
    ],
)
def test_publish_check_uses_verified_open_threads(
    tmp_path, scenario, is_resolved, thread_read_fails, conclusion, title
):
    older_thread = {
        "id": "previous-review",
        "isResolved": is_resolved,
        "path": "src/main.py",
        "originalLine": 10,
        "comments": {"nodes": [{"author": {"login": "app"}}]},
    }
    result = _run_review(
        tmp_path, "claude", scenario, threads=(older_thread,), thread_read_fails=thread_read_fails
    )
    assert result.returncode == 0, result.stderr
    if scenario == "healthy":
        assert "no new findings" in result.stderr
    else:
        assert "submitted review" in result.stderr
    check = json.loads((tmp_path / "check.json").read_text())
    assert check["status"] == "completed"
    assert check["conclusion"] == conclusion
    assert check["output"]["title"] == title
    if thread_read_fails:
        status = (tmp_path / "status.txt").read_text()
        assert "could not verify open review threads" in status.splitlines()[0]
        assert "pr-review-agent:sha:deadbeef" in status


@pytest.mark.parametrize("live_head", ["deadbeef", "advanced-head", "unavailable"])
def test_publish_guards_incremental_resolution_without_blocking_status(tmp_path, live_head):
    result = _run_review(tmp_path, "claude", "healthy", live_head=live_head)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "resolution-called").exists() == (live_head == "deadbeef")
    assert json.loads((tmp_path / "check.json").read_text())["status"] == "completed"


@pytest.mark.parametrize("harness", ["claude", "codex", "agy"])
def test_code_council_sends_confident_duplicates_to_one_blind_verifier_before_capping(
    tmp_path, harness
):
    result = _run_review(tmp_path, harness, "council")
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    assert sorted(calls[:2]) == ["code", "code-2"]
    assert calls[2:] == ["editor"]
    prompt = (tmp_path / "verifier-input").read_text()
    assert "model-one" not in prompt
    assert "model-two" not in prompt
    assert "Second model's summary." not in prompt
    candidates = json.loads(prompt.split("=== CANDIDATE FINDINGS ===\n")[1].split("\n\n===")[0])[
        "comments"
    ]
    assert [c["finder"] for c in candidates] == ["code"] * 3
    assert candidates[0]["body"] == candidates[1]["body"]
    assert [c["line"] for c in candidates] == [42, 42, 43]
    assert [c["confidence"] for c in candidates] == [100, 85, 75]
    payload = json.loads((tmp_path / ".pr-review-findings.json").read_text())
    assert [c["line"] for c in payload["comments"]] == [42]
    assert "1 additional finding omitted" in payload["summary"]
    assert (tmp_path / ".pr-review-raw.txt").read_text() == (tmp_path / "code").read_text()
    assert (tmp_path / ".pr-review-raw-code-2.txt").read_text() == (tmp_path / "code-2").read_text()
    assert (tmp_path / ".pr-review-raw.txt.stderr").read_text() == "first finder diagnostic\n"
    assert (
        tmp_path / ".pr-review-raw-code-2.txt.stderr"
    ).read_text() == "second finder diagnostic\n"
    assert (tmp_path / ".pr-review-raw.txt.cost").read_text() == "0.01\n"
    assert (tmp_path / ".pr-review-raw-code-2.txt.tokens").read_text() == "100\n"
    assert (tmp_path / "token-usage").read_text() == (
        "Token usage: 1,400 tokens (code: 1,000 · code-2: 100 · verifier: 300)\n"
    )


@pytest.mark.parametrize("scenario", ["council-empty", "council-failed", "council-timeout"])
def test_code_council_continues_with_successful_members(tmp_path, scenario):
    result = _run_review(tmp_path, "claude", scenario)
    assert sorted((tmp_path / "calls").read_text().splitlines()) == ["code", "code-2"]
    assert result.returncode == 0, result.stderr
    assert json.loads((tmp_path / ".pr-review-findings.json").read_text())["comments"] == []
    if scenario != "council-empty":
        assert "merge-skip: .pr-review-raw.txt exited" in result.stderr


def test_code_council_cannot_continue_when_every_member_fails(tmp_path):
    result = _run_review(tmp_path, "claude", "council-all-failed")
    assert result.returncode != 0
    assert "failure: all-lenses-failed " in result.stderr


def test_code_council_does_not_recover_from_a_session_limit(tmp_path):
    result = _run_review(tmp_path, "claude", "council-session-limit")
    assert result.returncode != 0
    assert "ignoring a session-limit classification under codex" in result.stderr


def test_code_council_does_not_recover_from_an_account_failure(tmp_path):
    result = _run_review(tmp_path, "claude", "council-account")
    assert result.returncode != 0
    assert "could not authenticate" in result.stderr


def test_code_council_keeps_valid_peer_after_an_agy_quota_failure(tmp_path):
    result = _run_review(tmp_path, "agy", "council-agy-quota")
    assert result.returncode == 0, result.stderr
    assert "continuing with the remaining Code Finders" in result.stderr
    assert "Review paused" not in (tmp_path / "status.txt").read_text()


def test_review_runs_one_finder_if_router_asks_for_two_without_a_council(tmp_path):
    result = _run_review(tmp_path, "codex", "unset-council")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "calls").read_text().splitlines() == ["code"]
    assert "running one Code Finder (codex:test)" in result.stderr


@pytest.mark.parametrize("scenario", ["bounded-council", "bounded-risky"])
@pytest.mark.parametrize("dry_run", [True, False])
def test_optional_limit_preserves_verification_without_a_clean_verdict(tmp_path, scenario, dry_run):
    result = _run_review(tmp_path, "codex", scenario, dry_run=dry_run)
    assert result.returncode == 0, result.stderr
    assert "call_limit" in result.stderr
    assert (tmp_path / ".pr-review-findings.json").exists()
    if dry_run:
        assert "dryrun_count=0" in result.stdout
        findings = json.loads((tmp_path / ".pr-review-findings.json").read_text())
        assert "Limited source exploration" in findings["summary"]
    else:
        check = json.loads((tmp_path / "check.json").read_text())
        assert check["conclusion"] == "neutral"
        body = (tmp_path / "status.txt").read_text()
        assert body.count("Limited source exploration") == 1
        if scenario == "bounded-risky":
            assert "> The flag defaults to false." in body
        assert "**No findings**" not in body
        assert "pr-review-agent:sha:deadbeef" in body


@pytest.mark.parametrize("mode", ["shadow", "selective"])
def test_only_selective_mode_can_skip_a_contradicted_batch(tmp_path, mode):
    result = _run_review(tmp_path, "codex", f"bounded-{mode}", dry_run=True)
    assert result.returncode == 0, result.stderr
    assert '"contradicted_indices": [0]' in result.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    assert calls == (["code", "editor"] if mode == "shadow" else ["code"])
    assert "Stale." not in (tmp_path / ".pr-review-findings.json").read_text()


@pytest.mark.parametrize(
    ("mode", "flags", "skip", "patch"),
    [
        ("shadow", [], "0", "lookup"),
        ("shadow", [], "0", ""),
        ("typo", ["--dry-run"], "0", ""),
        ("shadow", ["--dry-run"], "1", ""),
        ("", ["--dry-run"], "0", "lookup"),
        ("shadow", ["--dry-run"], "0", "invalid"),
    ],
)
def test_invalid_experiment_stops_before_review_preflight(mode, flags, skip, patch):
    import os

    result = subprocess.run(
        ["bash", DAEMON / "review-pr.sh", *flags, "https://github.com/owner/repo/pull/1"],
        env={
            **os.environ,
            "PRA_BOUNDED_REVIEW": mode,
            "PRA_BOUNDED_DIFF": patch,
            "SKIP_EDITOR": skip,
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    setting = "PRA_BOUNDED_DIFF" if not mode or patch == "invalid" else "PRA_BOUNDED_REVIEW"
    assert f"{setting} requires" in result.stderr
    assert "harness:" not in result.stderr
