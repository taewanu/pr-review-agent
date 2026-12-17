# shellcheck shell=bash

# Rotate the themed footer by head SHA for stable wording within a review and
# variety across re-reviews without an extra read on the post path.
render_review_footer() {
  local slug="$1" head_sha="$2" link idx
  [[ -n "$slug" ]] || slug="pr-review-agent"
  link="https://github.com/apps/${slug}"
  if [[ "$slug" != "youshallnotmerge" ]]; then
    printf '\n\n---\n\n🤖 _Automated review by [%s](%s)._' "$slug" "$link"
    return 0
  fi
  local pool=(
    "You shall not merge until every thread is resolved."
    "A wizard reviews precisely when it means to."
    "One does not simply merge into main."
    "Even the smallest diff can change the course of the codebase."
    "Not all those who refactor are lost."
    "Keep it secret, keep it safe: the token, never the diff."
    "Fly, you fools. The tests are red."
    "All we have to decide is what to do with the diff given us."
    "Speak friend, and merge."
    "Even the wise cannot see all ends of this diff."
    "The board is set, the threads are moving."
    "A red build is a warning, not a defeat."
    "The diff passes to the maintainer now."
    "Many that merge deserve review; some that fail deserve a second look."
    "You cannot pass without a green build."
    "I have no memory of this file."
    "There is some good in this codebase, and it is worth reviewing."
    "Not all tears are an evil, and not all failures are red."
    "That still only counts as one commit."
    "Merge in haste, repent at leisure."
    "The way is shut until every thread is resolved."
    "Little by little, one refactors the journey."
  )
  idx=0
  # Hex-prefix arithmetic; the guard keeps a non-hex or short sha at index 0.
  [[ "$head_sha" =~ ^[0-9a-fA-F]{8} ]] && idx=$((16#${head_sha:0:8} % ${#pool[@]}))
  printf '\n\n---\n\n🧙 _%s_ · [%s](%s)' "${pool[$idx]}" "$slug" "$link"
}

# This marker identifies the status comment to edit, not the SHA used for dedup.
STATUS_COMMENT_MARKER='<!-- pr-review-agent:status -->'

# Link to the head repository for fork PRs; use the full SHA in the URL to avoid ambiguity.
status_sha_link() {
  local repo_url="$1" head_oid="$2"
  # printf format is literal markdown; the values fill the %s (not shell expansion).
  # shellcheck disable=SC2016
  printf '[`%s`](%s/commit/%s)' "${head_oid:0:7}" "$repo_url" "$head_oid"
}

# GitHub compare links require three dots even though the re-review diff is
# last..HEAD. Use the head repository for forks; the base branch is context
# for re-reviews, not the left endpoint.
status_scope_link() {
  local repo_url="$1" last_sha="$2" head_oid="$3" base_ref="$4"
  # printf formats below are literal markdown; values fill the %s, no shell expansion.
  if [[ -z "$last_sha" ]]; then
    if [[ -n "$base_ref" ]]; then
      # shellcheck disable=SC2016
      printf 'files changed between the PR base (`%s`) and `%s`' "$base_ref" "${head_oid:0:7}"
    else
      printf 'files changed in the PR'
    fi
  else
    # shellcheck disable=SC2016
    printf 'files changed [between `%s` and `%s`](%s/compare/%s...%s)' \
      "${last_sha:0:7}" "${head_oid:0:7}" "$repo_url" "$last_sha" "$head_oid"
    # shellcheck disable=SC2016
    [[ -n "$base_ref" ]] && printf ' (base: `%s`)' "$base_ref"
  fi
}

# Keep the count in the index, not the verdict line. Key the emoji to HEAD
# so it doesn't change across in-place status edits for the same commit.
render_status_headline() {
  local slug="$1" state="$2" sha_link="$3" head_sha="${4:-}" idx=0
  if [[ "$slug" != "youshallnotmerge" ]]; then
    case "$state" in
      reviewing) printf '👀 Reviewing %s…' "$sha_link" ;;
      *) printf '✅ Reviewed %s' "$sha_link" ;;
    esac
    return 0
  fi
  [[ "$head_sha" =~ ^[0-9a-fA-F]{7} ]] && idx=$((16#${head_sha:0:7} % 2))
  case "$state" in
    reviewing)
      local prog=(🔮 🧙)
      printf '%s Reviewing %s…' "${prog[$idx]}" "$sha_link"
      ;;
    pass)
      local ok=(🪄 ✨)
      printf '%s %s: you shall pass' "${ok[$idx]}" "$sha_link"
      ;;
    block)
      local no=(🛑 🔥)
      printf '%s %s: you shall not pass' "${no[$idx]}" "$sha_link"
      ;;
  esac
}

