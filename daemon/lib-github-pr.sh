# shellcheck shell=bash

# Unknown compare status falls back to a full diff; incremental scope needs verified ancestry.
_status_is_fast_forward() {
  [[ "$1" == "ahead" || "$1" == "identical" ]]
}

# Ask GitHub rather than the shallow clone, which lacks the history to prove
# ancestry. After a rebase, comparing the old tip to HEAD can include unrelated
# base commits or hide the PR's own changes.
is_fast_forward() {
  local status
  status="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api "repos/$1/compare/$2...$3" --jq '.status' 2>/dev/null)"
  _status_is_fast_forward "$status"
}

# A reply can name a fix that was pushed after this pass fetched HEAD. Defer if
# the commit is absent so we don't reject a correct fix against pre-push code.
# A present commit need not be an ancestor: a rebase may have carried its fix to HEAD.
reply_defers_on_unreachable_fix() {
  local reply_body="$1" head_repo="$2" sha=""
  # A deliberately-referenced commit: 7-40 hex either backtick-delimited
  # (`115dbb3`, or the `sha:Lnn` link form) or in a github commit/blob URL.
  # Prose hex ("the deadbeef case") is not shaped like either, so it never
  # matches and the thread verifies now instead of deferring forever.
  # shellcheck disable=SC2016  # backticks are literal regex delimiters, not a subshell
  local re='`([0-9a-fA-F]{7,40})(:[Ll][0-9]|`)|/(commit|blob)/([0-9a-fA-F]{7,40})'
  if [[ "$reply_body" =~ $re ]]; then
    sha="${BASH_REMATCH[1]:-${BASH_REMATCH[4]}}"
    sha="$(printf '%s' "$sha" | tr '[:upper:]' '[:lower:]')"
  fi

  [[ -n "$sha" ]] || return 1
  commit_exists "$head_repo" "$sha" && return 1
  return 0
}

commit_exists() {
  # A private fork can return 404 to the base token, falsely appearing to lack the fix.
  local inst="$PRA_INSTALLATION_ID" head_inst
  # Prefer the fork installation when available. Fall back to the base token
  # for public forks or a transient probe failure.
  if head_inst="$(app_installation_id "${1%%/*}" "${1##*/}" "$PRA_APP_ID")" &&
    [[ -n "$head_inst" ]]; then
    inst="$head_inst"
  fi

  run_with_app_token "$PRA_APP_ID" "$inst" \
    gh api "repos/$1/commits/$2" --jq '.sha' >/dev/null 2>&1
}

# GitHub pagination concatenates arrays rather than emitting one array. Run
# flattening separately so the gh exit code stays observable.
flatten_pages() {
  jq -s 'add // []'
}

# Share one metadata field list so the two consumers can't drift.
readonly PR_METADATA_FIELDS="id,headRepository,headRepositoryOwner,headRefName,headRefOid,baseRefName,baseRefOid,title,body,closingIssuesReferences,commits"

