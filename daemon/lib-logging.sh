# shellcheck shell=bash

_LOG_PR_REPO=""
_LOG_PR_NUM=""

_LOG_QUIET=0

_STAGE_NAME=""
_STAGE_START_MS=""
_STAGE_TIMING_LINES=()
TIMINGS_FILE=""

_now_ms() {
  if [[ -n "${EPOCHREALTIME:-}" ]]; then
    local s="${EPOCHREALTIME%.*}" us="${EPOCHREALTIME#*.}"
    printf '%s%s\n' "$s" "${us:0:3}"
  else
    python3 -c 'import time; print(int(time.time() * 1000))'
  fi
}

stage_timer_record() {
  local stage="$1" elapsed_ms="$2" line
  [[ "$elapsed_ms" =~ ^[0-9]+$ ]] || return 0
  line="$(printf '{"stage":"%s","elapsed_ms":%s}' "$stage" "$elapsed_ms")"
  _STAGE_TIMING_LINES+=("$line")
  if [[ -n "${TIMINGS_FILE:-}" ]]; then
    flush_stage_timings "$TIMINGS_FILE"
  fi
}

stage_timer_start() {
  _STAGE_NAME="$1"
  _STAGE_START_MS="$(_now_ms)"
}

stage_timer_end() {
  local stage="${1:-$_STAGE_NAME}" now elapsed
  [[ -n "$stage" && -n "${_STAGE_START_MS:-}" ]] || return 0
  now="$(_now_ms)"
  elapsed=$((now - _STAGE_START_MS))
  ((elapsed >= 0)) || elapsed=0
  _STAGE_NAME=""
  _STAGE_START_MS=""
  stage_timer_record "$stage" "$elapsed"
}

flush_stage_timings() {
  local target="$1"
  TIMINGS_FILE="$target"
  ((${#_STAGE_TIMING_LINES[@]} > 0)) || return 0
  if printf '%s\n' "${_STAGE_TIMING_LINES[@]}" >>"$target" 2>/dev/null; then
    _STAGE_TIMING_LINES=()
  fi
}

ui_event() {
  [[ -n "${PRA_UI_EVENTS:-}" ]] || return 0
  python3 "$(dirname "${BASH_SOURCE[0]}")/ui_events.py" "$@" \
    --review "${_LOG_UI_REVIEW:-daemon}" --run "${_LOG_UI_RUN:-}" 2>/dev/null || true
}

log_set_pr_context() {
  _LOG_PR_REPO="$1"
  _LOG_PR_NUM="$2"
}

log_info() {
  ui_event message --message "$*"
  if [[ -n "$_LOG_PR_REPO" ]]; then
    log_pr "$_LOG_PR_REPO" "$_LOG_PR_NUM" "$LOG_GLYPH_STEP" "$*" "$SECONDS"
  elif [[ "$_LOG_QUIET" != "1" ]]; then
    printf '[pr-review-agent] %s\n' "$*" >&2
  fi
}

log_err() {
  ui_event error --message "$*"
  if [[ -n "$_LOG_PR_REPO" ]]; then
    log_pr "$_LOG_PR_REPO" "$_LOG_PR_NUM" "$LOG_GLYPH_FAIL" "$*" "$SECONDS"
  else
    printf '[pr-review-agent] ERROR: %s\n' "$*" >&2
  fi
}

log_step() {
  ui_event message --message "$*"
  if [[ -n "$_LOG_PR_REPO" ]]; then
    log_pr "$_LOG_PR_REPO" "$_LOG_PR_NUM" "$LOG_GLYPH_STEP" "$*" "$SECONDS"
  elif [[ "$_LOG_QUIET" != "1" ]]; then
    printf '[pr-review-agent] %s (+%ds)\n' "$*" "${SECONDS}" >&2
  fi
}

log_ok() {
  ui_event message --message "$*"
  if [[ -n "$_LOG_PR_REPO" ]]; then
    log_pr "$_LOG_PR_REPO" "$_LOG_PR_NUM" "$LOG_GLYPH_OK" "$*" "$SECONDS"
  else
    printf '[pr-review-agent] %s (+%ds)\n' "$*" "${SECONDS}" >&2
  fi
}

# Forward warnings from successful stages: their stderr is otherwise read only on failure and then deleted with the scratch directory.
log_degradation_warnings() {
  local stderr_file="$1" line
  [[ -r "$stderr_file" ]] || return 0
  while IFS= read -r line; do
    log_info "$line"
  done < <(grep -E '^(merge-skip|finding-skip|confidence-gate|voice-warning|voice-drop|editor-drop|cross-role-consolidate:)' "$stderr_file" || true)
}

# Subprocess failures report `category=<slug>` on their first stderr line so the daemon can classify them without parsing prose.
# shellcheck disable=SC2034  # each is used by a sibling script that re-sources this file
readonly FAIL_REPO_UNREACHABLE="repo-unreachable"
# shellcheck disable=SC2034
readonly FAIL_DIFF_FETCH_FAILED="diff-fetch-failed"
# shellcheck disable=SC2034
readonly FAIL_DIFF_FETCH_TIMEOUT="diff-fetch-timeout"
# shellcheck disable=SC2034
readonly FAIL_REVIEW_AGENT="review-agent-failed"
# shellcheck disable=SC2034
readonly FAIL_EDIT_TIMEOUT="edit-timeout"
# shellcheck disable=SC2034
readonly FAIL_EDIT_AGENT="edit-agent-failed"
# shellcheck disable=SC2034
readonly FAIL_EDIT_EMPTY="edit-empty"
# shellcheck disable=SC2034
readonly FAIL_REPLY_TIMEOUT="reply-timeout"
# shellcheck disable=SC2034
readonly FAIL_EMPTY_STDOUT="empty-stdout"
# shellcheck disable=SC2034
readonly FAIL_POST_FAILED="post-failed"
# shellcheck disable=SC2034
readonly FAIL_UNKNOWN="unknown"

# Positional fields are consumed by log scrapers.
log_failure() {
  local category="$1" url="$2" sha="$3" reason="$4"
  # shellcheck disable=SC2034  # consumed by review-pr.sh's failure trap (#180)
  LAST_FAILURE_CATEGORY="$category"
  printf '[pr-review-agent] failure: %s pr=%s sha=%s reason=%s\n' \
    "$category" "$url" "$sha" "$reason" >&2
}

_log_color_enabled() {
  case "${PR_LOG_COLOR:-auto}" in
    always) return 0 ;;
    never) return 1 ;;
    *) [[ -t 2 && -z "${NO_COLOR:-}" ]] ;;
  esac
}

