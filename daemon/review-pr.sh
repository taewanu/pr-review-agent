#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/lib.sh"

# Validate the harness and model before posting a status that announces a review.
REVIEW_HARNESS="$(resolve_review_harness "$SCRIPT_DIR/../.env")"
REVIEW_MODEL="$(resolve_review_model "$SCRIPT_DIR/../.env" "$REVIEW_HARNESS")"
log_info "harness: ${REVIEW_HARNESS}"

for cmd in gh "$REVIEW_HARNESS" jq git python3 openssl curl; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    log_err "missing '$cmd' on PATH"
    exit 1
  fi
done
case "$REVIEW_HARNESS" in
  claude) require_claude_version || exit 1 ;;
  codex) require_real_codex || exit 1 ;;
esac
# The App key substitutes for gh auth login; the App ID is resolved for the base repo.
if [[ ! -r "$APP_KEY_PATH" ]]; then
  log_err "App private key not readable at $APP_KEY_PATH — place it there or set APP_KEY_PATH (ADR 0036)"
  exit 1
fi

KEEP_SCRATCH=0
DRY_RUN=0
LAST_SHA=""
AT_SHA=""
APP_ID=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --keep-scratch)
      KEEP_SCRATCH=1
      shift
      ;;
    --app-id)
      # The App id, threaded from poll.sh (config-authoritative). The manual
      # one-shot omits it and self-resolves from .env below.
      if [[ $# -lt 2 ]]; then
        log_err "--app-id requires a value"
        exit 1
      fi
      APP_ID="$2"
      shift 2
      ;;
    --at-sha)
      # Review the PR as of an earlier commit (a bug later fixed within the same
      # PR), for reproducible recall measurement by the eval harness. Overrides
      # HEAD_OID so the checkout, diff, and anchoring all target that commit, and
      # diffs base...<sha> via the compare API. Implies --dry-run: findings
      # anchored to the old commit would mis-anchor if posted to the live PR.
      #
      # Pins the code only. The PR title and body are fetched live, so a
      # description rewritten since <sha> still reaches the intent lens and the
      # editor, the two that read it. A description naming the bugs under
      # measurement is an answer key, and recall from those two is then not a
      # measurement. Warned about at run time below.
      if [[ $# -lt 2 ]]; then
        log_err "--at-sha requires a value"
        exit 1
      fi
      # A short sha reaches `git fetch` as an unknown ref and fails with a raw
      # "couldn't find remote ref"; operators paste short shas from `git log`.
      if [[ ! "$2" =~ ^[0-9a-f]{40}$ ]]; then
        log_err "--at-sha needs a full 40-character sha, got '$2'"
        exit 1
      fi
      AT_SHA="$2"
      DRY_RUN=1
      KEEP_SCRATCH=1
      shift 2
      ;;
    --dry-run)
      # Measurement / local-preview mode: run the full generation pipeline
      # (lenses → merge → editor → findings) but post nothing to the PR — no
      # status comment, no review object, no thread resolution. Implies
      # --keep-scratch so the findings payload and .cost sidecars survive for a
      # caller (the eval harness) to read. Bypasses the already-reviewed sentinel
      # skip so a re-measurement of the same HEAD still runs.
      DRY_RUN=1
      KEEP_SCRATCH=1
      shift
      ;;
    --last-sha)
      if [[ $# -lt 2 ]]; then
        log_err "--last-sha requires a value"
        exit 1
      fi
      LAST_SHA="$2"
      shift 2
      ;;
    -*)
      log_err "unknown flag: $1"
      exit 1
      ;;
    *)
      break
      ;;
  esac
done

if [[ $# -ne 1 ]]; then
  log_err "usage: review-pr.sh [--keep-scratch] [--dry-run] [--at-sha <sha>] [--last-sha <sha>] <pr-url>"
  exit 1
fi

PR_URL="$1"

if [[ ! "$PR_URL" =~ ^https://github\.com/([^/]+)/([^/]+)/pull/([0-9]+) ]]; then
  log_err "invalid PR URL: $PR_URL"
  exit 1
fi
BASE_OWNER="${BASH_REMATCH[1]}"
BASE_REPO="${BASH_REMATCH[2]}"
PR_NUMBER="${BASH_REMATCH[3]}"

# Bind every log line below to this PR so parallel reviews are attributable in
# the interleaved daemon output (the plain [pr-review-agent] prefix is for
# cycle-level lines in poll.sh/run.sh).
log_set_pr_context "$BASE_REPO" "$PR_NUMBER"

# Set after derive_pr_metadata; leave blank so a log_failure before it still has
# the placeholder field populated.
HEAD_OID=""

STATUS_COMMENT_ID=""

# Read the SHA trail before the in-place edit overwrites it.
STATUS_TRAIL_PRIOR=""

# Tell the EXIT trap not to flip an already successful review to failed.
STATUS_DONE=0

LAST_FAILURE_CATEGORY=""

STATUS_PAUSE_UNTIL=""

CHECK_RUN_ID=""
CHECK_RUN_CONCLUDED=0

LOCK_FILE=""
CODE_DIR=""
INTENT_DIR=""
INTENT_FILE=""

# Read sidecars before cleanup removes them; sum only reserved names, not a PR's
# files. Process substitution keeps the total in this shell.
log_total_review_cost() {
  [[ -n "${SCRATCH:-}" ]] || return 0
  # Without a cost sidecar the ledger records unknown, not $0.
  local total_cost="" cost_file
  while IFS= read -r cost_file; do
    total_cost="$(awk -v a="${total_cost:-0}" -v b="$(cat "$cost_file")" 'BEGIN { printf "%.3f", a + b }')"
  done < <(find "$SCRATCH" ${CODE_DIR:+"$CODE_DIR"} -maxdepth 1 -name ".pr-review-*.cost" -type f)
  if [[ -n "$total_cost" ]]; then
    log_info "total review cost: \$${total_cost}"
  fi
  # Exclude unclassified and dry-run attempts so repeatedly measured fixtures
  # don't skew the production routing ledger.
  if [[ -n "${ROUTE_VERDICT:-}" && $DRY_RUN -eq 0 ]]; then
    record_route_observation "$PR_URL" "$HEAD_OID" "$ROUTE_VERDICT" "$total_cost"
  fi
}

cleanup() {
  release_pr_lock "${LOCK_FILE:-}"
  if [[ -n "${CODE_DIR:-}" ]]; then
    if [[ $KEEP_SCRATCH -eq 1 && -d "$SCRATCH" ]]; then
      local artifact
      for artifact in "$CODE_DIR"/.pr-review-*; do
        [[ ! -f "$artifact" ]] || mv "$artifact" "$SCRATCH/"
      done
    fi
    rm -rf "$CODE_DIR"
  fi
  if [[ -n "$INTENT_DIR" ]]; then
    rm -rf "$INTENT_DIR"
  fi
  if [[ $KEEP_SCRATCH -eq 0 && -n "${SCRATCH:-}" ]]; then
    rm -rf "$(dirname "$SCRATCH")"
  fi
}

# End any open check on exit: an in-progress check may block merging. Use
# neutral because a daemon failure isn't a verdict on the PR.
conclude_check_incomplete() {
  [[ -n "${CHECK_RUN_ID:-}" ]] || return 0
  [[ "${CHECK_RUN_CONCLUDED:-0}" -eq 0 ]] || return 0
  log_info "review did not complete; concluding check run ${CHECK_RUN_ID} as neutral"
  complete_check_run "$BASE_OWNER" "$BASE_REPO" "$CHECK_RUN_ID" neutral \
    "Review did not complete" \
    "No verdict was reached, so this run does not gate the merge. The daemon reviews this commit again on a later polling cycle; the status comment carries why this one stopped."
  CHECK_RUN_CONCLUDED=1
  return 0
}

# Update only a live status for an incomplete run so it doesn't stay Reviewing.
# A best-effort status edit must not change the original exit result.
flip_status_failed() {
  local rc="$1"
  [[ "$rc" -ne 0 ]] || return 0
  # Log cost even if the run failed before the status comment existed.
  log_total_review_cost
  [[ "${STATUS_DONE:-0}" -eq 0 ]] || return 0
  [[ -n "${STATUS_COMMENT_ID:-}" ]] || return 0
  local reason failed_head failed_block failed_body
  reason="$(status_failure_reason "${LAST_FAILURE_CATEGORY:-unknown}" || true)"
  # Name the resume time rather than promise a retry during the quota pause.
  if [[ -n "${STATUS_PAUSE_UNTIL:-}" ]]; then
    failed_head="⚠️ Review paused for $(status_sha_link "$HEAD_REPO_URL" "$HEAD_OID"), retrying after $(format_clock_time "$STATUS_PAUSE_UNTIL")"
  else
    failed_head="⚠️ Review failed for $(status_sha_link "$HEAD_REPO_URL" "$HEAD_OID"), will retry next cycle"
  fi
  failed_block=""
  [[ -n "$reason" ]] && failed_block="> ${reason}"
  # Preserve the prior trail without recording an unsuccessful SHA.
  failed_body="$(render_status_comment \
    "$failed_head" "$STATUS_SCOPE" "$STATUS_FILE_COUNT" "$STATUS_FILES" "$failed_block" "$STATUS_TRAIL_PRIOR")"
  edit_status_comment "$BASE_OWNER" "$BASE_REPO" "$STATUS_COMMENT_ID" "$failed_body"
  log_info "status comment flipped to failed (${LAST_FAILURE_CATEGORY:-unknown})"
  return 0
}

# Conclude the check first: it can block a merge, and the watchdog may be
# about to escalate to KILL. Remove scratch and the lock last.
on_exit() {
  conclude_check_incomplete
  flip_status_failed "$1"
  cleanup
}

# Parse the `file_level_failed=<n>` count; a missing count means none failed.
extract_file_level_failed() {
  local stderr_path="$1"
  local n
  n="$(grep -m1 '^file_level_failed=' "$stderr_path" 2>/dev/null | cut -d= -f2 || true)"
  [[ "$n" =~ ^[0-9]+$ ]] && printf '%s' "$n" || printf '0'
}

extract_truncated_count() {
  local stderr_path="$1"
  local n
  n="$(grep -m1 '^truncated_count=' "$stderr_path" 2>/dev/null | cut -d= -f2 || true)"
  [[ -n "$n" ]] && printf '%s' "$n" || printf '0'
}

# resolution: best-effort because the review has already landed.
resolution() {
  local threads_file candidates_file retry_file notes_file notes_jsonl finding_file judge_raw
  threads_file="$SCRATCH/.pr-review-threads.json"
  candidates_file="$SCRATCH/.pr-review-candidates.json"
  retry_file="$SCRATCH/.pr-review-retry.json"
  notes_file="$SCRATCH/.pr-review-stamps.json"
  notes_jsonl="$SCRATCH/.pr-review-stamps.jsonl"

  if ! fetch_open_review_threads "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" >"$threads_file"; then
    log_info "reviewThreads query failed; skipping resolution"
    return 0
  fi

  # A stamped thread only needs a resolution retry, not another judgment or stamp.
  if ! python3 "$SCRIPT_DIR/resolve_threads.py" select-retry \
    --threads "$threads_file" --operator "$PRA_BOT_LOGIN_GQL" >"$retry_file"; then
    printf '[]' >"$retry_file"
  fi

  # Include untouched candidates: a fix can land away from the flagged line.
  # After a rebase the full diff's old side is in the wrong coordinate space,
  # so don't filter by hunk. Cap both buckets to bound serial judge time.
  local untouched_cap="${RESOLVE_UNTOUCHED_CAP:-5}"
  local touched_cap="${RESOLVE_TOUCHED_CAP:-10}"
  local select_args=(--threads "$threads_file" --diff "$DIFF_FILE" --operator "$PRA_BOT_LOGIN_GQL"
    --untouched-cap "$untouched_cap" --touched-cap "$touched_cap")
  if [[ $diff_scoped -eq 0 ]]; then
    select_args+=(--all-open)
  fi
  if ! python3 "$SCRIPT_DIR/resolve_threads.py" select "${select_args[@]}" >"$candidates_file"; then
    log_info "candidate selection failed; skipping judgment"
    printf '[]' >"$candidates_file"
  fi

  : >"$notes_jsonl"
  local n
  n="$(jq 'length' "$candidates_file")"
  if [[ "$n" -gt 0 ]]; then
    log_info "judging ${n} candidate thread(s) for commit-driven resolution"
    local fix_check_timeout="${FIX_CHECK_AGENT_TIMEOUT:-180}"
    local i tid loc verdict fixed rationale rc judge_prompt
    for ((i = 0; i < n; i++)); do
      tid="$(jq -r ".[$i].thread_id" "$candidates_file")"
      loc="$(jq -r ".[$i] | .path + (if .line == null then \"\" else \":\" + (.line | tostring) end)" \
        "$candidates_file")"
      finding_file="$SCRATCH/.pr-review-finding-${i}.json"
      jq ".[$i] | {path, line, finding_body}" "$candidates_file" >"$finding_file"

      judge_raw="$SCRATCH/.pr-review-judge-${i}.txt"
      # Keyed by the finding's index like the finding file itself, so each
      # candidate's prompt survives the loop as its own post-mortem artifact
      # (the loop is serial; nothing can clobber).
      judge_prompt="$SCRATCH/.pr-review-judge-prompt-${i}.txt"
      {
        printf 'Judge this Finding per your instructions and emit the verdict JSON.\n'
        printf 'The PR under review: %s\n' "$PR_URL"
        printf 'The Finding to judge is at: %s\n' "$(basename "$finding_file")"
      } >"$judge_prompt"
      rc=0
      (
        # Count judge-fix calls against the same global agent cap as finders and editor.
        slot="$(acquire_claude_slot judge-fix)"
        cd "$SCRATCH"
        inner_rc=0
        run_agent read-only "$fix_check_timeout" "$judge_prompt" "$judge_raw" \
          judge-fix review-agent-fix-check ||
          inner_rc=$?
        release_claude_slot "$slot"
        exit "$inner_rc"
      ) || rc=$?
      if [[ "$rc" -ne 0 || ! -s "$judge_raw" ]]; then
        log_info "fix-check failed for ${loc} (${tid}), rc=${rc}; leaving open"
        continue
      fi

      verdict="$(python3 "$SCRIPT_DIR/resolve_threads.py" parse-verdict "$judge_raw")"
      fixed="$(jq -r '.fixed' <<<"$verdict")"
      rationale="$(jq -r '.rationale' <<<"$verdict")"
      if [[ "$fixed" == "true" ]]; then
        log_info "fix detected ${loc} (${tid}): ${rationale}"
        # Pull comment_id (the in-place edit target) and finding_body straight from
        # the candidate, so the multi-line body never round-trips through a shell var.
        jq -c --argjson i "$i" --arg rationale "$rationale" \
          '.[$i] | {thread_id, comment_id, path, line, head_line, head_start_line, finding_body, rationale: $rationale}' \
          "$candidates_file" >>"$notes_jsonl"
      else
        log_info "left open ${loc} (${tid}): ${rationale}"
      fi
    done
  fi
  jq -sc '.' "$notes_jsonl" >"$notes_file" 2>/dev/null || printf '[]' >"$notes_file"

  local notes_n retry_n
  notes_n="$(jq 'length' "$notes_file")"
  retry_n="$(jq 'length' "$retry_file")"
  if [[ "$notes_n" -eq 0 && "$retry_n" -eq 0 ]]; then
    log_info "nothing to resolve (no fixed findings, no retries)"
    return 0
  fi

  log_info "stamping ${notes_n} resolved finding(s), retrying ${retry_n} resolve(s)"
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    python3 "$SCRIPT_DIR/resolve_threads.py" act \
    --notes "$notes_file" --retry "$retry_file" \
    --head-owner "$HEAD_REPO_OWNER" --head-repo "$HEAD_REPO_NAME" --head-sha "$HEAD_OID" ||
    log_info "resolution stamping failed (non-fatal)"
  return 0
}

# Warm the base installation token in this shell before substitution-bound calls.
[[ -n "$APP_ID" ]] || APP_ID="$(resolve_tunable GITHUB_APP_ID "$SCRIPT_DIR/../.env")"
if [[ -z "$APP_ID" ]]; then
  log_err "no GITHUB_APP_ID (pass --app-id or set it in .env) — cannot authenticate as the App (ADR 0036)"
  exit 1
fi
if ! app_auth_init "$BASE_OWNER" "$BASE_REPO" "$APP_ID"; then
  log_err "App not installed on ${BASE_OWNER}/${BASE_REPO}, or the installation probe failed"
  exit 1
fi
app_auth_warm || {
  log_err "could not mint an App token for ${BASE_OWNER}/${BASE_REPO}"
  exit 1
}

meta="$(derive_pr_metadata "$PR_URL")" || exit 1
HEAD_REPO_OWNER="$(jq -r '.headRepositoryOwner.login' <<<"$meta")"
HEAD_REPO_NAME="$(jq -r '.headRepository.name' <<<"$meta")"
HEAD_REF="$(jq -r '.headRefName' <<<"$meta")"
HEAD_OID="$(jq -r '.headRefOid' <<<"$meta")"
BASE_REF="$(jq -r '.baseRefName // empty' <<<"$meta")"
BASE_OID="$(jq -r '.baseRefOid // empty' <<<"$meta")"
HEAD_REPO="${HEAD_REPO_OWNER}/${HEAD_REPO_NAME}"
# Use the head repo for commit and scope links so fork SHAs resolve.
HEAD_REPO_URL="https://github.com/${HEAD_REPO}"
log_info "head: ${HEAD_REPO}@${HEAD_REF} (${HEAD_OID:0:12})"

# --at-sha pins the review to an earlier PR commit (recall measurement). Override
# HEAD_OID here, after the live head is logged, so the checkout, diff, and finding
# anchoring below all target the pinned commit. HEAD_REF stays the live head ref,
# used only for the PR-head fetch (the pinned commit is fetched by SHA).
if [[ -n "$AT_SHA" ]]; then
  HEAD_OID="$AT_SHA"
  log_info "pinned to ${AT_SHA:0:12} (--at-sha, dry-run)"
  # Stated every run, not gated on whether the body actually changed: proving it
  # did would need the description as of <sha>, which the API does not keep.
  log_info "pin covers the code only: the PR description is read live, not as of ${AT_SHA:0:12}; if it was rewritten since, the intent lens and the editor read the newer text"
fi

# A concurrently dispatched review can set the quota pause after polling starts.
if PAUSE_DEADLINE="$(session_pause_active)"; then
  log_info "session limit pause active until $(format_clock_time "$PAUSE_DEADLINE"), skipping review"
  exit 1
fi

# Lock before creating scratch or mutating GitHub. Cleanup owns the lock once acquired.
if ! LOCK_FILE="$(acquire_pr_lock "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER")"; then
  log_info "review already in progress for ${BASE_OWNER}/${BASE_REPO}#${PR_NUMBER}, skipping"
  exit 0
fi
trap 'on_exit $?' EXIT
# A signal kills the shell without running the EXIT trap unless it is trapped,
# and the signalled death is exactly the case that matters: poll.sh's per-PR
# watchdog sends TERM before it escalates to KILL, and Ctrl-C on the foreground
# daemon sends INT. Either would otherwise leave the checks row in_progress
# forever. Exiting re-enters the EXIT trap with the conventional 128+signal code.
trap 'exit 143' TERM
trap 'exit 130' INT

# Idempotency for the sequential case: skip if the operator already reviewed this
# exact HEAD (the lock above covers the concurrent case). poll.sh dedups before
# dispatch, but the manual one-shot bypasses that. A discovery failure falls
# through to reviewing rather than skipping on uncertainty.
if [[ $DRY_RUN -eq 0 ]] &&
  existing_sha="$(discover_sentinel_sha "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" "$PRA_BOT_LOGIN_REST")" &&
  [[ "$existing_sha" == "$HEAD_OID" ]]; then
  log_info "already reviewed ${HEAD_OID:0:12}, skipping"
  exit 0
fi

SCRATCH="$(make_clone_dir pr-review-agent)"
if [[ $KEEP_SCRATCH -eq 1 ]]; then
  log_info "per-PR clone (kept): $SCRATCH"
else
  log_info "per-PR clone: $SCRATCH"
fi

arm_git_stall_timeout
run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
  gh repo clone "$HEAD_REPO" "$SCRATCH" -- --quiet --depth=1 --no-tags
(
  cd "$SCRATCH"
  # PR refs are server-side stable even after the head branch is deleted or
  # squash-merged into an unreachable SHA. The `--branch $HEAD_REF` shortcut
  # silently breaks on merged PRs whose branch has since been deleted.
  git fetch --quiet --depth=1 origin "refs/pull/${PR_NUMBER}/head"
  # --at-sha checks out an earlier PR commit the depth-1 head fetch above doesn't
  # include; fetch that commit by SHA (GitHub serves reachable SHAs).
  [[ -n "$AT_SHA" ]] && git fetch --quiet --depth=1 origin "$AT_SHA"
  git checkout --quiet --detach "$HEAD_OID"
)
clear_reserved_names "$SCRATCH"

# Bare filenames inside the scratch dir, all under the prefix
# clear_reserved_names reserves. The claude prompt below references the diff by
# basename so a $TMPDIR containing a space can't break the named path.
DIFF_BASENAME=".pr-review-diff.txt"
DIFF_FILE="$SCRATCH/$DIFF_BASENAME"
# Agents read line numbers from a copy; anchor and validate against the raw diff.
NUMBERED_BASENAME=".pr-review-diff-numbered.txt"
NUMBERED_FILE="$SCRATCH/$NUMBERED_BASENAME"
# Keep Code and Security Finder output outside the clone so peers and the
# Verifier can't read transcripts, model metadata, or raw findings via tools.
CODE_DIR="$(mktemp -d /tmp/pr-review-code.XXXXXX)"
RAW_FILE="$CODE_DIR/.pr-review-raw.txt"

# A refactor commit can claim behavior preservation. Mark unavailable evidence
# explicitly so the intent role sees a gap rather than a reason to guess.
build_intent_file() {
  local n owner repo issue_json
  {
    printf '# What this change says it does\n\n'
    printf '## PR title\n\n%s\n\n' "$(jq -r '.title // ""' <<<"$meta")"
    printf '## PR description\n\n'
    jq -r 'if (.body // "") == "" then "(empty)" else .body end' <<<"$meta"
    printf '\n## Commit messages\n\n'
    jq -r 'if ((.commits // []) | length) == 0 then "(unavailable)" else
      .commits[] | "- `\(.oid[0:7])` \(.messageHeadline)"
        + (if (.messageBody // "") != "" then "\n\n  " + (.messageBody | gsub("\n"; "\n  ")) else "" end)
      end' <<<"$meta"
    printf '\n'
  } >"$INTENT_FILE"

  while read -r n owner repo; do
    [[ -z "$n" ]] && continue
    # Each closing reference carries its own repo, so a cross-repo `Closes` is
    # fetched from where the issue actually lives, not from the PR's base.
    if ! issue_json="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" --timeout "${GH_API_CALL_TIMEOUT:-90}" \
      gh issue view "$n" --repo "$owner/$repo" --json title,body 2>/dev/null)"; then
      printf '\n## Linked issue %s/%s#%s\n\n(unreadable: private, deleted, or the fetch failed)\n' \
        "$owner" "$repo" "$n" >>"$INTENT_FILE"
      log_info "intent: ${owner}/${repo}#${n} unreadable, continuing without it"
      continue
    fi
    {
      printf '\n## Linked issue %s/%s#%s: ' "$owner" "$repo" "$n"
      jq -r '.title // ""' <<<"$issue_json"
      printf '\n'
      jq -r 'if (.body // "") == "" then "(empty)" else .body end' \
        <<<"$issue_json"
      printf '\n'
    } >>"$INTENT_FILE"
  done < <(jq -r '.closingIssuesReferences[]? |
    "\(.number) \(.repository.owner.login) \(.repository.name)"' <<<"$meta")
}

PAYLOAD_FILE="$SCRATCH/.pr-review-payload.json"
ANCHORED_FILE="$SCRATCH/.pr-review-anchored.json"
FILE_LEVEL_FILE="$SCRATCH/.pr-review-file-level.json"
UNANCHORED_FILE="$SCRATCH/.pr-review-unanchored.json"
SUMMARY_FILE="$SCRATCH/.pr-review-summary.txt"
EXTRACT_ERR="$SCRATCH/.pr-review-extract.err"
EDIT_ERR="$SCRATCH/.pr-review-edit.err"
ANCHOR_OUT="$SCRATCH/.pr-review-anchor.out"
POST_ERR="$SCRATCH/.pr-review-post.err"
# create-review.sh echoes the full gh-api review JSON on success. Capture it here
# rather than let it leak to the operator's terminal; the review id is parsed out
# for a one-line success log.
POST_OUT="$SCRATCH/.pr-review-post.out"

log_step "fetching diff"
# Use incremental scope only after verifying ancestry; diverged tips may
# pull unrelated base changes into the diff. The shallow clone cannot prove ancestry.
diff_scoped=0
if [[ -n "$AT_SHA" ]]; then
  # Pinned-commit review (--at-sha): diff base...<sha> via the compare API, the
  # at-sha analog of `gh pr diff`. Server-side merge-base diff, so the shallow
  # clone's missing local merge-base is a non-issue. Same-repo PRs only (the base
  # lives in BASE_OWNER/BASE_REPO); a fork's base would need a cross-repo compare.
  GH_API_CALL_TIMEOUT="${GH_API_CALL_TIMEOUT:-90}"
  at_diff_rc=0
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" --timeout "$GH_API_CALL_TIMEOUT" \
    gh api "repos/${BASE_OWNER}/${BASE_REPO}/compare/${BASE_REF}...${AT_SHA}" \
    -H "Accept: application/vnd.github.diff" >"$DIFF_FILE" || at_diff_rc=$?
  if [[ "$at_diff_rc" -ne 0 ]]; then
    log_failure "$FAIL_DIFF_FETCH_FAILED" "$PR_URL" "$HEAD_OID" \
      "compare ${BASE_REF}...${AT_SHA:0:12} exited $at_diff_rc"
    exit 1
  fi
elif [[ -n "$LAST_SHA" ]]; then
  if is_fast_forward "$HEAD_REPO" "$LAST_SHA" "$HEAD_OID"; then
    if (cd "$SCRATCH" && git fetch --quiet origin "$LAST_SHA" 2>/dev/null); then
      (cd "$SCRATCH" && git diff "$LAST_SHA..HEAD") >"$DIFF_FILE"
      diff_scoped=1
      log_info "diff scoped to ${LAST_SHA:0:12}..HEAD"
    else
      log_info "could not fetch ${LAST_SHA:0:12}, falling back to full PR diff"
    fi
  else
    log_info "non-fast-forward since ${LAST_SHA:0:12} (force-push/rebase), using full PR diff"
  fi
fi
if [[ -z "$AT_SHA" && $diff_scoped -eq 0 ]]; then
  # Give diff fetch its own cap so a stall can be classified before the outer PR watchdog fires.
  GH_API_CALL_TIMEOUT="${GH_API_CALL_TIMEOUT:-90}"
  diff_rc=0
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" --timeout "$GH_API_CALL_TIMEOUT" \
    gh pr diff "$PR_URL" >"$DIFF_FILE" || diff_rc=$?
  if [[ "$diff_rc" -eq "$TIMEOUT_EXIT" ]]; then
    log_failure "$FAIL_DIFF_FETCH_TIMEOUT" "$PR_URL" "$HEAD_OID" "gh pr diff exceeded ${GH_API_CALL_TIMEOUT}s"
    exit 1
  elif [[ "$diff_rc" -ne 0 ]]; then
    log_failure "$FAIL_DIFF_FETCH_FAILED" "$PR_URL" "$HEAD_OID" "gh pr diff exited $diff_rc"
    exit 1
  fi
fi

# Line-numbered diff for the agents; anchoring still uses the raw diff.
python3 "$SCRIPT_DIR/anchor_findings.py" number "$DIFF_FILE" >"$NUMBERED_FILE"

semgrep_config="$(resolve_tunable SEMGREP_CONFIG "$SCRIPT_DIR/../.env")"
route_args=("$DIFF_FILE" --meta-stdin --repo-dir "$SCRATCH")
if [[ -n "$semgrep_config" ]]; then
  route_args+=("--semgrep-config=$semgrep_config")
fi
route="$(python3 "$SCRIPT_DIR/route_diff.py" route "${route_args[@]}" <<<"$meta")"
PR_KIND="$(jq -r '.pr_kind' <<<"$route")"
PR_RISKY="$(jq -r '.risky' <<<"$route")"
CODE_FINDER_MODELS="$(jq -r '.code_finder_models' <<<"$route")"
RUN_INTENT_FINDER="$(jq -r '.run_intent_finder' <<<"$route")"
RUN_SECURITY_FINDER="$(jq -r '.run_security_finder' <<<"$route")"
risky_path_count="$(jq '.risky_paths | length' <<<"$route")"
semgrep_rule_count="$(jq '.semgrep_findings | length' <<<"$route")"
model_risky=skipped
if [[ "$PR_RISKY" == false && "$PR_KIND" != tidying && -s "$DIFF_FILE" ]]; then
  risk_check_model="$(resolve_risk_check_model "$SCRIPT_DIR/../.env" "$REVIEW_HARNESS" "$REVIEW_MODEL")"
  if ! model_risky="$(
    REVIEW_EFFORT="$(resolve_review_effort "$SCRIPT_DIR/../.env")" \
      CLAUDE_SLOT_POOL_SIZE="$(resolve_tunable CLAUDE_SLOT_POOL_SIZE "$SCRIPT_DIR/../.env")" \
      run_risk_check "$NUMBERED_FILE" "$CODE_DIR" "$risk_check_model"
  )"; then
    log_info "warning: diff-only risk check failed or returned invalid output; continuing without its signal"
    model_risky=unavailable
  elif [[ "$model_risky" == true ]]; then
    PR_RISKY=true
    RUN_SECURITY_FINDER=true
  fi
fi
log_info "pre-review router: kind=$PR_KIND risky=$PR_RISKY code_models=$CODE_FINDER_MODELS intent=$RUN_INTENT_FINDER security=$RUN_SECURITY_FINDER risky_paths=$risky_path_count semgrep_rules=$semgrep_rule_count model_risky=$model_risky"
if [[ "$PR_KIND" == tidying ]]; then
  ROUTE_VERDICT="prose-only"
else
  ROUTE_VERDICT="behaviour"
fi

# Use parallel arrays to keep finder payloads index-aligned on Bash 3.2.
LENS_LABELS=(code intent)
LENS_RAW_FILES=(
  "$RAW_FILE"
  ".pr-review-raw-intent.txt"
)
if [[ "$RUN_INTENT_FINDER" == true ]]; then
  INTENT_DIR="$(mktemp -d /tmp/pr-review-intent.XXXXXX)"
  INTENT_FILE="$INTENT_DIR/.pr-review-intent.md"
  LENS_RAW_FILES[1]="$INTENT_DIR/${LENS_RAW_FILES[1]}"
  build_intent_file
else
  LENS_LABELS=(code)
  LENS_RAW_FILES=("$RAW_FILE")
  log_info "intent role skipped: no description and no linked issue"
fi
if [[ "$RUN_SECURITY_FINDER" == true ]]; then
  LENS_LABELS+=(security)
  LENS_RAW_FILES+=("$CODE_DIR/.pr-review-raw-security.txt")
fi

AUTHOR_FILE="${INTENT_DIR:-$SCRATCH}/.pr-review-author.json"

GUIDANCE_BASENAME=".pr-review-guidance.json"
if ! run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" --timeout "${GH_API_CALL_TIMEOUT:-90}" \
  python3 "$SCRIPT_DIR/review_guidance.py" "$SCRATCH" "${BASE_OWNER}/${BASE_REPO}" "$BASE_OID" "$DIFF_FILE" \
  >"$SCRATCH/$GUIDANCE_BASENAME"; then
  log_err "REVIEW.md lookup failed for ${BASE_OWNER}/${BASE_REPO}@${BASE_OID:0:12}; continuing without guidance"
  rm -f "$SCRATCH/$GUIDANCE_BASENAME"
  GUIDANCE_BASENAME=""
elif [[ ! -s "$SCRATCH/$GUIDANCE_BASENAME" ]]; then
  rm -f "$SCRATCH/$GUIDANCE_BASENAME"
  GUIDANCE_BASENAME=""
fi

# Post (or reuse) status before the review so the author can see its scope.
STATUS_FILES="$(python3 "$SCRIPT_DIR/diff_paths.py" "$DIFF_FILE")"
STATUS_FILE_COUNT="$(printf '%s' "$STATUS_FILES" | grep -c . || true)"
# Show the scope that was actually reviewed. Always name the base so stacked
# PRs are unambiguous without an extra default-branch lookup.
if [[ $diff_scoped -eq 1 ]]; then
  STATUS_SCOPE="$(status_scope_link "$HEAD_REPO_URL" "$LAST_SHA" "$HEAD_OID" "$BASE_REF")"
else
  STATUS_SCOPE="$(status_scope_link "$HEAD_REPO_URL" "" "$HEAD_OID" "$BASE_REF")"
fi
# Recover the existing SHA trail before overwriting the status body.
if [[ $DRY_RUN -eq 0 ]]; then
  STATUS_COMMENT_ID="$(find_status_comment "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" "$PRA_BOT_LOGIN_REST")"
  if [[ -n "$STATUS_COMMENT_ID" ]]; then
    STATUS_TRAIL_PRIOR="$(status_comment_body "$BASE_OWNER" "$BASE_REPO" "$STATUS_COMMENT_ID" |
      python3 "$SCRIPT_DIR/status_trail.py" 2>/dev/null || true)"
  fi

  # The "Reviewing…" render carries the prior trail unchanged — this tick's SHA is
  # not reviewed yet; the terminal render below folds it in.
  reviewing_body="$(render_status_comment \
    "$(render_status_headline "$PRA_BOT_LOGIN_GQL" reviewing \
      "$(status_sha_link "$HEAD_REPO_URL" "$HEAD_OID")" "$HEAD_OID")" \
    "$STATUS_SCOPE" "$STATUS_FILE_COUNT" "$STATUS_FILES" "" "$STATUS_TRAIL_PRIOR")"
  if [[ -n "$STATUS_COMMENT_ID" ]]; then
    edit_status_comment "$BASE_OWNER" "$BASE_REPO" "$STATUS_COMMENT_ID" "$reviewing_body"
    log_info "status comment reused (${STATUS_COMMENT_ID})"
  else
    STATUS_COMMENT_ID="$(post_status_comment "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" "$reviewing_body")"
    if [[ -n "$STATUS_COMMENT_ID" ]]; then
      log_info "status comment posted (${STATUS_COMMENT_ID})"
    else
      log_info "status comment unavailable (non-fatal)"
    fi
  fi

  # Point the check's Details link at the status comment rather than duplicate its content.
  check_details_url=""
  [[ -n "$STATUS_COMMENT_ID" ]] && check_details_url="${PR_URL}#issuecomment-${STATUS_COMMENT_ID}"
  CHECK_RUN_ID="$(start_check_run "$BASE_OWNER" "$BASE_REPO" "$HEAD_OID" "$check_details_url")"
  if [[ -n "$CHECK_RUN_ID" ]]; then
    log_info "check run started (${CHECK_RUN_ID})"
  else
    log_info "check run unavailable (non-fatal)"
  fi
fi

# Wall-clock backstop (#76) for each agent call, separate from the PR watchdog.
REVIEW_AGENT_TIMEOUT="${REVIEW_AGENT_TIMEOUT:-600}"

# Export this setting so slot acquisition in background workers sees .env overrides.
CLAUDE_SLOT_POOL_SIZE="$(resolve_tunable CLAUDE_SLOT_POOL_SIZE "$SCRIPT_DIR/../.env")"
[[ -n "$CLAUDE_SLOT_POOL_SIZE" ]] && export CLAUDE_SLOT_POOL_SIZE

# Log the pinned default so model drift outside the Code Finder council is visible.
log_info "model: ${REVIEW_MODEL}"
REVIEW_EFFORT="$(resolve_review_effort "$SCRIPT_DIR/../.env")"
log_info "effort: ${REVIEW_EFFORT}"

role_count="${#LENS_LABELS[@]}"
roles_list="$(printf '%s, ' "${LENS_LABELS[@]}")"
log_step "review: running roles ${roles_list%, }"
code_council="$(resolve_code_finder_council "$SCRIPT_DIR/../.env" "$CODE_FINDER_MODELS" "$REVIEW_HARNESS" "$REVIEW_MODEL")"
code_member_count=0
merge_harness="$REVIEW_HARNESS"
role_args=()
for role_i in "${!LENS_LABELS[@]}"; do
  role_label="${LENS_LABELS[$role_i]}"
  role_dir="$SCRATCH"
  [[ "$role_label" != intent ]] || role_dir="$INTENT_DIR"
  role_prompt="$role_dir/.pr-review-role-prompt-$role_label.txt"
  role_raw="${LENS_RAW_FILES[$role_i]}"
  print_role_task "$role_label" "$NUMBERED_BASENAME" "$INTENT_FILE" "$GUIDANCE_BASENAME" >"$role_prompt"
  if [[ "$role_label" != code ]]; then
    role_args+=("$role_label" "$role_prompt" "$role_raw" "review-agent-$role_label" "$REVIEW_HARNESS" "$REVIEW_MODEL")
    continue
  fi
  member=0
  while IFS=: read -r member_harness member_model; do
    member=$((member + 1))
    code_member_count="$member"
    phase=code
    member_raw="$role_raw"
    if ((member > 1)); then
      phase="code-$member"
      member_raw="${role_raw%/*}/.pr-review-raw-$phase.txt"
      LENS_RAW_FILES+=("$member_raw")
    fi
    if [[ "$member_harness" != "$REVIEW_HARNESS" ]]; then
      case "$member_harness" in
        claude) require_claude_version ;;
        codex) require_real_codex ;;
        agy)
          command -v agy >/dev/null 2>&1 || {
            log_err "Code Finder council requires 'agy' on PATH"; exit 1
          }
          ;;
      esac
    fi
    [[ "$member_harness" == claude ]] || merge_harness="$member_harness"
    log_info "Code Finder ($phase): $member_harness:$member_model"
    role_args+=("$phase" "$role_prompt" "$member_raw" review-agent-code "$member_harness" "$member_model")
  done <<<"$code_council"
done
role_count="${#LENS_RAW_FILES[@]}"
review_rc=0
(
  cd "$SCRATCH" || exit 1
  run_role_agents "$REVIEW_AGENT_TIMEOUT" "${role_args[@]}"
) || review_rc=$?

# Preserve only accounting sidecars from the Intent finder in the clone.
if [[ -n "$INTENT_DIR" ]]; then
  for artifact in "${LENS_RAW_FILES[1]}.cost" "${LENS_RAW_FILES[1]}.tokens"; do
    [[ ! -f "$artifact" ]] || mv "$artifact" "$SCRATCH/"
  done
fi
role_i=0
while [[ "$role_i" -lt "$role_count" ]]; do
  # A failed agent may leave no payload; the merge tolerates an empty file, not a missing path.
  [[ -e "${LENS_RAW_FILES[$role_i]}" ]] || : >"${LENS_RAW_FILES[$role_i]}"
  role_i=$((role_i + 1))
done

# Confidence gate threshold: export it so the Python merge sees the .env value.
CONFIDENCE_THRESHOLD="$(resolve_tunable CONFIDENCE_THRESHOLD "$SCRIPT_DIR/../.env")"
[[ -n "$CONFIDENCE_THRESHOLD" ]] && export CONFIDENCE_THRESHOLD

MAX_FINDINGS="$(resolve_tunable MAX_FINDINGS "$SCRIPT_DIR/../.env")"
[[ -n "$MAX_FINDINGS" ]] && export MAX_FINDINGS

log_step "merging role findings"
# Keep duplicate candidates together so the Verifier can judge them before styling.
# Carry quota pauses into the status comment so authors see the actual resume time.
merge_rc=0
merge_args=("${LENS_RAW_FILES[@]}")
if ((code_member_count > 1)) && [[ "${SKIP_EDITOR:-0}" -ne 1 ]]; then
  merge_args+=(--defer-cap)
fi
merge_role_payloads "$merge_harness" "$AUTHOR_FILE" "$EXTRACT_ERR" \
  "${merge_args[@]}" || merge_rc=$?
if [[ "$review_rc" -eq "$TIMEOUT_EXIT" && "$MERGE_CATEGORY" != session-limit ]]; then
  log_failure review-timeout "$PR_URL" "$HEAD_OID" "review roles exceeded ${REVIEW_AGENT_TIMEOUT}s"
  exit 1
fi
if [[ "$merge_rc" -ne 0 ]]; then
  log_failure "$MERGE_CATEGORY" "$PR_URL" "$HEAD_OID" "merge_findings.py exited non-zero"
  exit 1
fi
if [[ "$review_rc" -ne 0 ]]; then
  log_failure "$FAIL_REVIEW_AGENT" "$PR_URL" "$HEAD_OID" "review roles exited ${review_rc}"
  exit 1
fi
log_degradation_warnings "$EXTRACT_ERR"
# Expose truncation in the review summary: a successful merge doesn't print its stderr as an error.
TRUNCATED_COUNT="$(extract_truncated_count "$EXTRACT_ERR")"

# Keep the PR description isolated to Intent verification. Still apply the
# voice gate when verification is bypassed.
EDIT_ARGS=(--author "$AUTHOR_FILE" --truncated-count "$TRUNCATED_COUNT")
if ((code_member_count > 1)) && [[ "${SKIP_EDITOR:-0}" -ne 1 ]]; then
  EDIT_ARGS+=(--cap-findings)
fi
if [[ "${SKIP_EDITOR:-0}" -ne 1 && "$(jq '.comments | length' "$AUTHOR_FILE")" -gt 0 ]]; then
  if [[ -z "$INTENT_DIR" ]]; then
    INTENT_DIR="$(mktemp -d /tmp/pr-review-intent.XXXXXX)"
  fi
  VERIFIER_BATCHES_FILE="$INTENT_DIR/.pr-review-verifier-batches.tsv"
  verifier_prompt_args=(
    --author "$AUTHOR_FILE"
    --diff "$SCRATCH/$NUMBERED_BASENAME"
    --out-dir "$INTENT_DIR"
    --prefix ".pr-review-verifier-prompt"
  )
  if [[ -s "$INTENT_FILE" ]]; then
    verifier_prompt_args+=(--intent "$INTENT_FILE")
  fi
  python3 "$SCRIPT_DIR/verifier_prompt.py" "${verifier_prompt_args[@]}" >"$VERIFIER_BATCHES_FILE"
  EDITOR_AGENT_TIMEOUT="${EDITOR_AGENT_TIMEOUT:-600}"
  batch_idx=0
  while IFS=$'\t' read -r batch_finder batch_prompt; do
    [[ -n "$batch_prompt" ]] || continue
    batch_raw="$INTENT_DIR/.pr-review-edit-raw-${batch_idx}.txt"
    log_step "verifier (${batch_finder}): running"
    edit_rc=0
    (
      slot="$(acquire_claude_slot editor)"
      cd "$SCRATCH"
      rc=0
      run_agent read-only "$EDITOR_AGENT_TIMEOUT" "$batch_prompt" "$batch_raw" \
        editor review-agent-editor ||
        rc=$?
      release_claude_slot "$slot"
      exit "$rc"
    ) || edit_rc=$?
    for artifact in "${batch_raw}.cost" "${batch_raw}.tokens"; do
      [[ ! -f "$artifact" ]] || mv "$artifact" "$SCRATCH/"
    done
    if [[ "$edit_rc" -eq "$TIMEOUT_EXIT" ]]; then
      log_failure "$FAIL_EDIT_TIMEOUT" "$PR_URL" "$HEAD_OID" "verifier (${batch_finder}) exceeded ${EDITOR_AGENT_TIMEOUT}s"
      exit 1
    fi
    if [[ ! -s "$batch_raw" ]]; then
      log_failure "$FAIL_EDIT_EMPTY" "$PR_URL" "$HEAD_OID" "verifier (${batch_finder}) produced no output"
      exit 1
    fi
    if [[ "$edit_rc" -ne 0 ]]; then
      log_failure "$FAIL_EDIT_AGENT" "$PR_URL" "$HEAD_OID" "verifier (${batch_finder}) exited ${edit_rc}"
      exit 1
    fi
    EDIT_ARGS+=(--edits "$batch_raw")
    batch_idx=$((batch_idx + 1))
  done <"$VERIFIER_BATCHES_FILE"
fi

log_step "applying edits"
if ! python3 "$SCRIPT_DIR/apply_edits.py" "${EDIT_ARGS[@]}" >"$PAYLOAD_FILE" 2>"$EDIT_ERR"; then
  cat "$EDIT_ERR" >&2
  log_failure "$(extract_category "$EDIT_ERR")" "$PR_URL" "$HEAD_OID" "apply_edits.py exited non-zero"
  exit 1
fi
# apply_edits.py exits zero when it downgrades a cosmetic voice miss to a warning,
# so the failure path above never sees it. Forward $EDIT_ERR here too, before
# cleanup() removes $SCRATCH, so a warn-and-post run still names the missed rule
# in the daemon log (the same forwarding the extract step gets at its own gate).
log_degradation_warnings "$EDIT_ERR"

log_step "anchoring findings"
python3 "$SCRIPT_DIR/anchor_findings.py" split \
  "$PAYLOAD_FILE" "$DIFF_FILE" \
  --anchored "$ANCHORED_FILE" \
  --file-level "$FILE_LEVEL_FILE" \
  --unanchored "$UNANCHORED_FILE" \
  >"$ANCHOR_OUT"
DROPPED_COMBO="$(grep -m1 '^dropped_forbidden_combo=' "$ANCHOR_OUT" | cut -d= -f2 || true)"
DROPPED_COMBO="${DROPPED_COMBO:-0}"

jq -r '.summary' "$PAYLOAD_FILE" >"$SUMMARY_FILE"

# Avoid an empty review object on zero new findings; resolution can still change the status.
anchored_count="$(jq 'length' "$ANCHORED_FILE")"
file_level_count="$(jq 'length' "$FILE_LEVEL_FILE")"
unanchored_count="$(jq 'length' "$UNANCHORED_FILE")"
new_findings_total=$((anchored_count + file_level_count + unanchored_count))
# Keep advisory findings separate from resolvable threads in the status index.
threaded_count=$((anchored_count + file_level_count))
advisory_count=$unanchored_count
# Distinguish a quote that failed to match from a region-level finding with no quote.
if [[ "$file_level_count" -gt 0 ]]; then
  quote_miss="$(grep -m1 '^file_level_quote_miss=' "$ANCHOR_OUT" | cut -d= -f2 || true)"
  quote_miss="${quote_miss:-0}"
  log_info "file-level: ${file_level_count} finding(s), ${quote_miss} from a quote that matched no diff line"
fi

review_url=""
if [[ "$new_findings_total" -gt 0 && $DRY_RUN -eq 1 ]]; then
  # Dry-run posts nothing; it reports where the findings that would post live in
  # the preserved scratch for the eval harness to read (contract defined at
  # emit_dryrun_contract in lib-review-payload.sh). Cost is covered separately by
  # log_total_review_cost below. Safe on stdout: the daemon never runs dry-run.
  log_info "dry-run: ${new_findings_total} finding(s), posting nothing (per-PR clone kept)"
  emit_dryrun_contract "$new_findings_total"
elif [[ "$new_findings_total" -gt 0 ]]; then
  post_args=(
    --owner "$BASE_OWNER"
    --repo "$BASE_REPO"
    --number "$PR_NUMBER"
    --head-sha "$HEAD_OID"
    --head-repo-url "$HEAD_REPO_URL"
    --summary-file "$SUMMARY_FILE"
    --anchored "$ANCHORED_FILE"
    --file-level "$FILE_LEVEL_FILE"
    --unanchored "$UNANCHORED_FILE"
    --dropped-combo "$DROPPED_COMBO"
  )
  log_step "submitting review"
  post_args+=(--app-id "$APP_ID" --installation-id "$PRA_INSTALLATION_ID" --app-slug "$PRA_BOT_LOGIN_GQL")
  if ! bash "$SCRIPT_DIR/create-review.sh" "${post_args[@]}" >"$POST_OUT" 2>"$POST_ERR"; then
    cat "$POST_ERR" >&2
    category="$(extract_category "$POST_ERR")"
    log_failure "$category" "$PR_URL" "$HEAD_OID" "review POST failed"
    exit 1
  fi
  # Report the landed review by id instead of dumping the raw JSON. A parse miss
  # (unexpected shape) degrades to no id, never an error — the review did land.
  review_id="$(jq -r '.id // empty' "$POST_OUT" 2>/dev/null || true)"
  review_url="$(jq -r '.html_url // empty' "$POST_OUT" 2>/dev/null || true)"
  log_ok "submitted review${review_id:+ #$review_id}"
  # Surface file-level POST failures even on success: the finding fell back
  # to the body and the rest of stderr isn't shown.
  file_level_failed="$(extract_file_level_failed "$POST_ERR")"
  if [[ "$file_level_failed" -gt 0 ]]; then
    threaded_count=$((threaded_count - file_level_failed))
    advisory_count=$((advisory_count + file_level_failed))
    log_info "${file_level_failed} file-level comment(s) failed to post; rendered in the review body"
    cat "$POST_ERR" >&2
  fi
elif [[ $DRY_RUN -eq 1 ]]; then
  # Zero findings under dry-run is a real result the harness must record (a recall
  # miss, not a failure), so it reports the same contract with a zero count. The
  # payload still exists (summary plus an empty comments array).
  log_info "dry-run: no findings at $HEAD_OID, posting nothing (per-PR clone kept)"
  emit_dryrun_contract 0
else
  log_info "no new findings at $HEAD_OID; skipping review object (ADR 0020)"
fi

# Best-effort writes below must not turn a successful review into a failure.
STATUS_DONE=1

# Resolve threads before rendering terminal status so the index reflects this tick's resolutions.
if [[ -n "$LAST_SHA" && $DRY_RUN -eq 0 ]]; then
  log_step "commit-driven resolution"
  resolution || log_info "resolution skipped (non-fatal)"
fi

# Use counts from this tick's pipeline state rather than diff rendered comments.
delta_args=()
if [[ -n "$LAST_SHA" && $DRY_RUN -eq 0 ]]; then
  push_fixed="$(jq 'length' "$SCRATCH/.pr-review-stamps.json" 2>/dev/null || printf 0)"
  delta_args=(--new "$threaded_count" --fixed "$push_fixed")
fi

# Read fresh threads so status includes this tick's posts and resolves. A fetch
# or render failure may omit the index but must not undo a landed review.
if [[ $DRY_RUN -eq 0 ]]; then
  log_step "rendering status index"
  index_threads_file="$SCRATCH/.pr-review-index-threads.json"
  index_block=""
  # An advisory finding cannot block: without a thread, the author cannot resolve it.
  open_findings=0
  if fetch_open_review_threads "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" >"$index_threads_file"; then
    index_block="$(python3 "$SCRIPT_DIR/findings_index.py" \
      --threads "$index_threads_file" --operator "$PRA_BOT_LOGIN_GQL" \
      --advisory "$advisory_count" --review-url "$review_url" \
      --summary-file "$SUMMARY_FILE" \
      ${delta_args[@]+"${delta_args[@]}"} 2>/dev/null || true)"
    open_findings="$(count_open_findings "$index_threads_file" "$PRA_BOT_LOGIN_GQL")"
  else
    log_info "thread fetch for status index failed (non-fatal)"
    # A failed fetch leaves only this tick's counts, which can miss an older open
    # thread. The next reviewed SHA recomputes the verdict from a fresh fetch.
    open_findings=$threaded_count
  fi
  status_trail_block="$(printf '%s' "$STATUS_TRAIL_PRIOR" |
    python3 "$SCRIPT_DIR/status_trail.py" \
      --add-sha "${HEAD_OID:0:7}" --add-time "$(date -u +'%Y-%m-%d %H:%M UTC')" \
      2>/dev/null || true)"
  review_state="$(review_state_for_open_threads "${open_findings:-0}")"
  reviewed_body="$(render_status_comment \
    "$(render_status_headline "$PRA_BOT_LOGIN_GQL" "$review_state" \
      "$(status_sha_link "$HEAD_REPO_URL" "$HEAD_OID")" "$HEAD_OID")" \
    "$STATUS_SCOPE" "$STATUS_FILE_COUNT" "$STATUS_FILES" "$index_block" "$status_trail_block" \
    "$HEAD_OID")"
  edit_status_comment "$BASE_OWNER" "$BASE_REPO" "$STATUS_COMMENT_ID" "$reviewed_body"

  # Use the same verdict for both surfaces so status and the check cannot disagree.
  conclude_review_check "$BASE_OWNER" "$BASE_REPO" "$CHECK_RUN_ID" "$review_state" || true
  CHECK_RUN_CONCLUDED=1
fi

log_total_review_cost
log_step "done"
