# shellcheck shell=bash

# Keep per-PR state as a fallback when the reviews API cannot supply a sentinel.
_state_dir() {
  printf '%s' "${PR_REVIEW_STATE_DIR:-$HOME/.pr-review-agent}"
}

# Show the routing rollup at startup so an operator sees it without checking
# an extra file or watching the prior foreground run.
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

# Persist measurements because a foreground run has no log file to inspect later.
# An unwritable ledger must not fail a review that otherwise succeeded.
record_route_observation() {
  local pr="$1" sha="$2" verdict="$3" cost="$4" dir ledger
  dir="$(_state_dir)"
  [[ -d "$dir" ]] || return 0
  ledger="$dir/route-observations.jsonl"
  # Keep the first record per SHA so retrying a failed tick can't inflate the
  # prose-only share. This can undercount the cost if a later retry succeeds.
  if [[ -r "$ledger" ]] && grep -q "\"sha\":\"${sha}\"" "$ledger" 2>/dev/null; then
    return 0
  fi
  printf '{"ts":"%s","pr":"%s","sha":"%s","verdict":"%s","cost_usd":%s}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$pr" "$sha" "$verdict" "${cost:-null}" \
    >>"$ledger" 2>/dev/null || true
}

_state_path() {
  printf '%s/%s-%s-%s.json' "$(_state_dir)" "$1" "$2" "$3"
}

# Missing state is normal on a first review, not an error.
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
  printf '%s/%s-%s-%s.lock' "$(_state_dir)" "$1" "$2" "$3"
}

acquire_pr_lock() {
  local owner="$1" repo="$2" pr="$3"
  local dir lockfile stale holder created now
  dir="$(_state_dir)"
  mkdir -p "$dir"
  lockfile="$(_lock_path "$owner" "$repo" "$pr")"
  stale="${PR_REVIEW_LOCK_STALE_SECONDS:-1800}"
  if (
    set -o noclobber
    printf '%s %s\n' "$$" "$(date +%s)" >"$lockfile"
  ) 2>/dev/null; then
    printf '%s\n' "$lockfile"
    return 0
  fi
  # Held. Reclaim only if the holder is gone or the lock outlived the stale
  # window; an empty read (a lock mid-acquisition) counts as live. The
  # reclaim-then-recreate races if two runs hit the same stale lock at once,
  # acceptable since that only follows a prior holder's crash.
  read -r holder created <"$lockfile" 2>/dev/null || true
  now="$(date +%s)"
  if { [[ -n "$holder" ]] && ! kill -0 "$holder" 2>/dev/null; } ||
    { [[ -n "$created" ]] && ((now - created > stale)); }; then
    rm -f "$lockfile"
    if (
      set -o noclobber
      printf '%s %s\n' "$$" "$(date +%s)" >"$lockfile"
    ) 2>/dev/null; then
      printf '%s\n' "$lockfile"
      return 0
    fi
  fi
  return 1
}

# Accept an empty path so early-exit cleanup can call this unconditionally.
release_pr_lock() {
  local lockfile="${1:-}"
  [[ -n "$lockfile" ]] && rm -f "$lockfile"
  return 0
}

# Prevent foreground and background loops from dispatching duplicate ticks.
# Reclaim only dead holders: a healthy daemon is deliberately long-lived.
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
  if (
    set -o noclobber
    printf '%s\n' "$$" >"$pidfile"
  ) 2>/dev/null; then
    printf '%s\n' "$pidfile"
    return 0
  fi
  # Held. Reclaim only if the holder is gone; an empty read (a pidfile
  # mid-write) counts as live and is left alone.
  read -r holder <"$pidfile" 2>/dev/null || true
  if [[ -n "$holder" ]] && ! kill -0 "$holder" 2>/dev/null; then
    rm -f "$pidfile"
    if (
      set -o noclobber
      printf '%s\n' "$$" >"$pidfile"
    ) 2>/dev/null; then
      printf '%s\n' "$pidfile"
      return 0
    fi
  fi
  return 1
}

# Accept an empty path so early-exit cleanup can call this unconditionally.
release_daemon_singleton() {
  local pidfile="${1:-}"
  [[ -n "$pidfile" ]] && rm -f "$pidfile"
  return 0
}

# A stale heartbeat detects either a dead loop or a wedged tick.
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

# Persist quota backoff so it survives the review process and daemon restarts.
_session_pause_path() {
  printf '%s/session-pause.epoch' "$(_state_dir)"
}

# Fallback pause when merge_findings.py could not resolve a reset time from the
# sentinel. One hour bounds both errors: it collapses a retry storm that
# otherwise runs every cycle for hours, while a pause that overshoots an
# already-passed reset costs at most one hour of review latency. Overridable
# like every other tunable in this file.
SESSION_PAUSE_FALLBACK_SECONDS="${SESSION_PAUSE_FALLBACK_SECONDS:-3600}"

session_pause_write() {
  local deadline="${1:-}"
  if ! [[ "$deadline" =~ ^[0-9]+$ ]]; then
    deadline="$(($(date +%s) + SESSION_PAUSE_FALLBACK_SECONDS))"
  fi
  mkdir -p "$(_state_dir)"
  printf '%s\n' "$deadline" >"$(_session_pause_path)"
  printf '%s\n' "$deadline"
}

# Clear unreadable or expired deadlines so stale state can't wedge polling.
session_pause_active() {
  local path deadline now
  path="$(_session_pause_path)"
  [[ -r "$path" ]] || return 1
  read -r deadline <"$path" 2>/dev/null || deadline=""
  now="$(date +%s)"
  if [[ "$deadline" =~ ^[0-9]+$ && "$deadline" -gt "$now" ]]; then
    printf '%s\n' "$deadline"
    return 0
  fi
  rm -f "$path"
  return 1
}

# Fall back across BSD and GNU date, then keep the raw epoch rather than drop the log.
format_clock_time() {
  date -r "$1" '+%H:%M' 2>/dev/null ||
    date -d "@$1" '+%H:%M' 2>/dev/null ||
    printf '%s' "$1"
}