_sgr() {
  _log_color_enabled || return 0
  local IFS=';'
  printf '\033[%sm' "$*"
}

_LOG_PR_PALETTE=(36 35 33 34 96 95 94 93)

LOG_GLYPH_STEP='•'
LOG_GLYPH_OK='✓'
LOG_GLYPH_FAIL='✗'

pr_color_index() {
  local n=${#_LOG_PR_PALETTE[@]}
  local sum
  sum=$(cksum <<<"$1" | cut -d' ' -f1)
  printf '%s' "$((sum % n))"
}

pr_prefix() {
  local repo="$1" pr="$2" tag idx
  tag="${repo}#${pr}"
  idx="$(pr_color_index "$tag")"
  _sgr "${_LOG_PR_PALETTE[idx]}"
  printf '%s' "$tag"
  _sgr 0
}

LOG_MSG_WIDTH=48

# Read the width on each line: non-interactive Bash does not update COLUMNS.
_log_columns() {
  local size
  _LOG_COLUMNS=""
  [[ -t 2 ]] || return 0
  size="$(stty size <&2 2>/dev/null)" || return 0
  size="${size#* }"
  [[ "$size" =~ ^[1-9][0-9]*$ ]] || return 0
  _LOG_COLUMNS="$size"
}

log_pr() {
  local repo="$1" pr="$2" glyph="$3" msg="$4" elapsed="${5:-}" pad edge
  {
    printf '  %s  %s %s' "$(pr_prefix "$repo" "$pr")" "$glyph" "$msg"
    if [[ -n "$elapsed" ]]; then
      pad=$((LOG_MSG_WIDTH - ${#msg}))
      if ((pad < 0)) || [[ "$msg" == *$'\n'* ]]; then
        pad=0
      fi
      _log_columns
      if [[ -n "$_LOG_COLUMNS" && "$msg" != *$'\n'* ]]; then
        edge=$((_LOG_COLUMNS - 6 - ${#repo} - 1 - ${#pr} - ${#msg} - 8))
        ((edge < ${#elapsed} - 4)) || pad=$edge
      fi
      _sgr 2
      printf '%*s' $((pad + 8)) "+${elapsed}s"
      _sgr 0
    fi
    printf '\n'
  } >&2
}

log_agent_prefix() {
  if [[ -n "$_LOG_PR_REPO" ]]; then
    printf '  %s    %-9s  ' "$(pr_prefix "$_LOG_PR_REPO" "$_LOG_PR_NUM")" "$1"
  else
    printf '[pr-review-agent] %-9s  ' "$1"
  fi
}
