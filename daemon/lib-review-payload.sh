# shellcheck shell=bash

# Keep the dry-run contract on stdout for the eval harness. The full payload
# lets it read summary and findings without separate locators.
# shellcheck disable=SC2154  # PAYLOAD_FILE set by the caller
emit_dryrun_contract() {
  printf 'dryrun_payload=%s\n' "$PAYLOAD_FILE"
  printf 'dryrun_count=%s\n' "$1"
}

extract_category() {
  local stderr_path="$1"
  local cat
  cat="$(grep -m1 '^category=' "$stderr_path" 2>/dev/null | cut -d= -f2 || true)"
  [[ -n "$cat" ]] && printf '%s' "$cat" || printf '%s' "$FAIL_UNKNOWN"
}

# An unreadable quota reset time uses the fixed fallback pause.
extract_session_limit_deadline() {
  local stderr_path="$1"
  grep -m1 '^session_limit_deadline=' "$stderr_path" 2>/dev/null | cut -d= -f2- || true
}

# Only Claude may trigger a quota pause from this message; under Codex it may
# be text induced by the PR, not a CLI quota signal.
merge_role_payloads() {
  local harness="$1" out="$2" err="$3"
  shift 3
  MERGE_CATEGORY=""
  if python3 "$(dirname "${BASH_SOURCE[0]}")/merge_findings.py" --no-style --require-all \
    "$@" >"$out" 2>"$err"; then
    return 0
  fi
  cat "$err" >&2
  MERGE_CATEGORY="$(extract_category "$err")"
  if [[ "$MERGE_CATEGORY" == session-limit && "$harness" != claude ]]; then
    log_info "ignoring a session-limit classification under ${harness}; failing the review without pausing polling"
    MERGE_CATEGORY=all-lenses-failed
  elif [[ "$MERGE_CATEGORY" == session-limit ]]; then
    # Every lens hit the subscription quota, so every PR this cycle and the next
    # would hit the same wall; pause polling until the reset instead.
    STATUS_PAUSE_UNTIL="$(session_pause_write "$(extract_session_limit_deadline "$err")")"
    log_info "session limit hit, pausing polling until $(format_clock_time "$STATUS_PAUSE_UNTIL")"
  fi
  return 1
}