# Keep the findings index a pointer view so it doesn't duplicate review text.
# Embed the SHA sentinel only after completion, including zero-finding reviews:
# if a working or failed status carries it, the next tick may skip an unfinished review.
render_status_comment() {
  local head_line="$1" scope_label="$2" file_count="$3" files="$4" index_block="${5:-}" trail_block="${6:-}"
  local sentinel_sha="${7:-}"
  local noun="files"
  [[ "$file_count" == "1" ]] && noun="file"
  local bullets
  # sed script is literal (drop blank lines, wrap each path in `- ` … ``); the
  # `$` is sed's end-of-line, not a shell expansion.
  # shellcheck disable=SC2016
  bullets="$(printf '%s\n' "$files" | sed '/^[[:space:]]*$/d; s/^/- `/; s/$/`/')"
  local body="$head_line"$'\n\n'"_Scope: ${scope_label}_"
  [[ -n "$index_block" ]] && body+=$'\n\n'"$index_block"
  body+=$'\n\n'"<details><summary>${file_count} ${noun}</summary>"$'\n\n'"${bullets}"$'\n\n</details>'
  # Trail sits below the file list: scope and index stay the eye's first stop
  # (current state), the trail reads as an appendix (history).
  [[ -n "$trail_block" ]] && body+=$'\n\n'"$trail_block"
  [[ -n "$sentinel_sha" ]] && body+=$'\n\n'"<!-- pr-review-agent:sha:${sentinel_sha} -->"
  body+=$'\n\n'"${STATUS_COMMENT_MARKER}"
  printf '%s\n' "$body"
}

# These fixed strings bypass the agent prose gate; keep them lead-first and
# em-dash-free. Don't surface internal slugs that authors can't act on.
status_failure_reason() {
  local category="$1"
  case "$category" in
    review-timeout | edit-timeout | *-review-timeout)
      # Use a glob so new lens labels map to the same author-facing timeout.
      printf 'The review agent timed out.'
      ;;
    session-limit)
      # The one failure whose cause the author can place: an external quota, not
      # a defect in this PR or in the pipeline, with the retry already scheduled.
      printf 'The review agent ran out of its usage quota, and a retry is scheduled for after the quota resets.'
      ;;
    diff-fetch-timeout)
      printf 'Fetching the PR diff timed out.'
      ;;
    *)
      # Internal agent/pipeline hiccups (empty output, malformed payload, style
      # gate, post error, unknown): the author can't act on them and the next tick
      # retries, so the "will retry next cycle" head-line already says enough.
      # Empty drops the blockquote rather than surface an internal slug.
      printf ''
      ;;
  esac
}

# A fetch failure falls back to a new post; if multiple markers exist, prefer the latest.
find_status_comment() {
  local owner="$1" repo="$2" pr="$3" operator="$4"
  [[ -n "$operator" ]] || return 0
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api "repos/${owner}/${repo}/issues/${pr}/comments" --paginate \
    --jq ".[] | select(.user.login == \"${operator}\") | select(.body | contains(\"${STATUS_COMMENT_MARKER}\")) | .id" \
    2>/dev/null | tail -1 || true
}

