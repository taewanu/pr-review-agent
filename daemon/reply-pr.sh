#!/usr/bin/env bash
# Acknowledgments have no reply body, so put their dedup marker on the parent finding.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/lib.sh"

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
# The App key substitutes for gh auth login. No footer means no App-owner probe.
if [[ ! -r "$APP_KEY_PATH" ]]; then
  log_err "App private key not readable at $APP_KEY_PATH — place it there or set APP_KEY_PATH (ADR 0036)"
  exit 1
fi

KEEP_SCRATCH=0
APP_ID=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --keep-scratch)
      KEEP_SCRATCH=1
      shift
      ;;
    --app-id)
      if [[ $# -lt 2 ]]; then
        log_err "--app-id requires a value"
        exit 1
      fi
      APP_ID="$2"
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
  log_err "usage: reply-pr.sh [--keep-scratch] <pr-url>"
  exit 1
fi

PR_URL="$1"

if [[ ! "$PR_URL" =~ ^https://github\.com/([^/]+)/([^/]+)/pull/([0-9]+) ]]; then
  log_err "invalid PR URL: $PR_URL"
  exit 1
fi
OWNER="${BASH_REMATCH[1]}"
REPO="${BASH_REMATCH[2]}"
PR_NUMBER="${BASH_REMATCH[3]}"

log_set_pr_context "$REPO" "$PR_NUMBER"

# Prevent manual and daemon reply passes from acking the same thread twice.
# Use a distinct lock from review; poll.sh already orders both within a tick.
if ! REPLY_LOCK_FILE="$(acquire_pr_lock "$OWNER" "$REPO" "${PR_NUMBER}-reply")"; then
  log_info "reply pass already in progress for ${OWNER}/${REPO}#${PR_NUMBER}, skipping"
  exit 0
fi
# Release the lock even on an exit before scratch cleanup is registered.
trap 'release_pr_lock "${REPLY_LOCK_FILE:-}"' EXIT

# Warm the token in this shell so calls in command substitutions reuse it.
[[ -n "$APP_ID" ]] || APP_ID="$(resolve_tunable GITHUB_APP_ID "$SCRIPT_DIR/../.env")"
if [[ -z "$APP_ID" ]]; then
  log_err "no GITHUB_APP_ID (pass --app-id or set it in .env) — cannot authenticate as the App (ADR 0036)"
  exit 1
fi
if ! app_auth_init "$OWNER" "$REPO" "$APP_ID"; then
  log_err "App not installed on ${OWNER}/${REPO}, or the installation probe failed"
  exit 1
fi
app_auth_warm || {
  log_err "could not mint an App token for ${OWNER}/${REPO}"
  exit 1
}

HEAD_OID=""

log_info "checking for unaddressed replies"

COMMENTS_JSON="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
  gh api --paginate "repos/${OWNER}/${REPO}/pulls/${PR_NUMBER}/comments" | flatten_pages)"

THREADS_JSON="$(jq --arg login "$PRA_BOT_LOGIN_REST" \
  -f "$SCRIPT_DIR/detect-replies.jq" <<<"$COMMENTS_JSON")"

THREAD_COUNT="$(jq 'length' <<<"$THREADS_JSON")"
if [[ "$THREAD_COUNT" -eq 0 ]]; then
  log_info "no unaddressed replies"
  exit 0
fi

log_info "$THREAD_COUNT unaddressed reply thread(s)"

# Map the root comment to both the thread ID (resolve) and comment ID (stamp).
# If either ID cannot be fetched, still acknowledge the reply without resolving.
gql_err="$(mktemp -t pr-review-reply-gql.XXXXXX)"
# $owner/$repo/$pr are GraphQL variables, not shell vars; keep them literal.
# shellcheck disable=SC2016
if gql_response="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
  gh api graphql \
  -f query='query($owner:String!,$repo:String!,$pr:Int!){
    repository(owner:$owner,name:$repo){
      pullRequest(number:$pr){
        reviewThreads(first:100){
          nodes{ id comments(first:50){ nodes{ databaseId id } } }
        }
      }
    }
  }' -f owner="$OWNER" -f repo="$REPO" -F pr="$PR_NUMBER" 2>"$gql_err")"; then
  thread_map="$(jq '[.data.repository.pullRequest.reviewThreads.nodes[]
         | .id as $tid | .comments.nodes[]
         | {key: (.databaseId | tostring), value: $tid}] | from_entries' <<<"$gql_response")"
  comment_node_map="$(jq '[.data.repository.pullRequest.reviewThreads.nodes[]
         | .comments.nodes[]
         | {key: (.databaseId | tostring), value: .id}] | from_entries' <<<"$gql_response")"
  THREADS_JSON="$(jq --argjson map "$thread_map" --argjson cmap "$comment_node_map" \
    'map(.thread_id = ($map[.parent_finding.comment_id] // null)
       | .parent_finding.comment_node_id = ($cmap[.parent_finding.comment_id] // null))' \
    <<<"$THREADS_JSON")"
else
  log_err "reviewThreads query failed; thread resolution skipped this cycle: $(<"$gql_err")"
fi
rm -f "$gql_err"

# Use the stable PR ref so a deleted head branch doesn't prevent verification.
meta="$(derive_pr_metadata "$PR_URL")" || exit 1
HEAD_REPO_OWNER="$(jq -r '.headRepositoryOwner.login' <<<"$meta")"
HEAD_REPO_NAME="$(jq -r '.headRepository.name' <<<"$meta")"
HEAD_REF="$(jq -r '.headRefName' <<<"$meta")"
HEAD_OID="$(jq -r '.headRefOid' <<<"$meta")"
HEAD_REPO="${HEAD_REPO_OWNER}/${HEAD_REPO_NAME}"
log_info "head: ${HEAD_REPO}@${HEAD_REF} (${HEAD_OID:0:12})"

