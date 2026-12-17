# shellcheck shell=bash

# shellcheck disable=SC2034  # consumed by reply-pr.sh / review-pr.sh
readonly TIMEOUT_EXIT=142

readonly TIMEOUT_POLL_INTERVAL="${TIMEOUT_POLL_INTERVAL:-5}"
readonly TIMEOUT_KILL_GRACE="${TIMEOUT_KILL_GRACE:-5}"

process_tree() {
  local pid="$1" child
  for child in $(pgrep -P "$pid" 2>/dev/null); do
    process_tree "$child"
  done
  kill -0 "$pid" 2>/dev/null && printf '%s\n' "$pid"
  # An empty tree is normal, even under errexit.
  return 0
}

live_pids() {
  local pid
  for pid in "$@"; do
    kill -0 "$pid" 2>/dev/null && printf '%s\n' "$pid"
  done | sort -u
  return 0
}

# A foreign group can reach a double-forked orphan if another member is still in the tree.
foreign_groups() {
  local own pid pgid
  own="$(ps -o pgid= -p $$ | tr -d ' ')"
  for pid in "$@"; do
    pgid="$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ')" || continue
    [[ -n "$pgid" && "$pgid" -gt 1 && "$pgid" != "$own" ]] && printf '%s\n' "$pgid"
  done | sort -u
  return 0
}

# Freeze processes before signalling so they cannot fork replacements between kills.
kill_with_groups() {
  local pgid groups
  kill -STOP "$@" 2>/dev/null || true
  groups="$(foreign_groups "$@")"
  for pgid in $groups; do
    kill -KILL -- "-$pgid" 2>/dev/null || true
  done
  kill -KILL "$@" 2>/dev/null || true
}

# Use wall time across suspend. Separate process groups break terminal Ctrl-C and nested timeouts.
run_with_timeout() {
  local secs="$1"
  shift
  # Round up because date +%s truncates wall time.
  local deadline=$(($(date +%s) + secs + 1))
  # A command can die of its own signal; a flag distinguishes watchdog timeouts.
  local fired
  fired="$(mktemp -t pr-review-timeout.XXXXXX)"

  # Bash replaces async stdin with /dev/null unless it's redirected.
  "$@" 0<&0 &
  local pid=$!

  (
    local now remaining
    while :; do
      now="$(date +%s)"
      [[ "$now" -ge "$deadline" ]] && break
      kill -0 "$pid" 2>/dev/null || exit 0
      remaining=$((deadline - now))
      [[ "$remaining" -gt "$TIMEOUT_POLL_INTERVAL" ]] && remaining="$TIMEOUT_POLL_INTERVAL"
      sleep "$remaining"
    done
    kill -0 "$pid" 2>/dev/null || exit 0
    printf 1 >"$fired"
    # Snapshot before the parent can exit and reparent its children.
    local victims survivors groups pgid
    victims="$(process_tree "$pid")"
    if [[ "${TIMEOUT_KILL_GROUPS:-0}" -eq 1 ]]; then
      # shellcheck disable=SC2086  # word splitting is the point: one pid per arg
      kill_with_groups $victims
      exit 0
    fi
    # shellcheck disable=SC2086
    groups="$(foreign_groups $victims)"
    # shellcheck disable=SC2086
    kill -TERM $victims 2>/dev/null || true
    for pgid in $groups; do
      kill -TERM -- "-$pgid" 2>/dev/null || true
    done
    local grace=$(($(date +%s) + TIMEOUT_KILL_GRACE + 1))
    while :; do
      # The snapshot covers reparented children; a fresh walk finds later forks.
      # shellcheck disable=SC2046,SC2086
      survivors="$(live_pids $victims $(process_tree "$pid"))"
      [[ -z "$survivors" ]] && break
      if [[ "$(date +%s)" -ge "$grace" ]]; then
        # shellcheck disable=SC2086
        kill -KILL $survivors 2>/dev/null || true
        break
      fi
      sleep 1
      victims="$survivors"
    done
    # The walk can't see orphans, but their process groups can still be signalled.
    for pgid in $groups; do
      kill -KILL -- "-$pgid" 2>/dev/null || true
    done
  ) >/dev/null 2>&1 &
  local watchdog=$!

  local rc=0
  wait "$pid" 2>/dev/null || rc=$?
  if [[ -s "$fired" ]]; then
    # Wait for escalation even if the direct child exits before its descendants.
    wait "$watchdog" 2>/dev/null || true
  else
    kill "$watchdog" 2>/dev/null || true
    wait "$watchdog" 2>/dev/null || true
  fi

  [[ -s "$fired" ]] && rc="$TIMEOUT_EXIT"
  rm -f "$fired"
  return "$rc"
}

# Budget for parallel lenses, not their sum. Resolution after recording the SHA needs separate caps.
readonly PER_PR_TIMEOUT="${PER_PR_TIMEOUT:-1800}"

run_with_pr_timeout() {
  local category="$1" url="$2" sha="$3"
  shift 3
  local rc=0
  run_with_timeout "$PER_PR_TIMEOUT" "$@" || rc=$?
  if [[ "$rc" -eq "$TIMEOUT_EXIT" ]]; then
    log_failure "${category}-timeout" "$url" "$sha" "per-PR step exceeded ${PER_PR_TIMEOUT}s"
  fi
  return "$rc"
}

# Git's stall settings don't cover every transport; the PR watchdog does.
arm_git_stall_timeout() {
  export GIT_HTTP_LOW_SPEED_LIMIT="${GIT_HTTP_LOW_SPEED_LIMIT:-1000}"
  export GIT_HTTP_LOW_SPEED_TIME="${GIT_HTTP_LOW_SPEED_TIME:-30}"
}