# Status posting is best-effort so it cannot abort the review.
post_status_comment() {
  local owner="$1" repo="$2" pr="$3" body="$4"
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api "repos/${owner}/${repo}/issues/${pr}/comments" \
    -f body="$body" --jq '.id' 2>/dev/null || true
}

# Read the existing body to preserve the SHA trail across edits. A fetch miss
# can restart the trail but must not abort the review.
status_comment_body() {
  local owner="$1" repo="$2" comment_id="$3"
  [[ -n "$comment_id" ]] || return 0
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api "repos/${owner}/${repo}/issues/comments/${comment_id}" --jq '.body' 2>/dev/null || true
}

# Retry a status edit before giving up: a successful review's SHA is already
# recorded, so the next tick won't repair a stale Reviewing message. Log an
# exhausted retry, but don't fail a landed review over a cosmetic write.
edit_status_comment() {
  try_edit_status_comment "$@" || true
}

try_edit_status_comment() {
  local owner="$1" repo="$2" comment_id="$3" body="$4"
  local attempt sleep_secs="${STATUS_EDIT_RETRY_SLEEP_SECONDS:-2}"
  [[ -n "$comment_id" ]] || return 0
  for attempt in 1 2 3; do
    run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
      gh api -X PATCH "repos/${owner}/${repo}/issues/comments/${comment_id}" \
      -f body="$body" >/dev/null 2>&1 && return 0
    [[ "$attempt" -lt 3 ]] && sleep "$sleep_secs"
  done
  log_info "status comment edit failed after 3 attempts (comment ${comment_id})"
  return 1
}

# Keep review detail in the status comment so the checks row stays scannable.

# The name the checks row shows, and the string an operator types into branch
# protection to require the review. Fixed rather than derived from the App slug,
# which varies per fork: a required-check rule names the string, so deriving it
# would rename the rule out from under the operator.
CHECK_RUN_NAME="review"

# Create the check on the base repo where the App is installed and the PR's
# checks live. A repo without checks: write must still get its review.
start_check_run() {
  local owner="$1" repo="$2" head_sha="$3" details_url="${4:-}"
  local payload
  payload="$(jq -n --arg name "$CHECK_RUN_NAME" --arg sha "$head_sha" --arg url "$details_url" \
    '{name: $name, head_sha: $sha, status: "in_progress"}
     | if $url == "" then . else .details_url = $url end')"
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api -X POST "repos/${owner}/${repo}/check-runs" --input - --jq '.id' \
    <<<"$payload" 2>/dev/null || true
}

# Retry completion because an in-progress required check can hold up a merge.
# Log an exhausted retry for the operator, but don't fail the landed review.
complete_check_run() {
  try_complete_check_run "$@" || true
}

try_complete_check_run() {
  local owner="$1" repo="$2" check_run_id="$3" conclusion="$4" title="$5" summary="$6"
  local attempt sleep_secs="${CHECK_RUN_RETRY_SLEEP_SECONDS:-2}" payload
  [[ -n "$check_run_id" ]] || return 0
  payload="$(jq -n --arg conclusion "$conclusion" --arg title "$title" --arg summary "$summary" \
    '{status: "completed", conclusion: $conclusion, output: {title: $title, summary: $summary}}')"
  for attempt in 1 2 3; do
    run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
      gh api -X PATCH "repos/${owner}/${repo}/check-runs/${check_run_id}" --input - \
      <<<"$payload" >/dev/null 2>&1 && return 0
    [[ "$attempt" -lt 3 ]] && sleep "$sleep_secs"
  done
  log_info "check run ${check_run_id} not concluded after 3 attempts (left in its previous state)"
  return 1
}

