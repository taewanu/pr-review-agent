# shellcheck shell=bash

parse_pr_url() {
  local pr_url="$1"
  if [[ ! "$pr_url" =~ ^https://github\.com/([^/]+)/([^/]+)/pull/([0-9]+) ]]; then
    log_err "invalid PR URL: $pr_url"
    return 1
  fi
  # shellcheck disable=SC2034
  PRA_PR_OWNER="${BASH_REMATCH[1]}"
  # shellcheck disable=SC2034
  PRA_PR_REPO="${BASH_REMATCH[2]}"
  # shellcheck disable=SC2034
  PRA_PR_NUMBER="${BASH_REMATCH[3]}"
}

git_with_app_token() {
  run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    python3 "$SCRIPT_DIR/app_git.py" "$@"
}

fetch_pr_ref() {
  git_with_app_token "$1" fetch --quiet --depth=1 --no-tags -- origin "$2"
}

checkout_pr_head() {
  local scratch="$1" base_repo="$2" pr="$3" head_oid="$4" replay_mode="${5:-}"
  ui_event phase-start --name clone --message "Fetching the PR repository"
  arm_git_stall_timeout
  git -C "$scratch" init --quiet || return 1
  git -C "$scratch" remote add origin "https://github.com/${base_repo}.git" || return 1
  case "$replay_mode" in
    frozen-intent)
      git_with_app_token "$scratch" fetch --quiet --no-tags -- origin "$head_oid" ||
        {
          log_err "historical replay incomplete: pinned head unavailable"; return 1
        }
      ;;
    code-only)
      fetch_pr_ref "$scratch" "$head_oid" ||
        {
          log_err "historical replay incomplete: pinned head unavailable"; return 1
        }
      ;;
    *)
      # GitHub exposes the PR ref on the base even when the head lives in a fork.
      fetch_pr_ref "$scratch" "refs/pull/${pr}/head" || return 1
      ;;
  esac
  ui_event phase-end --name clone --code 0
  ui_event phase-start --name checkout --message "Checking out the PR commit"
  # Checkout filters such as Git LFS can also need the installation credentials.
  git_with_app_token "$scratch" checkout --quiet --detach "$head_oid" || return $?
  ui_event phase-end --name checkout --code 0
}

_status_is_fast_forward() {
  [[ "$1" == "ahead" || "$1" == "identical" ]]
}

# A shallow clone cannot prove ancestry; after a rebase an incremental diff can lie.
is_fast_forward() {
  local status
  status="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api "repos/$1/compare/$2...$3" --jq '.status' 2>/dev/null)"
  _status_is_fast_forward "$status"
}

# Defer a missing fix, but allow non-ancestors: a rebase may have carried the fix to HEAD.
reply_defers_on_unreachable_fix() {
  local reply_body="$1" head_repo="$2" sha=""
  # Require an explicit SHA reference, not prose like deadbeef, to avoid deferring forever.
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
  if head_inst="$(app_installation_id "${1%%/*}" "${1##*/}" "$PRA_APP_ID")" &&
    [[ -n "$head_inst" ]]; then
    inst="$head_inst"
  fi

  run_with_app_token "$PRA_APP_ID" "$inst" \
    gh api "repos/$1/commits/$2" --jq '.sha' >/dev/null 2>&1
}

# GitHub emits concatenated page arrays; flatten separately to preserve the gh exit code.
flatten_pages() {
  jq -s 'add // []'
}

readonly PR_METADATA_FIELDS="id,headRepository,headRepositoryOwner,headRefName,headRefOid,baseRefName,baseRefOid,title,body,closingIssuesReferences,commits"

# A closed PR with a deleted fork can return HTTP 200 with missing head metadata.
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

# Submitting a pending review can strip its sentinel; scan comments too.
# An unreadable review list is not evidence of a first review.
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
  if ! comments_json="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    gh api --paginate "repos/${owner}/${repo}/issues/${pr}/comments" 2>"$stderr_capture")"; then
    log_err "sentinel discovery: gh api .../issues/${pr}/comments failed (degrading to reviews-only): $(<"$stderr_capture")"
    comments_json="[]"
  fi
  rm -f "$stderr_capture"
  reviews_json="$(flatten_pages <<<"$reviews_json")"
  comments_json="$(flatten_pages <<<"$comments_json")"
  # In-place edits need updated_at for precedence; pending reviews lack submitted_at.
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

# GitHub nulls outdated HEAD coordinates; use original lines for the old side of the diff.
fetch_open_review_threads() {
  local owner="$1" repo="$2" pr="$3"
  local resp pages="" page more cursor after_args=()
  # Fail rather than return a truncated thread list if a cursor stalls.
  for ((page = 0; page < 10; page++)); do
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