# Leave deferred replies unaddressed so the next tick can verify against the fix.
KEPT_THREADS='[]'
DEFERRED_COUNT=0
_thread_total="$(jq 'length' <<<"$THREADS_JSON")"
for ((_i = 0; _i < _thread_total; _i++)); do
  _thread="$(jq -c ".[$_i]" <<<"$THREADS_JSON")"
  _reply_body="$(jq -r '.operator_reply.body // ""' <<<"$_thread")"
  if reply_defers_on_unreachable_fix "$_reply_body" "$HEAD_REPO"; then
    DEFERRED_COUNT=$((DEFERRED_COUNT + 1))
    log_info "deferring a reply thread: its claimed fix commit is not in HEAD yet"
    continue
  fi
  KEPT_THREADS="$(jq -c --argjson t "$_thread" '. + [$t]' <<<"$KEPT_THREADS")"
done
THREADS_JSON="$KEPT_THREADS"
if [[ "$(jq 'length' <<<"$THREADS_JSON")" -eq 0 ]]; then
  log_info "all $DEFERRED_COUNT reply thread(s) deferred to next cycle"
  exit 0
fi

SCRATCH="$(make_clone_dir pr-review-reply)"
POST_ERR=""
cleanup() {
  release_pr_lock "${REPLY_LOCK_FILE:-}"
  if [[ $KEEP_SCRATCH -ne 1 ]]; then
    rm -rf "$(dirname "$SCRATCH")"
  fi
  if [[ -n "$POST_ERR" ]]; then
    rm -f "$POST_ERR"
  fi
}
trap cleanup EXIT
if [[ $KEEP_SCRATCH -eq 1 ]]; then
  log_info "per-PR clone (kept): $SCRATCH"
fi

arm_git_stall_timeout
run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
  gh repo clone "$HEAD_REPO" "$SCRATCH" -- --quiet --depth=1 --no-tags
(
  cd "$SCRATCH"
  git fetch --quiet --depth=1 origin "refs/pull/${PR_NUMBER}/head"
  git checkout --quiet --detach "$HEAD_OID"
)
clear_reserved_names "$SCRATCH"

# Use bare reserved filenames so the prompt doesn't depend on $TMPDIR quoting.
THREADS_BASENAME=".pr-review-threads.json"
THREADS_FILE="$SCRATCH/$THREADS_BASENAME"
RAW_FILE="$SCRATCH/.pr-review-reply-raw.txt"

printf '%s\n' "$THREADS_JSON" >"$THREADS_FILE"

log_step "reply: running"
# Discard partial output on timeout rather than trying to post it.
REPLY_AGENT_TIMEOUT="${REPLY_AGENT_TIMEOUT:-300}"

log_info "model: ${REVIEW_MODEL}"
REVIEW_EFFORT="$(resolve_review_effort "$SCRIPT_DIR/../.env")"
log_info "effort: ${REVIEW_EFFORT}"

reply_rc=0
(
  # Use the shared slot pool so concurrent reply runs count toward the global agent cap.
  slot="$(acquire_claude_slot reply)"
  cd "$SCRATCH"
  rc=0
  reply_prompt="$SCRATCH/.pr-review-reply-prompt.txt"
  {
    printf 'Process these reply threads per your instructions and emit the replies JSON.\n'
    printf 'The PR under review: %s\n' "$PR_URL"
    printf 'The unaddressed reply threads are at: %s\n' "$THREADS_BASENAME"
  } >"$reply_prompt"
  run_agent read-only "$REPLY_AGENT_TIMEOUT" "$reply_prompt" "$RAW_FILE" \
    reply review-agent-reply ||
    rc=$?
  release_claude_slot "$slot"
  exit "$rc"
) || reply_rc=$?
if [[ "$reply_rc" -eq "$TIMEOUT_EXIT" ]]; then
  log_failure "$FAIL_REPLY_TIMEOUT" "$PR_URL" "$HEAD_OID" \
    "reply agent exceeded ${REPLY_AGENT_TIMEOUT}s"
  exit 1
fi
if [[ ! -s "$RAW_FILE" ]]; then
  log_failure "$FAIL_EMPTY_STDOUT" "$PR_URL" "$HEAD_OID" "reply agent produced no output"
  exit 1
fi
if [[ -s "$RAW_FILE.cost" ]]; then
  log_info "reply cost: \$$(cat "$RAW_FILE.cost")"
fi

log_step "posting replies"
POST_ERR="$(mktemp -t pr-review-reply-post.XXXXXX)"
# Validate and post in one process to preserve the body bytes.
post_rc=0
run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
  python3 "$SCRIPT_DIR/create_reply.py" \
  --owner "$OWNER" --repo "$REPO" --number "$PR_NUMBER" \
  --head-sha "$HEAD_OID" --head-owner "$HEAD_REPO_OWNER" --head-repo "$HEAD_REPO_NAME" \
  --raw "$RAW_FILE" --threads "$THREADS_FILE" 2>"$POST_ERR" || post_rc=$?
cat "$POST_ERR" >&2

# Refresh both verdict surfaces even after a partial failure: any threads
# already resolved stay resolved.
refresh_review_verdict "$OWNER" "$REPO" "$PR_NUMBER" "$HEAD_OID" "https://github.com/${HEAD_REPO}"

if [[ "$post_rc" -ne 0 ]]; then
  category="$(grep -m1 '^category=' "$POST_ERR" | cut -d= -f2 || true)"
  log_failure "${category:-$FAIL_POST_FAILED}" "$PR_URL" "$HEAD_OID" "reply posting failed"
  exit 1
fi