# Reject unusable metadata centrally: a closed PR with a deleted fork can return
# HTTP 200 without the head fields both callers need.
derive_pr_metadata() {
  local pr_url="$1" meta
  if ! meta="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh pr view "$pr_url" --json "$PR_METADATA_FIELDS")"; then
    log_err "gh pr view failed for $pr_url"
    return 1
  fi
  if ! jq -e '(.headRepositoryOwner.login // "") != ""
    and (.headRepository.name // "") != ""
    and (.headRefName // "") != ""
    and (.headRefOid // "") != ""' <<<"$meta" >/dev/null 2>&1; then
    log_err "gh pr view returned incomplete metadata for $pr_url (closed PR with deleted fork?)"
    return 1
  fi
  printf '%s\n' "$meta"
}

# Scan comments too: submitting a pending review can strip its sentinel.
# Return 1 if no marker was found, 2 if reviews couldn't be checked. Callers
# must not treat a failed fetch as evidence that this is a first review.
discover_sentinel_sha() {
  local owner="$1" repo="$2" pr="$3" login="$4"
  local reviews_json comments_json stderr_capture
  stderr_capture="$(mktemp -t pr-review-discover.XXXXXX)"
  if ! reviews_json="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api --paginate "repos/${owner}/${repo}/pulls/${pr}/reviews" 2>"$stderr_capture")"; then
    log_err "sentinel discovery: gh api .../pulls/${pr}/reviews failed: $(<"$stderr_capture")"
    rm -f "$stderr_capture"
    return 2
  fi
  # Comments are best-effort: a failure here degrades to reviews-only rather
  # than escalating to a return-2 skip, since reviews (the primary source)
  # already succeeded.
  if ! comments_json="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api --paginate "repos/${owner}/${repo}/issues/${pr}/comments" 2>"$stderr_capture")"; then
    log_err "sentinel discovery: gh api .../issues/${pr}/comments failed (degrading to reviews-only): $(<"$stderr_capture")"
    comments_json="[]"
  fi
  rm -f "$stderr_capture"
  reviews_json="$(flatten_pages <<<"$reviews_json")"
  comments_json="$(flatten_pages <<<"$comments_json")"
  # Use updated_at for in-place status edits, or an older review can hide a
  # freshly updated sentinel. Pending reviews lack submitted_at.
  local sha
  sha="$(jq -rn --argjson reviews "$reviews_json" --argjson comments "$comments_json" --arg login "$login" '
    ([$reviews[]  | {login: .user.login, ts: (.submitted_at // .created_at), body}]
     + [$comments[] | {login: .user.login, ts: (.updated_at // .created_at), body}])
    | [.[] | select(.login == $login)]
    | sort_by(.ts) | reverse
    | [.[] | .body | capture("<!-- pr-review-agent:sha:(?<sha>[0-9a-f]{40}) -->"; "")? | .sha]
    | first // ""
  ')"
  if [[ -n "$sha" ]]; then
    printf '%s\n' "$sha"
    return 0
  fi
  return 1
}

# Use creation-side coordinates to match the OLD side of the increment diff
# because GitHub nulls the HEAD coordinates when a thread becomes outdated.
# Use the remapped HEAD coordinates for stamp links so they land on current code.
#
# Read only the root comment: it carries the finding and the resolution stamp.
# A stamped thread retries resolution without another judgment. Fetch every
# thread page so a truncated list cannot hide an open finding.
fetch_open_review_threads() {
  local owner="$1" repo="$2" pr="$3"
  local resp pages="" page more cursor after_args=()
  # Ten pages of 100 is far past any real PR; the cap stops a cursor that never
  # advances, and the fetch then fails rather than return a list cut short.
  for ((page = 0; page < 10; page++)); do
    # $owner/$repo/$pr/$after are GraphQL variables, not shell vars; keep them literal.
    # shellcheck disable=SC2016
    if ! resp="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
      gh api graphql \
      -f query='query($owner:String!,$repo:String!,$pr:Int!,$after:String){
        repository(owner:$owner,name:$repo){
          pullRequest(number:$pr){
            reviewThreads(first:100,after:$after){
              pageInfo{ hasNextPage endCursor }
              nodes{
                id isResolved path originalLine originalStartLine line startLine
                comments(first:1){ nodes{ id url author{ login } body } }
              }
            }
          }
        }
      }' -f owner="$owner" -f repo="$repo" -F pr="$pr" \
      ${after_args[@]+"${after_args[@]}"} 2>/dev/null)" ||
      ! more="$(jq -r '.data.repository.pullRequest.reviewThreads.pageInfo
        | "\(.hasNextPage // false) \(.endCursor // "")"' <<<"$resp")"; then
      break
    fi
    pages+="$resp"$'\n'
    read -r more cursor <<<"$more"
    if [[ "$more" != "true" ]]; then
      jq -cs '[.[] | .data.repository.pullRequest.reviewThreads.nodes[]
      | {
          thread_id: .id,
          is_resolved: .isResolved,
          root_author: (.comments.nodes[0].author.login // null),
          root_body: (.comments.nodes[0].body // ""),
          root_comment_id: (.comments.nodes[0].id // null),
          root_comment_url: (.comments.nodes[0].url // null),
          path: .path,
          original_line: .originalLine,
          original_start_line: .originalStartLine,
          head_line: .line,
          head_start_line: .startLine,
          has_resolution_stamp: ((.comments.nodes[0].body // "") | contains("<!-- pr-review-agent:resolved -->"))
        }]' <<<"$pages"
      return
    fi
    [[ -n "$cursor" ]] || break
    after_args=(-f "after=${cursor}")
  done
  printf '[]'
  return 1
}
