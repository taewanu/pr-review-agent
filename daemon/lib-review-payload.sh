# shellcheck shell=bash

# shellcheck disable=SC2154  # artifact paths set by the caller
emit_dryrun_contract() {
  printf 'dryrun_findings=%s\n' "$FINDINGS_FILE"
  if [[ "$1" -gt 0 ]]; then
    printf 'dryrun_payload=%s\n' "$PAYLOAD_FILE"
    printf 'dryrun_preview=%s\n' "$PAYLOAD_FILE"
  fi
  printf 'dryrun_count=%s\n' "$1"
}

# shellcheck disable=SC2154
save_dry_run_result() {
  local raw results_path diagnostics=()
  if [[ -n "${FAILED_FINDER_RAWS[0]:-}" ]]; then
    for raw in "${FAILED_FINDER_RAWS[@]}"; do
      diagnostics+=(--failed-stderr "$raw.stderr")
    done
  fi
  results_path="$(python3 "$SCRIPT_DIR/save_dry_run.py" \
    "$(_state_dir)" "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" "$HEAD_OID" \
    "$@" ${diagnostics[@]+"${diagnostics[@]}"})" || return 1
  if [[ -n "$results_path" ]]; then
    log_info "Dry-run results: $results_path"
    ui_event dry-run-results --message "$results_path"
  fi
}

extract_kv_field() {
  local key="$1" path="$2"
  grep -m1 "^${key}=" "$path" 2>/dev/null | cut -d= -f2- || true
}

extract_category() {
  local stderr_path="$1"
  local cat
  cat="$(extract_kv_field category "$stderr_path")"
  [[ -n "$cat" ]] && printf '%s' "$cat" || printf '%s' "$FAIL_UNKNOWN"
}

extract_session_limit_deadline() {
  extract_kv_field session_limit_deadline "$1"
}

# Only Claude may trigger a quota pause from this message; under Codex it may
# be text induced by the PR, not a CLI quota signal.
merge_role_payloads() {
  local harness="$1" out="$2" err="$3"
  shift 3
  MERGE_CATEGORY=""
  if python3 "$(dirname "${BASH_SOURCE[0]}")/merge_findings.py" --no-style --require-each-lens \
    "$@" >"$out" 2>"$err"; then
    return 0
  fi
  cat "$err" >&2
  MERGE_CATEGORY="$(extract_category "$err")"
  if [[ "$MERGE_CATEGORY" == session-limit && "$harness" != claude ]]; then
    log_info "ignoring a session-limit classification under ${harness}; failing the review without pausing polling"
    MERGE_CATEGORY=all-lenses-failed
  elif [[ "$MERGE_CATEGORY" == session-limit ]]; then
    STATUS_PAUSE_UNTIL="$(session_pause_write "$(extract_session_limit_deadline "$err")")"
    log_info "session limit hit, pausing polling until $(format_clock_time "$STATUS_PAUSE_UNTIL")"
  fi
  return 1
}
