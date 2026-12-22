#!/usr/bin/env bash

set -euo pipefail

# shellcheck source=daemon/lib.sh disable=SC1091
source "$(dirname "$0")/lib.sh"

DRY_RUN=0
REQUIRE_CURRENT_HEAD=0
HEAD_SHA=""
HEAD_REPO_URL=""
OWNER=""
REPO=""
NUMBER=""
SUMMARY_FILE=""
PAYLOAD_FILE=""
ANCHORED=""
FILE_LEVEL=""
UNANCHORED=""
DROPPED_COMBO=0
APP_ID=""
INSTALLATION_ID=""
APP_SLUG=""
TOKEN_USAGE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --owner)
      OWNER="$2"
      shift 2
      ;;
    --repo)
      REPO="$2"
      shift 2
      ;;
    --number)
      NUMBER="$2"
      shift 2
      ;;
    --summary-file)
      SUMMARY_FILE="$2"
      shift 2
      ;;
    --payload-file)
      PAYLOAD_FILE="$2"
      shift 2
      ;;
    --anchored)
      ANCHORED="$2"
      shift 2
      ;;
    --file-level)
      FILE_LEVEL="$2"
      shift 2
      ;;
    --unanchored)
      UNANCHORED="$2"
      shift 2
      ;;
    --head-sha)
      HEAD_SHA="$2"
      shift 2
      ;;
    --head-repo-url)
      HEAD_REPO_URL="$2"
      shift 2
      ;;
    --dropped-combo)
      DROPPED_COMBO="$2"
      shift 2
      ;;
    --app-id)
      APP_ID="$2"
      shift 2
      ;;
    --installation-id)
      INSTALLATION_ID="$2"
      shift 2
      ;;
    --app-slug)
      APP_SLUG="$2"
      shift 2
      ;;
    --token-usage)
      TOKEN_USAGE="$2"
      shift 2
      ;;
    --require-current-head)
      REQUIRE_CURRENT_HEAD=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    *)
      log_err "create-review.sh: unknown arg: $1"
      exit 1
      ;;
  esac
done

[[ -n "$OWNER" ]] || {
  log_err "missing --owner"
  exit 1
}
[[ -n "$REPO" ]] || {
  log_err "missing --repo"
  exit 1
}
[[ -n "$NUMBER" ]] || {
  log_err "missing --number"
  exit 1
}
[[ -n "$SUMMARY_FILE" ]] || {
  log_err "missing --summary-file"
  exit 1
}
[[ -n "$ANCHORED" ]] || {
  log_err "missing --anchored"
  exit 1
}
[[ -n "$FILE_LEVEL" ]] || {
  log_err "missing --file-level"
  exit 1
}
[[ -n "$UNANCHORED" ]] || {
  log_err "missing --unanchored"
  exit 1
}
if ! [[ "$DROPPED_COMBO" =~ ^[0-9]+$ ]]; then
  log_err "--dropped-combo must be a non-negative integer (got: $DROPPED_COMBO)"
  exit 1
fi
# Checked here rather than beside the POST below, because the file-level comments
# post before the review body is even rendered and need the same credentials.
if [[ $DRY_RUN -eq 0 ]]; then
  [[ -n "$APP_ID" ]] || {
    log_err "create-review.sh: missing --app-id"
    exit 1
  }
  [[ -n "$INSTALLATION_ID" ]] || {
    log_err "create-review.sh: missing --installation-id"
    exit 1
  }
fi

WORK="$(mktemp -d -t pr-review-post.XXXXXX)"
trap 'rm -rf "$WORK"' EXIT
PAYLOAD_FILE="${PAYLOAD_FILE:-$WORK/review.json}"

summary="$(cat "$SUMMARY_FILE")"

dropped_note=""
if [[ "$DROPPED_COMBO" -gt 0 ]]; then
  noun="findings"
  if [[ "$DROPPED_COMBO" -eq 1 ]]; then noun="finding"; fi
  dropped_note=$'\n\n'"_${DROPPED_COMBO} ${noun} dropped (forbidden severity×type combo)._"
