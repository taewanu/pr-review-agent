# shellcheck shell=bash
# shellcheck disable=SC2034,SC2153

app_auth_bootstrap "$BASE_OWNER" "$BASE_REPO" "$APP_ID" "$SCRIPT_DIR/../.env" || exit 1
APP_ID="$PRA_APP_ID"
stage_timer_end preflight
ui_event phase-end --name preflight --code 0
stage_timer_start metadata
ui_event phase-start --name metadata --message "Reading PR metadata and checking the review lock"

REPLAY_MODE=""
if [[ -n "$AT_SHA" ]]; then
  HEAD_OID="$AT_SHA"
  HEAD_REPO="${BASE_OWNER}/${BASE_REPO}"
  if [[ -n "$REPLAY_SNAPSHOT" ]]; then
    REPLAY_MODE=frozen-intent
    review_meta="$(python3 "$SCRIPT_DIR/replay_inputs.py" snapshot "$REPLAY_SNAPSHOT" \
      "$HEAD_REPO" "$PR_NUMBER" "$HEAD_OID")" || exit 1
    BASE_OID="$(jq -r '.base_sha' <<<"$review_meta")"
  else
    REPLAY_MODE=code-only
    review_meta='{}'
    BASE_OID="$REPLAY_BASE"
    log_info "code-only replay: omitted PR title, description, commit messages and linked issues (no frozen snapshot)"
  fi
  BASE_REF="$BASE_OID"
  log_info "historical replay: ${REPLAY_MODE}, ${BASE_OID}..${HEAD_OID} (dry-run)"
else
  live_meta="$(derive_pr_metadata "$PR_URL")" || exit 1
  HEAD_REPO_OWNER="$(jq -r '.headRepositoryOwner.login' <<<"$live_meta")"
  HEAD_REPO_NAME="$(jq -r '.headRepository.name' <<<"$live_meta")"
  HEAD_REPO="${HEAD_REPO_OWNER}/${HEAD_REPO_NAME}"
  HEAD_REF="$(jq -r '.headRefName' <<<"$live_meta")"
  HEAD_OID="$(jq -r '.headRefOid' <<<"$live_meta")"
  BASE_REF="$(jq -r '.baseRefName // empty' <<<"$live_meta")"
  BASE_OID="$(jq -r '.baseRefOid // empty' <<<"$live_meta")"
  review_meta="$(jq -c '{title, body, commits, closingIssuesReferences}' <<<"$live_meta")"
  log_info "head: ${HEAD_REPO}@${HEAD_REF} (${HEAD_OID:0:12})"
fi
HEAD_REPO_URL="https://github.com/${HEAD_REPO}"

check_workflow_head() {
  if [[ "$WORKFLOW_HEAD" != "$1" ]]; then
    log_err "workflow stopped because the PR head differs from the requested SHA"
    exit 1
  fi
}
if [[ -n "${PRA_BOUNDED_REVIEW:-}" && "$DRY_RUN" == 0 ]]; then
  if [[ ! "$HEAD_OID" =~ $FULL_SHA ]]; then
    log_err "bounded live review requires a full PR head SHA"
    exit 1
  fi
  WORKFLOW_HEAD="${WORKFLOW_HEAD:-$HEAD_OID}"
fi
if [[ -n "${WORKFLOW_HEAD:-}" ]]; then
  check_workflow_head "$HEAD_OID"
fi

# A concurrently dispatched review can set the quota pause after polling starts.
if PAUSE_DEADLINE="$(session_pause_active --read-only)"; then
  log_info "session limit pause active until $(format_clock_time "$PAUSE_DEADLINE"), skipping review"
  exit 1
fi

# Lock before creating scratch or mutating GitHub. Cleanup owns the lock once acquired.
if ! LOCK_FILE="$(acquire_pr_lock "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER")"; then
  log_info "review already in progress for ${BASE_OWNER}/${BASE_REPO}#${PR_NUMBER}, skipping"
  exit 0
fi
trap 'on_exit $?' EXIT
# Trap signals so EXIT can conclude the check before watchdog escalation.
trap 'exit 143' TERM
trap 'exit 130' INT

# Manual reviews bypass poll dedup; failed discovery is not evidence of a completed review.
if [[ $DRY_RUN -eq 0 ]] &&
  existing_sha="$(discover_sentinel_sha "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" "$PRA_BOT_LOGIN_REST")" &&
  [[ "$existing_sha" == "$HEAD_OID" ]]; then
  log_info "already reviewed ${HEAD_OID:0:12}, skipping"
  exit 0
fi

stage_timer_end metadata
ui_event phase-end --name metadata --code 0
SCRATCH="$(make_clone_dir pr-review-agent)"
stage_timer_start checkout
if [[ $KEEP_SCRATCH -eq 1 ]]; then
  log_info "per-PR clone (kept): $SCRATCH"
else
  log_info "per-PR clone: $SCRATCH"
fi

checkout_pr_head "$SCRATCH" "${BASE_OWNER}/${BASE_REPO}" "$PR_NUMBER" "$HEAD_OID" "$REPLAY_MODE"
clear_reserved_names "$SCRATCH"
stage_timer_end checkout
flush_stage_timings "$SCRATCH/.pr-review-timings.jsonl"
stage_timer_start diff
ui_event phase-start --name diff --message "Fetching the PR diff"

