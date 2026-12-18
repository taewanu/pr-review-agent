#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/lib.sh"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ $# -gt 1 || ($# -eq 1 && "$1" != --dry-run) ]]; then
  log_err "usage: run.sh [--dry-run]"
  exit 1
fi

poll_interval="$(resolve_tunable POLL_INTERVAL_SECONDS "$REPO_ROOT/.env")"
poll_interval="${poll_interval:-300}"
if ! [[ "$poll_interval" =~ ^[0-9]+$ ]] || [[ "$poll_interval" -lt 1 ]]; then
  log_err "POLL_INTERVAL_SECONDS is not a positive integer ($poll_interval)"
  exit 1
fi

# Treat a live singleton as a deliberate skip. Register cleanup only after
# acquiring the lock so a skipped run cannot remove the live holder's pidfile.
if ! PIDFILE="$(acquire_daemon_singleton)"; then
  log_err "another pr-review loop is already running (pidfile $(_daemon_pid_path)) — exiting"
  exit 0
fi
cleanup() { release_daemon_singleton "$PIDFILE"; }
trap cleanup EXIT
trap 'exit 0' INT TERM

offer_model_setup "$REPO_ROOT/.env" || exit 1

warn_env_drift "$REPO_ROOT/.env" "$REPO_ROOT/templates/.env.example"

# Report missing installations once at boot. A transient probe failure must
# not turn a KeepAlive restart into a loop.
app_id="$(resolve_tunable GITHUB_APP_ID "$REPO_ROOT/.env")"
repos_raw="$(resolve_tunable REPOS "$REPO_ROOT/.env")"
if [[ -n "$app_id" && -n "$repos_raw" ]]; then
  # shellcheck disable=SC2086  # deliberate word-split over the space-separated list
  discover_missing_installations "$app_id" $repos_raw >/dev/null || true
fi

log_info "polling loop up (pid $$, interval ${poll_interval}s, driver=run.sh per ADR 0009)"
if [[ $# -eq 1 ]]; then
  log_info "dry run: no reviews, replies, or checks will be posted to GitHub"
fi
log_route_ledger_rollup
while true; do
  write_heartbeat || log_err "heartbeat write failed"
  bash "$SCRIPT_DIR/poll.sh" "$@" || log_err "poll cycle exited non-zero — continuing"
  sleep "$poll_interval"
done