fi

footer="$(render_review_footer "$APP_SLUG" "$HEAD_SHA")"
if [[ -n "$TOKEN_USAGE" ]]; then
  footer+=$'\n\n'"_${TOKEN_USAGE}_"
fi

# Dedup reads this SHA on the next tick. Use ASCII to survive GitHub sanitization
# and omit the marker if no SHA was supplied.
sentinel=""
if [[ -n "$HEAD_SHA" ]]; then
  sentinel=$'\n'"<!-- pr-review-agent:sha:${HEAD_SHA} -->"
fi

SEV_EMOJI='{"important":"🔴","nit":"🟡","pre_existing":"🟣"}'
TYPE_EMOJI='{"bug":"🐛","refactor":"🔧","polish":"✨","intent":"🔀"}'

# shellcheck disable=SC2016  # $typ/$sev are jq's own variables, bound by --argjson
COMMENT_BODY_JQ='"_" + ($typ[.type] // "❓") + " " + .type + "_ | _"
  + ($sev[.severity] // "❓") + " " + .severity + "_" + "\n\n" + .body'

# The batched reviews endpoint doesn't accept subject_type. POST file-level
# findings separately and fall back to the review body if a POST fails.
FILE_LEVEL_FAILED="$WORK/file-level-failed.json"
printf '[]' >"$FILE_LEVEL_FAILED"

# GitHub accepts reviews for older commits, so recheck as close to each POST as possible.
require_current_head() {
  [[ $REQUIRE_CURRENT_HEAD -eq 1 ]] || return 0
  local current
  if [[ -z "$HEAD_SHA" ]] ||
    ! current="$(run_with_app_token "$APP_ID" "$INSTALLATION_ID" --timeout "${GH_API_CALL_TIMEOUT:-90}" \
      gh api "repos/${OWNER}/${REPO}/pulls/${NUMBER}" --jq .head.sha)" ||
    [[ "$current" != "$HEAD_SHA" ]]; then
    printf 'category=post-failed\n' >&2
    log_err "review stopped because the PR head is unavailable or differs from the requested SHA"
    exit 1
  fi
}

post_file_level_comments() {
  local total i payload out failures
  total="$(jq 'length' "$FILE_LEVEL")"
  [[ "$total" -gt 0 ]] || return 0
  # The endpoint requires commit_id; without a head SHA, use the review body.
  if [[ -z "$HEAD_SHA" ]]; then
    cp "$FILE_LEVEL" "$FILE_LEVEL_FAILED"
    log_err "no --head-sha: ${total} file-level comment(s) rendered in the review body instead"
    return 0
  fi
  log_info "posting ${total} file-level comment(s) to ${OWNER}/${REPO}#${NUMBER}"
  failures="$WORK/file-level-failures.jsonl"
  : >"$failures"
  for ((i = 0; i < total; i++)); do
    payload="$WORK/file-level-${i}.json"
    out="$WORK/file-level-${i}.out"
    # shellcheck disable=SC2016  # $commit_id is jq's own variable, bound by --arg
    jq --argjson sev "$SEV_EMOJI" --argjson typ "$TYPE_EMOJI" --arg commit_id "$HEAD_SHA" \
      ".[$i]"' | {path, commit_id: $commit_id, subject_type: "file", body: ('"$COMMENT_BODY_JQ"')}' \
      "$FILE_LEVEL" >"$payload"
    require_current_head
    if ! run_with_app_token "$APP_ID" "$INSTALLATION_ID" \
      gh api \
      --method POST \
      "repos/${OWNER}/${REPO}/pulls/${NUMBER}/comments" \
      --input "$payload" >"$out" 2>&1; then
      log_err "file-level comment POST failed: $(<"$out")"
      jq -c ".[$i]" "$FILE_LEVEL" >>"$failures"
    fi
  done
  jq -sc '.' "$failures" >"$FILE_LEVEL_FAILED"
}

# Dry-run includes file-level findings here so its single printed payload retains them.
BODY_FINDINGS="$WORK/body-findings.json"
if [[ $DRY_RUN -eq 1 ]]; then
  jq -s 'add' "$UNANCHORED" "$FILE_LEVEL" >"$BODY_FINDINGS"
else
  post_file_level_comments
  jq -s 'add' "$UNANCHORED" "$FILE_LEVEL_FAILED" >"$BODY_FINDINGS"
fi
printf 'file_level_failed=%s\n' "$(jq 'length' "$FILE_LEVEL_FAILED")" >&2

description_note="$(jq -r '
  def stale_description: .finder == "intent" and .type == "intent" and .description_only == true;
  map(select(stale_description)) |
  if length == 0 then "" else
    "\n\n## PR description corrections\n\n" +
    (map("- " + (.body | gsub("\n(?<c>[^\n])"; "\n  \(.c)"))) | join("\n\n"))
  end
' "$BODY_FINDINGS")"

# Indent continuation lines so paragraphs and bullets stay nested in the outer item.
# For unanchored findings, link to the head repository: that's where a fork's SHA lives.
additional="$(jq -r \
  --argjson sev "$SEV_EMOJI" --argjson typ "$TYPE_EMOJI" \
  --arg head_repo_url "$HEAD_REPO_URL" --arg head_sha "$HEAD_SHA" '
  ($head_repo_url != "" and $head_sha != "") as $linkable
  | map(select(.finder != "intent" or .type != "intent" or .description_only != true))
  | if length == 0 then ""
  else "\n\n## Findings outside the diff\n\n" + (
    map(
      (("`" + .path + ":" + (.line | tostring) +
        (if .end_line and .end_line != .line then "-" + (.end_line | tostring) else "" end) +
        "`") as $label
      | ("#L" + (.line | tostring) +
        (if .end_line and .end_line != .line then "-L" + (.end_line | tostring) else "" end)) as $frag
      | if $linkable then
          "[" + $label + "](" + $head_repo_url + "/blob/" + $head_sha + "/" + .path + $frag + ")"
        else $label end) as $location
      | "- _" +
      ($typ[.type] // "❓") + " " + .type +
      "_ | _" +
      ($sev[.severity] // "❓") + " " + .severity +
      "_: " + $location +
      "\n\n  " + (.body | gsub("\n(?<c>[^\n])"; "\n  \(.c)"))
    ) | join("\n\n")
  )
  end
' "$BODY_FINDINGS")"

body_with_additional="${summary}${dropped_note}${description_note}${additional}${footer}${sentinel}"

comments_json="$(jq --argjson sev "$SEV_EMOJI" --argjson typ "$TYPE_EMOJI" '
  map(
    {
      path: .path,
      side: "RIGHT",
      body: ('"$COMMENT_BODY_JQ"')
    }
    + (
      if .end_line and .end_line > .line then
        {start_line: .line, start_side: "RIGHT", line: .end_line}
      else
        {line: .line}
      end
    )
  )
' "$ANCHORED")"

# COMMENT creates and submits the review in one API call.
jq -n \
  --arg body "$body_with_additional" \
  --argjson comments "$comments_json" \
  --arg commit_id "$HEAD_SHA" \
  '{
    body: $body,
    comments: $comments,
    event: "COMMENT"
  }
  + (if $commit_id == "" then {} else {commit_id: $commit_id} end)' >"$PAYLOAD_FILE"

if [[ $DRY_RUN -eq 1 ]]; then
  cat "$PAYLOAD_FILE"
  exit 0
fi

log_info "submitting review to ${OWNER}/${REPO}#${NUMBER}"

# Use a file instead of a pipe so the token cache survives in the main shell.
# Capture stderr with stdout so API failures retain their response body.
out_file="$WORK/review.out"
require_current_head

if ! run_with_app_token "$APP_ID" "$INSTALLATION_ID" \
  gh api \
  --method POST \
  "repos/${OWNER}/${REPO}/pulls/${NUMBER}/reviews" \
  --input "$PAYLOAD_FILE" >"$out_file" 2>&1; then
  printf 'category=post-failed\n' >&2
  cat "$out_file" >&2
  exit 1
fi
cat "$out_file"