conclude_review_check() {
  local title="No findings open on this commit"
  [[ "$4" == "block" ]] && title="Findings open on this commit"
  try_complete_check_run "$1" "$2" "$3" "$(check_conclusion_for_state "$4")" "$title" \
    "The findings index, the review scope, and the reviewed-SHAs trail are in the review status comment."
}

count_open_findings() {
  jq --arg op "$2" \
    '[.[] | select(.root_author == $op and ((.is_resolved // false) | not))] | length' \
    "$1" 2>/dev/null || printf 0
}

# Gate only on open daemon threads: authors can resolve them, unlike findings
# without a thread. Severity orders reading, not merging.
review_state_for_open_threads() {
  if [[ "${1:-0}" -gt 0 ]]; then
    printf 'block'
  else
    printf 'pass'
  fi
}

# check_conclusion_for_state <state>
# Maps the review's verdict, the same block|pass the status head-line renders, to
# a GitHub check-run conclusion. One verdict feeds both surfaces so they cannot
# disagree.
#
# `block` is `failure`, not `neutral`: GitHub treats neutral as a pass, so a
# neutral block would decide the gating question for the operator by making the
# check unusable as a required check. Whether the review holds a merge back is
# branch protection, which is theirs to set; this reports the verdict either way.
# Not `action_required` either, whose call-to-action framing overstates a review
# whose findings may all be nits.
#
# Anything else, including the review that crashed before it had a verdict, is
# `neutral`: no verdict was reached, so the row must state that without gating a
# merge on a daemon-side failure the author cannot act on.
check_conclusion_for_state() {
  case "$1" in
    pass) printf 'success' ;;
    block) printf 'failure' ;;
    *) printf 'neutral' ;;
  esac
}

# Update each verdict surface independently so a stale one can be repaired
# even if the other is current. Take the PR lock without waiting: a review
# in flight recomputes both surfaces itself.
refresh_review_verdict() {
  local lock
  if ! lock="$(acquire_pr_lock "$1" "$2" "$3")"; then
    log_info "review in progress; it sets the verdict from the threads it reads"
    return 0
  fi
  _refresh_review_verdict "$@" || log_info "verdict refresh failed (non-fatal)"
  release_pr_lock "$lock"
  return 0
}