# Use reserved basenames so prompts work even with spaces in TMPDIR.
DIFF_BASENAME=".pr-review-diff.txt"
DIFF_FILE="$SCRATCH/$DIFF_BASENAME"
NUMBERED_BASENAME=".pr-review-diff-numbered.txt"
NUMBERED_FILE="$SCRATCH/$NUMBERED_BASENAME"
# Keep Code and Security Finder output outside the clone so peers and the
# Verifier can't read transcripts, model metadata, or raw findings via tools.
CODE_DIR="$(mktemp -d /tmp/pr-review-code.XXXXXX)"
RAW_FILE="$CODE_DIR/.pr-review-raw.txt"

build_intent_file() {
  local n repo issue issue_json
  {
    printf '# What this change says it does\n\n'
    printf '## PR title\n\n%s\n\n' "$(jq -r '.title // ""' <<<"$review_meta")"
    printf '## PR description\n\n'
    jq -r 'if (.body // "") == "" then "(empty)" else .body end' <<<"$review_meta"
    printf '\n## Commit messages\n\n'
    jq -r 'if ((.commits // []) | length) == 0 then "(unavailable)" else
      .commits[] | "- `\(.oid[0:7])` \(.messageHeadline)"
        + (if (.messageBody // "") != "" then "\n\n  " + (.messageBody | gsub("\n"; "\n  ")) else "" end)
      end' <<<"$review_meta"
    printf '\n'
  } >"$INTENT_FILE"

  while IFS= read -r issue; do
    n="$(jq -r '.number' <<<"$issue")"
    repo="$(jq -r '.repository.owner.login + "/" + .repository.name' <<<"$issue")"
    if [[ "${REPLAY_MODE:-}" == frozen-intent ]]; then
      issue_json="$issue"
    elif ! issue_json="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" --timeout "${GH_API_CALL_TIMEOUT:-90}" \
      gh issue view "$n" --repo "$repo" --json title,body 2>/dev/null)"; then
      printf '\n## Linked issue %s#%s\n\n(unreadable: private, deleted, or the fetch failed)\n' \
        "$repo" "$n" >>"$INTENT_FILE"
      log_info "intent: ${repo}#${n} unreadable, continuing without it"
      continue
    fi
    {
      printf '\n## Linked issue %s#%s: ' "$repo" "$n"
      jq -r '.title // ""' <<<"$issue_json"
      printf '\n'
      jq -r 'if (.body // "") == "" then "(empty)" else .body end' \
        <<<"$issue_json"
      printf '\n'
    } >>"$INTENT_FILE"
  done < <(jq -c '.closingIssuesReferences[]?' <<<"$review_meta")
}

PAYLOAD_FILE="$SCRATCH/.pr-review-payload.json"
FINDINGS_FILE="$SCRATCH/.pr-review-findings.json"
ANCHORED_FILE="$SCRATCH/.pr-review-anchored.json"
FILE_LEVEL_FILE="$SCRATCH/.pr-review-file-level.json"
UNANCHORED_FILE="$SCRATCH/.pr-review-unanchored.json"
SUMMARY_FILE="$SCRATCH/.pr-review-summary.txt"
EXTRACT_ERR="$SCRATCH/.pr-review-extract.err"
EDIT_ERR="$SCRATCH/.pr-review-edit.err"
ANCHOR_OUT="$SCRATCH/.pr-review-anchor.out"
POST_ERR="$SCRATCH/.pr-review-post.err"
POST_OUT="$SCRATCH/.pr-review-post.out"

log_step "fetching diff"
# Incremental scope requires verified ancestry; a rebase can hide or introduce changes.
diff_scoped=0
if [[ -n "$AT_SHA" ]]; then
  if [[ "$REPLAY_MODE" == code-only ]] && ! fetch_pr_ref "$SCRATCH" "$BASE_OID"; then
    log_failure "$FAIL_DIFF_FETCH_FAILED" "$PR_URL" "$HEAD_OID" "historical replay incomplete: pinned base unavailable"
    exit 1
  fi
  if [[ "$(git -C "$SCRATCH" cat-file -t "$BASE_OID" 2>/dev/null)" != commit ||
    "$(git -C "$SCRATCH" cat-file -t "$HEAD_OID" 2>/dev/null)" != commit ]] ||
    ! git -C "$SCRATCH" diff --patch --no-color --no-ext-diff --no-textconv \
      --src-prefix=a/ --dst-prefix=b/ "$BASE_OID" "$HEAD_OID" -- >"$DIFF_FILE"; then
    log_failure "$FAIL_DIFF_FETCH_FAILED" "$PR_URL" "$HEAD_OID" \
      "historical replay incomplete: cannot diff the pinned commits"
    exit 1
  fi
  if [[ "$REPLAY_MODE" == frozen-intent ]]; then
    replay_commits="$(python3 "$SCRIPT_DIR/replay_inputs.py" commits "$SCRATCH" "$BASE_OID" "$HEAD_OID")" || exit 1
    review_meta="$(jq -c --slurpfile commits <(printf '%s\n' "$replay_commits") \
      '. + {commits:$commits[0]}' <<<"$review_meta")"
  fi
elif [[ -n "$LAST_SHA" ]]; then
  if is_fast_forward "$HEAD_REPO" "$LAST_SHA" "$HEAD_OID"; then
    if fetch_pr_ref "$SCRATCH" "$LAST_SHA" 2>/dev/null; then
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
stage_timer_end diff
ui_event phase-end --name diff --code 0
