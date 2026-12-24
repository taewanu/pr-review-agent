# shellcheck shell=bash

_state_dir() {
  printf '%s' "${PR_REVIEW_STATE_DIR:-$HOME/.pr-review-agent}"
}

log_route_ledger_rollup() {
  local ledger total prose spent unknown
  ledger="$(_state_dir)/route-observations.jsonl"
  [[ -r "$ledger" ]] || return 0
  total="$(grep -c . "$ledger" 2>/dev/null || printf 0)"
  [[ "$total" -gt 0 ]] || return 0
  prose="$(grep -c '"verdict":"prose-only"' "$ledger" 2>/dev/null || printf 0)"
  # A null cost is unknown, not free, so it is counted apart rather than summed.
  read -r spent unknown < <(awk -F'"cost_usd":' '/"verdict":"prose-only"/ {
      if ($2 ~ /^null/) unknown++; else sum += $2 + 0
    } END { printf "%.2f %d\n", sum, unknown }' "$ledger")
  ((unknown == 0)) || spent="${spent} (cost unknown for ${unknown} of them)"
  log_info "routing ledger (#219): ${prose}/${total} reviews were prose-only, \$${spent} spent on them"
}

# Persist measurements even for foreground runs, but don't fail the review over an unwritable ledger.
record_route_observation() {
  local pr="$1" sha="$2" verdict="$3" cost="$4" dir ledger cost_json="null"
  dir="$(_state_dir)"
  [[ -d "$dir" ]] || return 0
  ledger="$dir/route-observations.jsonl"
  # Dedup retries by SHA; this can undercount a later retry's cost.
  if [[ -r "$ledger" ]] && grep -Fq "\"sha\":\"${sha}\"" "$ledger" 2>/dev/null; then
    return 0
  fi
  if [[ "$cost" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
    cost_json="$cost"
  fi
  jq -cn \
    --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --arg pr "$pr" \
    --arg sha "$sha" \
    --arg verdict "$verdict" \
    --argjson cost "$cost_json" \
    '{ts: $ts, pr: $pr, sha: $sha, verdict: $verdict, cost_usd: $cost}' \
    >>"$ledger" 2>/dev/null || true
}

# Keep cost-analysis data local and separate from the public review token total.
record_usage_observation() {
  local sidecar="$1" harness="$2" model="$3" role="$4" dir dry_arg=""
  [[ -n "${PR_URL:-}" && -n "${HEAD_OID:-}" && -f "$sidecar" ]] || return 0
  dir="$(_state_dir)"
  [[ -d "$dir" && ! -L "$dir" ]] || return 0
  [[ "${DRY_RUN:-0}" != 1 ]] || dry_arg=--dry-run
  python3 "$(dirname "${BASH_SOURCE[0]}")/usage_observation.py" \
    "$dir/usage-observations.jsonl" "$sidecar" \
    --harness "$harness" --model "$model" --role "$role" \
    --pr "$PR_URL" --sha "$HEAD_OID" ${dry_arg:+"$dry_arg"} 2>/dev/null || true
}

_state_path() {
  printf '%s/%s-%s-%s.json' "$(_state_dir)" "$1" "$2" "$3"
}

_pr_lock_key() {
  printf '%s-%s-%s' "$1" "$2" "$3" | LC_ALL=C tr '[:upper:]' '[:lower:]'
}

resolution_pending_path() {
  printf '%s/%s.resolution-pending.json' "$(_state_dir)" "$(_pr_lock_key "$1" "$2" "$3")"
}

state_read() {
  local path
  path="$(_state_path "$1" "$2" "$3")"
  if [[ -r "$path" ]]; then
    cat "$path"
  else
    printf '{}\n'
  fi
}

# Rename atomically so concurrent ticks cannot observe a partial state file.
state_write() {
  local owner="$1" repo="$2" pr="$3" sha="$4" review_id="$5"
  local dir path tmp ts
  dir="$(_state_dir)"
  path="$(_state_path "$owner" "$repo" "$pr")"
  ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
  mkdir -p "$dir"
  tmp="$(mktemp "$dir/.pr-review-state.XXXXXX")"
  if ! jq -n \
    --arg sha "$sha" \
    --argjson review_id "$review_id" \
    --arg ts "$ts" \
    '{last_reviewed_sha: $sha, review_id: $review_id, ts_iso: $ts}' \
    >"$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  mv "$tmp" "$path"
}

# Serialize manual and daemon runs so they cannot double-post. Use noclobber
# instead of flock on macOS; write the PID and epoch in one redirect.
_lock_path() {
  printf '%s/%s.lock' "$(_state_dir)" "$(_pr_lock_key "$1" "$2" "$3")"
}

_write_file_noclobber() {
  local path="$1" content="$2"
  (
    set -o noclobber
    printf '%s\n' "$content" >"$path"
  ) 2>/dev/null
}

acquire_pr_lock() {
  local owner="$1" repo="$2" pr="$3"
  local dir lockfile stale holder created now
  dir="$(_state_dir)"
  mkdir -p "$dir"
  lockfile="$(_lock_path "$owner" "$repo" "$pr")"
  stale="${PR_REVIEW_LOCK_STALE_SECONDS:-1800}"
  if _write_file_noclobber "$lockfile" "$$ $(date +%s)"; then
    printf '%s\n' "$lockfile"
    return 0
  fi
  # An empty lock may be mid-write; only reclaim dead or stale holders.
  read -r holder created <"$lockfile" 2>/dev/null || true
  now="$(date +%s)"
  if { [[ -n "$holder" ]] && ! kill -0 "$holder" 2>/dev/null; } ||
    { [[ -n "$created" ]] && ((now - created > stale)); }; then
    rm -f "$lockfile"
    if _write_file_noclobber "$lockfile" "$$ $(date +%s)"; then
      printf '%s\n' "$lockfile"
      return 0
    fi
  fi
  return 1
}

release_pr_lock() {
  local lockfile="${1:-}"
  [[ -n "$lockfile" ]] && rm -f "$lockfile"
  return 0
}

_daemon_pid_path() {
  printf '%s/daemon.pid' "$(_state_dir)"
}

_heartbeat_path() {
  printf '%s/daemon.heartbeat' "$(_state_dir)"
}

acquire_daemon_singleton() {
  local dir pidfile holder
  dir="$(_state_dir)"
  mkdir -p "$dir"
  pidfile="$(_daemon_pid_path)"
  if _write_file_noclobber "$pidfile" "$$"; then
    printf '%s\n' "$pidfile"
    return 0
  fi
  # An empty pidfile can belong to a live holder mid-write.
  read -r holder <"$pidfile" 2>/dev/null || true
  if [[ -n "$holder" ]] && ! kill -0 "$holder" 2>/dev/null; then
    rm -f "$pidfile"
    if _write_file_noclobber "$pidfile" "$$"; then
      printf '%s\n' "$pidfile"
      return 0
    fi
  fi
  return 1
}

release_daemon_singleton() {
  local pidfile="${1:-}"
  [[ -n "$pidfile" ]] && rm -f "$pidfile"
  return 0
}

write_heartbeat() {
  local dir hb tmp
  dir="$(_state_dir)"
  hb="$(_heartbeat_path)"
  mkdir -p "$dir"
  tmp="$(mktemp "$dir/.heartbeat.XXXXXX")" || return 1
  if printf '%s\n' "$(date +%s)" >"$tmp"; then
    mv "$tmp" "$hb"
  else
    rm -f "$tmp"
    return 1
  fi
}

review_pause_scope() {
  printf 'review-%s-%s+%s-%s-%s' "$@" | LC_ALL=C tr '[:upper:]' '[:lower:]'
}

_session_pause_path() {
  printf '%s/session-pause%s.epoch' "$(_state_dir)" "${1:+-$1}"
}

# Bound both retry storms and overshoot when the quota reset time is unreadable.
SESSION_PAUSE_FALLBACK_SECONDS="${SESSION_PAUSE_FALLBACK_SECONDS:-3600}"

session_pause_write() {
  local deadline="${1:-}"
  if ! [[ "$deadline" =~ ^[0-9]+$ ]]; then
    deadline="$(($(date +%s) + SESSION_PAUSE_FALLBACK_SECONDS))"
  fi
  mkdir -p "$(_state_dir)" || return 1
  python3 "$(dirname "${BASH_SOURCE[0]}")/session_pause.py" "$(_session_pause_path "${2:-}")" "$deadline"
}

session_pause_active() {
  local path deadline now
  path="$(_session_pause_path "${2:-}")"
  [[ -r "$path" ]] || return 1
  read -r deadline <"$path" 2>/dev/null || deadline=""
  now="$(date +%s)"
  if [[ "$deadline" =~ ^[0-9]+$ && "$deadline" -gt "$now" ]]; then
    printf '%s\n' "$deadline"
    return 0
  fi
  [[ "${1:-}" != --read-only ]] || return 1
  python3 "$(dirname "${BASH_SOURCE[0]}")/session_pause.py" "$path"
}

# Fall back across BSD and GNU date, then keep the raw epoch rather than drop the log.
format_clock_time() {
  date -r "$1" '+%H:%M' 2>/dev/null ||
    date -d "@$1" '+%H:%M' 2>/dev/null ||
    printf '%s' "$1"
}