_refresh_review_verdict() {
  local owner="$1" repo="$2" pr="$3" head_sha="$4" head_repo_url="$5"
  local comments status comment_id old_body reviewed_sha threads_file body_file
  local state new_body current_head rc=0
  comments="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api --paginate "repos/${owner}/${repo}/issues/${pr}/comments" 2>/dev/null)" || return 1
  status="$(flatten_pages <<<"$comments" |
    jq -c --arg login "$PRA_BOT_LOGIN_REST" --arg marker "$STATUS_COMMENT_MARKER" \
      '[.[] | select(.user.login == $login and ((.body // "") | contains($marker)))] | last // empty')" ||
    return 1
  if [[ -z "$status" ]]; then
    log_info "no status comment to refresh"
    return 0
  fi
  comment_id="$(jq -r '.id' <<<"$status")"
  old_body="$(jq -r '.body' <<<"$status")"
  # Only a completed review's sentinel can identify the commit whose verdict is shown.
  reviewed_sha="$(grep -oE 'pr-review-agent:sha:[0-9a-f]{40}' <<<"$old_body" | head -1 | cut -d: -f3 || true)"
  if [[ "$reviewed_sha" != "$head_sha" ]]; then
    log_info "status comment shows no completed review of ${head_sha:0:12}; the next review sets the verdict"
    return 0
  fi

  threads_file="$(mktemp -t pr-review-verdict.XXXXXX)"
  body_file="$(mktemp -t pr-review-verdict.XXXXXX)"
  if ! fetch_open_review_threads "$owner" "$repo" "$pr" >"$threads_file"; then
    rm -f "$threads_file" "$body_file"
    return 1
  fi
  state="$(review_state_for_open_threads "$(count_open_findings "$threads_file" "$PRA_BOT_LOGIN_GQL")")"
  printf '%s' "$old_body" >"$body_file"
  new_body="$(python3 "$(dirname "${BASH_SOURCE[0]}")/findings_index.py" \
    --threads "$threads_file" --operator "$PRA_BOT_LOGIN_GQL" --refresh-body "$body_file" \
    --headline "$(render_status_headline "$PRA_BOT_LOGIN_GQL" "$state" \
      "$(status_sha_link "$head_repo_url" "$head_sha")" "$head_sha")")" || rc=$?
  rm -f "$threads_file" "$body_file"
  if [[ "$rc" -eq 3 ]]; then
    log_info "status comment is in a form the refresh does not rewrite; it and the check stay as posted"
    return 0
  fi
  [[ "$rc" -eq 0 && -n "$new_body" ]] || return 1

  # The caller read HEAD before its agent and posting phases, so a push since then
  # would let this write the verdict of a commit that is no longer HEAD.
  if ! current_head="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    --timeout "${GH_API_CALL_TIMEOUT:-90}" \
    gh api "repos/${owner}/${repo}/pulls/${pr}" --jq '.head.sha' 2>/dev/null)" ||
    [[ -z "$current_head" ]]; then
    log_info "PR head re-read failed; the verdict is left to the next pass"
    return 0
  fi
  if [[ "$current_head" != "$head_sha" ]]; then
    log_info "PR head moved to ${current_head:0:12} during the pass; the next review sets the verdict"
    return 0
  fi

  # The renderer reads the body with its line endings normalised, so the body
  # GitHub returned is compared the same way.
  if [[ "$new_body" == "${old_body//$'\r'/}" ]]; then
    log_info "status comment already shows ${state}"
  elif try_edit_status_comment "$owner" "$repo" "$comment_id" "$new_body"; then
    log_info "status comment refreshed to ${state}"
  else
    log_info "status comment not refreshed; the check is left as it is so it never runs ahead of the comment"
    return 0
  fi
  _refresh_review_check "$owner" "$repo" "$head_sha" "$state"
}

# _refresh_review_check <owner> <repo> <head-sha> <state>
# Brings the App's newest `review` run on <head-sha>, the one the latest review
# of it opened, to <state>'s conclusion. Any completed run is brought, `neutral`
# included: the caller gets here only past the sentinel, so the review finished,
# and a `neutral` run means it stopped between its comment edit and its conclude.
# A run still in progress is left to the review that opened it.
_refresh_review_check() {
  local owner="$1" repo="$2" head_sha="$3" state="$4"
  local run run_id run_status shown conclusion
  conclusion="$(check_conclusion_for_state "$state")"
  # filter=all because the default, `latest`, is documented only as "the most
  # recent check runs", which leaves unsaid which same-name runs it drops.
  if ! run="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api "repos/${owner}/${repo}/commits/${head_sha}/check-runs?check_name=${CHECK_RUN_NAME}&app_id=${PRA_APP_ID}&filter=all&per_page=100" \
    --jq '.check_runs | max_by(.id) // empty | "\(.id) \(.status) \(.conclusion)"' 2>/dev/null)"; then
    log_info "check run lookup on ${head_sha:0:12} failed; the check is left as it is"
    return 0
  fi
  if [[ -z "$run" ]]; then
    log_info "no review check run on ${head_sha:0:12} to update"
    return 0
  fi
  read -r run_id run_status shown <<<"$run"
  if [[ "$run_status" != "completed" ]]; then
    log_info "check run ${run_id} is ${run_status}; the review that opened it concludes it"
  elif [[ "$shown" == "$conclusion" ]]; then
    log_info "check run ${run_id} already ${conclusion}"
  elif conclude_review_check "$owner" "$repo" "$run_id" "$state"; then
    log_info "check run ${run_id} updated from ${shown} to ${conclusion}"
  else
    log_info "check run ${run_id} not updated; it stays ${shown}"
  fi
}
