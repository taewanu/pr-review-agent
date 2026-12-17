# shellcheck shell=bash

# Use the shell's SIGALRM exit status (128 + 14) for timeouts.
# shellcheck disable=SC2034  # consumed by reply-pr.sh / review-pr.sh
readonly TIMEOUT_EXIT=142

readonly TIMEOUT_POLL_INTERVAL="${TIMEOUT_POLL_INTERVAL:-5}"
readonly TIMEOUT_KILL_GRACE="${TIMEOUT_KILL_GRACE:-5}"

# Walk deepest first to limit replacement forks; an empty tree ends escalation.
process_tree() {
  local pid="$1" child
  for child in $(pgrep -P "$pid" 2>/dev/null); do
    process_tree "$child"
  done
  kill -0 "$pid" 2>/dev/null && printf '%s\n' "$pid"
  # An empty tree is the normal terminal case, not a failure: the callers run
  # under `set -e` and assign this in a command substitution.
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

# An epoch deadline counts suspend time. A separate watchdog lets the parent
# return as soon as its command exits; silence it so it doesn't hold the caller's pipe open.
#
# Walk descendants rather than enabling job control: a separate process group
# would stop terminal Ctrl-C reaching the job and break nested timeouts.
# Escalation also targets foreign groups with a member still in the tree.
run_with_timeout() {
  local secs="$1"
  shift
  # The +1 keeps the cap from firing before secs have passed, since `date +%s`
  # truncates and a deadline read late in one second would otherwise land early.
  local deadline=$(($(date +%s) + secs + 1))
  # Empty means the command ended on its own; the watchdog writes to it before
  # signalling. A flag file, not the exit status, because a command may die of
  # its own signal and must not be misreported as having hit the cap.
  local fired
  fired="$(mktemp -t pr-review-timeout.XXXXXX)"

  # Bash points async commands at /dev/null unless explicitly redirected.
  # Preserve stdin supplied to the function, including agent prompts.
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
    # TERM gives the agent time to flush output. Snapshot first: once a parent
    # dies, a fresh walk misses its reparented children.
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
    # The same +1 as the deadline, so the KILL never cuts the grace short.
    local grace=$(($(date +%s) + TIMEOUT_KILL_GRACE + 1))
    while :; do
      # The snapshot catches the re-parented; a fresh walk catches anything
      # spawned since. Neither alone is enough.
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
    # An orphan in a group is not among the survivors, so the walk ending says
    # nothing about it.
    for pgid in $groups; do
      kill -KILL -- "-$pgid" 2>/dev/null || true
    done
  ) >/dev/null 2>&1 &
  local watchdog=$!

  local rc=0
  # Suppress Bash's signal diagnostic; the caller logs a structured timeout.
  wait "$pid" 2>/dev/null || rc=$?
  if [[ -s "$fired" ]]; then
    # Wait for escalation: the direct child may already have exited on TERM
    # while its descendants still need to be killed.
    wait "$watchdog" 2>/dev/null || true
  else
    kill "$watchdog" 2>/dev/null || true
    wait "$watchdog" 2>/dev/null || true
  fi

  [[ -s "$fired" ]] && rc="$TIMEOUT_EXIT"
  rm -f "$fired"
  return "$rc"
}

# Cap the whole PR, including network calls, slot waits, and resolution, not
# just agent calls. Budget for parallel lenses sharing the slot pool rather
# than their sequential sum; contended runs can retry instead of waiting forever.
# After the reviewed SHA is recorded, a timeout leaves unfinished resolution
# for the next push, so the serial resolution leg has its own caps.
readonly PER_PR_TIMEOUT="${PER_PR_TIMEOUT:-1800}"

# Bound the whole dispatch so a hung network step cannot wedge the polling loop.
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

# Let Git abort stalled HTTPS promptly so ordinary cleanup runs. The outer
# PR watchdog covers transports and calls these Git settings cannot reach.
arm_git_stall_timeout() {
  export GIT_HTTP_LOW_SPEED_LIMIT="${GIT_HTTP_LOW_SPEED_LIMIT:-1000}"
  export GIT_HTTP_LOW_SPEED_TIME="${GIT_HTTP_LOW_SPEED_TIME:-30}"
}
