# shellcheck shell=bash
# shellcheck disable=SC2034,SC2153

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
ui_event phase-end --name preflight --code 0
ui_event phase-start --name metadata --message "Reading PR metadata and checking the review lock"

meta="$(derive_pr_metadata "$PR_URL")" || exit 1
HEAD_REPO_OWNER="$(jq -r '.headRepositoryOwner.login' <<<"$meta")"
HEAD_REPO_NAME="$(jq -r '.headRepository.name' <<<"$meta")"
HEAD_REF="$(jq -r '.headRefName' <<<"$meta")"
HEAD_OID="$(jq -r '.headRefOid' <<<"$meta")"
BASE_REF="$(jq -r '.baseRefName // empty' <<<"$meta")"
BASE_OID="$(jq -r '.baseRefOid // empty' <<<"$meta")"
HEAD_REPO="${HEAD_REPO_OWNER}/${HEAD_REPO_NAME}"
HEAD_REPO_URL="https://github.com/${HEAD_REPO}"
log_info "head: ${HEAD_REPO}@${HEAD_REF} (${HEAD_OID:0:12})"

# Use the pinned SHA for anchoring, but the live ref for fetching the PR head.
if [[ -n "$AT_SHA" ]]; then
  HEAD_OID="$AT_SHA"
  log_info "pinned to ${AT_SHA:0:12} (--at-sha, dry-run)"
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

ui_event phase-end --name metadata --code 0
ui_event phase-start --name clone --message "Cloning the PR repository"
SCRATCH="$(make_clone_dir pr-review-agent)"
if [[ $KEEP_SCRATCH -eq 1 ]]; then
  log_info "per-PR clone (kept): $SCRATCH"
else
  log_info "per-PR clone: $SCRATCH"
fi

arm_git_stall_timeout
run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
  gh repo clone "$HEAD_REPO" "$SCRATCH" -- --quiet --depth=1 --no-tags
ui_event phase-end --name clone --code 0
ui_event phase-start --name checkout --message "Fetching and checking out the PR commit"
(
  # shellcheck disable=SC2164  # The entry point sets errexit before sourcing this stage.
  cd "$SCRATCH"
  # The PR ref survives a deleted or renamed head branch.
  git fetch --quiet --depth=1 origin "refs/pull/${PR_NUMBER}/head"
  # Fetch a pinned SHA separately: the depth-one PR head fetch doesn't include it.
  [[ -n "$AT_SHA" ]] && git fetch --quiet --depth=1 origin "$AT_SHA"
  git checkout --quiet --detach "$HEAD_OID"
)
clear_reserved_names "$SCRATCH"
ui_event phase-end --name checkout --code 0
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
  # The shallow clone has no merge base; GitHub computes it for same-repo pinned reviews.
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
ui_event phase-end --name diff --code 0
