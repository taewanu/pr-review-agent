# shellcheck shell=bash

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
  [[ "$head_sha" =~ ^[0-9a-fA-F]{8} ]] && idx=$((16#${head_sha:0:8} % ${#pool[@]}))
  printf '\n\n---\n\n🧙 _%s_ · [%s](%s)' "${pool[$idx]}" "$slug" "$link"
}

STATUS_COMMENT_MARKER='<!-- pr-review-agent:status -->'

# Link to the head repository for fork PRs; use the full SHA in the URL to avoid ambiguity.
status_sha_link() {
  local repo_url="$1" head_oid="$2"
  # shellcheck disable=SC2016
  printf '[`%s`](%s/commit/%s)' "${head_oid:0:7}" "$repo_url" "$head_oid"
}

# GitHub compare links need three dots, even for a two-dot re-review diff.
status_scope_link() {
  local repo_url="$1" last_sha="$2" head_oid="$3" base_ref="$4"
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

render_status_headline() {
  local slug="$1" state="$2" sha_link="$3" head_sha="${4:-}" idx=0
  if [[ "$state" == limited ]]; then
    printf '⚠️ Reviewed %s with limited source exploration' "$sha_link"
    return 0
  fi
  if [[ "$state" == "threads_unavailable" ]]; then
    printf '⚠️ Reviewed %s, but could not verify open review threads' "$sha_link"
    return 0
  fi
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

# Working or failed statuses must not carry the completion sentinel or polling may skip them.
render_status_comment() {
  local head_line="$1" scope_label="$2" file_count="$3" files="$4" index_block="${5:-}" trail_block="${6:-}"
  local sentinel_sha="${7:-}" slug="${8:-}" state="${9:-}"
  local noun="files"
  [[ "$file_count" == "1" ]] && noun="file"
  local bullets
  # shellcheck disable=SC2016
  bullets="$(printf '%s\n' "$files" | sed '/^[[:space:]]*$/d; s/^/- `/; s/$/`/')"
  local body="$head_line"
  if [[ "$slug" == "youshallnotmerge" ]]; then
    local banner='![Gandalf faces the fiery Balrog on the bridge](https://raw.githubusercontent.com/taewanu/pr-review-agent/main/docs/gandalf-balrog.svg)'
    if [[ "$state" == "reviewing" ]]; then
      printf -v body '> [!NOTE]\n> %s\n>\n> ---\n>\n> %s' "$banner" "$head_line"
    else
      body+=$'\n\n'"$banner"
    fi
  fi
  body+=$'\n\n'"_Scope: ${scope_label}_"
  [[ -n "$index_block" ]] && body+=$'\n\n'"$index_block"
  body+=$'\n\n'"<details><summary>${file_count} ${noun}</summary>"$'\n\n'"${bullets}"$'\n\n</details>'
  [[ -n "$trail_block" ]] && body+=$'\n\n'"$trail_block"
  [[ -n "$sentinel_sha" ]] && body+=$'\n\n'"<!-- pr-review-agent:sha:${sentinel_sha} -->"
  body+=$'\n\n'"${STATUS_COMMENT_MARKER}"
  printf '%s\n' "$body"
}

# These fixed strings bypass the voice gate; avoid internal slugs and apply its rules here.
status_failure_reason() {
  local category="$1"
  case "$category" in
    review-timeout | edit-timeout | *-review-timeout)
      printf 'The review agent timed out.'
      ;;
    session-limit)
      printf 'The review agent ran out of its usage quota, and a retry is scheduled for after the quota resets.'
      ;;
    diff-fetch-timeout)
      printf 'Fetching the PR diff timed out.'
      ;;
    *)
      printf ''
      ;;
  esac
}

find_status_comment() {
  local owner="$1" repo="$2" pr="$3" operator="$4"
  [[ -n "$operator" ]] || return 0
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api "repos/${owner}/${repo}/issues/${pr}/comments" --paginate \
    --jq ".[] | select(.user.login == \"${operator}\") | select(.body | contains(\"${STATUS_COMMENT_MARKER}\")) | .id" \
    2>/dev/null | tail -1 || true
}

