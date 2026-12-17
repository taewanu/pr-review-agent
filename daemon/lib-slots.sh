# shellcheck shell=bash

# Keep slots on disk so concurrent review processes share the same agent cap.
# Unlike the per-PR lock, slot contention waits rather than skipping the PR.
_slot_path() {
  printf '%s/claude-slot-%s.lock' "$(_state_dir)" "$1"
}

_try_claim_slot() {
  local slot="$1" path stale holder created now
  path="$(_slot_path "$slot")"
  if (
    set -o noclobber
    printf '%s %s\n' "$$" "$(date +%s)" >"$path"
  ) 2>/dev/null; then
    printf '%s\n' "$path"
    return 0
  fi
  stale="${CLAUDE_SLOT_STALE_SECONDS:-1800}"
  read -r holder created <"$path" 2>/dev/null || true
  now="$(date +%s)"
  if { [[ -n "$holder" ]] && ! kill -0 "$holder" 2>/dev/null; } ||
    { [[ -n "$created" ]] && ((now - created > stale)); }; then
    rm -f "$path"
    if (
      set -o noclobber
      printf '%s %s\n' "$$" "$(date +%s)" >"$path"
    ) 2>/dev/null; then
      printf '%s\n' "$path"
      return 0
    fi
  fi
  return 1
}

readonly CLAUDE_SLOT_POOL_CEILING=16

# Degrade inside a live review rather than aborting it. Zero slots would spin
# forever, so treat zero as invalid rather than allowing an empty pool.
_slot_pool_size() {
  local raw="${CLAUDE_SLOT_POOL_SIZE:-3}" size
  if [[ "$raw" =~ ^[0-9]+$ ]] && ((10#$raw >= 1)); then
    size=$((10#$raw))
  else
    log_info "claude-slot: ignoring invalid CLAUDE_SLOT_POOL_SIZE='${raw}', using default 3"
    size=3
  fi
  if ((size > CLAUDE_SLOT_POOL_CEILING)); then
    log_info "claude-slot: clamping CLAUDE_SLOT_POOL_SIZE=${size} to ceiling ${CLAUDE_SLOT_POOL_CEILING}"
    size=$CLAUDE_SLOT_POOL_CEILING
  fi
  printf '%s\n' "$size"
}

# The caller's PR watchdog bounds the wait. Report contention separately from
# agent work, on stderr so command substitution captures only the slot path.
acquire_claude_slot() {
  local label="${1:-}" dir pool_size poll_interval i slot_path start_ts waited suffix polled=0
  dir="$(_state_dir)"
  mkdir -p "$dir"
  pool_size="$(_slot_pool_size)"
  poll_interval="${CLAUDE_SLOT_POLL_SECONDS:-2}"
  start_ts="$(date +%s)"
  while true; do
    i=1
    while ((i <= pool_size)); do
      if slot_path="$(_try_claim_slot "$i")"; then
        if [[ -n "$label" ]]; then
          suffix=""
          # Check whether polling blocked: a seconds boundary can make an immediate
          # claim look like a one-second wait.
          if ((polled)); then
            waited=$(($(date +%s) - start_ts))
            suffix=" (waited ${waited}s)"
          fi
          log_info "${label}: acquired 1 of ${pool_size} slots${suffix}"
        fi
        printf '%s\n' "$slot_path"
        return 0
      fi
      i=$((i + 1))
    done
    polled=1
    sleep "$poll_interval"
  done
}

release_claude_slot() {
  local lockfile="${1:-}" expected_owner="${2:-}" holder
  [[ -n "$lockfile" ]] || return 0
  if [[ -n "$expected_owner" ]]; then
    { read -r holder _ <"$lockfile"; } 2>/dev/null || return 0
    [[ "$holder" == "$expected_owner" ]] || return 0
  fi
  rm -f "$lockfile"
  return 0
}