post_status_comment() {
  local owner="$1" repo="$2" pr="$3" body="$4"
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api "repos/${owner}/${repo}/issues/${pr}/comments" \
    -f body="$body" --jq '.id' 2>/dev/null || true
}

# A missing body can restart the trail but mustn't abort the review.
status_comment_body() {
  local owner="$1" repo="$2" comment_id="$3"
  [[ -n "$comment_id" ]] || return 0
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api "repos/${owner}/${repo}/issues/comments/${comment_id}" --jq '.body' 2>/dev/null || true
}

# Retry the edit: the recorded SHA can stop polling from repairing a stale Reviewing status.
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

# Branch protection names this literal; deriving it from the App slug would break the rule.
CHECK_RUN_NAME="review"

# GitHub hosts PR checks on the base; missing checks permission mustn't stop the review.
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

# An in-progress required check can hold up a merge, so retry completion.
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
  local title
  case "$4" in
    limited) title="Reviewed with limited source exploration" ;;
    pass) title="No findings open on this commit" ;;
    block) title="Findings open on this commit" ;;
    threads_unavailable) title="Could not verify open review threads" ;;
    *) title="No review verdict" ;;
  esac
  try_complete_check_run "$1" "$2" "$3" "$(check_conclusion_for_state "$4")" "$title" \
    "The findings index, the review scope, and the reviewed-SHAs trail are in the review status comment."
}

count_open_findings() {
  jq -e --arg op "$2" \
    'arrays | [.[] | select(.root_author == $op and ((.is_resolved // false) | not))] | length' \
    "$1" 2>/dev/null
}

# Authors can't unblock a finding without a thread; severity does not gate merging.
review_state_for_open_threads() {
  if [[ "${1:-}" == "0" && -n "${2:-}" ]]; then
    printf 'limited'
  elif [[ "${1:-}" == "0" ]]; then
    printf 'pass'
  elif [[ "${1:-}" =~ ^[1-9][0-9]*$ ]]; then
    printf 'block'
  else
    printf 'threads_unavailable'
  fi
}

# GitHub counts neutral as passing, so an unverified thread count must use failure.
check_conclusion_for_state() {
  case "$1" in
    pass) printf 'success' ;;
    block | threads_unavailable) printf 'failure' ;;
    *) printf 'neutral' ;;
  esac
}

# Don't wait on the PR lock; the review holding it will refresh both verdict surfaces.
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
  local open_findings state new_body current_head rc=0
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
  reviewed_sha="$(grep -oE 'pr-review-agent:sha:[0-9a-f]{40}' <<<"$old_body" | head -1 | cut -d: -f3 || true)"
  if [[ "$reviewed_sha" != "$head_sha" ]]; then
    log_info "status comment shows no completed review of ${head_sha:0:12}; the next review sets the verdict"
    return 0
  fi

  threads_file="$(mktemp -t pr-review-verdict.XXXXXX)"
  if ! fetch_open_review_threads "$owner" "$repo" "$pr" >"$threads_file" ||
    ! open_findings="$(count_open_findings "$threads_file" "$PRA_BOT_LOGIN_GQL")"; then
    rm -f "$threads_file"
    return 1
  fi
  local limited=""
  if grep -Fxq '<!-- pr-review-agent:limited -->' <<<"${old_body//$'\r'/}"; then
    limited=1
  fi
  state="$(review_state_for_open_threads "$open_findings" "$limited")"
  body_file="$(mktemp -t pr-review-verdict.XXXXXX)"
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

  # A push during the review would make this verdict stale.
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

  # Normalize GitHub's line endings the same way as the renderer.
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

# A completed neutral run can be stale after a status edit; leave in-progress runs to their owner.
_refresh_review_check() {
  local owner="$1" repo="$2" head_sha="$3" state="$4"
  local run run_id run_status shown conclusion
  conclusion="$(check_conclusion_for_state "$state")"
  # GitHub's default filter may omit same-name check runs.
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
