#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/lib.sh"
REPO_ROOT="$SCRIPT_DIR/.."

# Skip before network calls during quota backoff: every lens would fail, and
# retrying would only rewrite the same status. A deliberate skip is not an error.
if PAUSE_UNTIL="$(session_pause_active)"; then
  log_info "session limit pause active, polling resumes at $(format_clock_time "$PAUSE_UNTIL")"
  exit 0
fi

for cmd in gh jq python3 openssl curl; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    log_err "missing '$cmd' on PATH"
    exit 1
  fi
done
if [[ ! -r "$APP_KEY_PATH" ]]; then
  log_err "App private key not readable at $APP_KEY_PATH — place it there or set APP_KEY_PATH (ADR 0036)"
  exit 1
fi

CONFIG_ERR="$(mktemp -t pr-review-poll-config.XXXXXX)"
# Record outcomes in workers so the summary doesn't need another GitHub query.
CYCLE_OUTCOME_DIR="$(mktemp -d -t pr-review-cycle.XXXXXX)"
trap 'rm -f "$CONFIG_ERR"; rm -rf "$CYCLE_OUTCOME_DIR"' EXIT

# Persist the idle streak because each polling cycle runs in a fresh process.
IDLE_FILE="$(_state_dir)/idle.count"
PRIOR_IDLE=0
if [[ -r "$IDLE_FILE" ]]; then
  read -r PRIOR_IDLE <"$IDLE_FILE" 2>/dev/null || PRIOR_IDLE=0
fi
[[ "$PRIOR_IDLE" =~ ^[0-9]+$ ]] || PRIOR_IDLE=0
CYCLE_TTY=0
if [[ -t 2 ]]; then
  CYCLE_TTY=1
fi
if [[ "$PRIOR_IDLE" -ge 1 ]]; then
  _LOG_QUIET=1
fi
CYCLE_DID_WORK=0

# Finish an in-place idle line before printing new output, or the lines will join.
IDLE_LINE_PENDING=0
if [[ "$_LOG_QUIET" -eq 1 && "$CYCLE_TTY" -eq 1 ]]; then
  IDLE_LINE_PENDING=1
fi
flush_idle_line() {
  if [[ "$IDLE_LINE_PENDING" -eq 1 ]]; then
    printf '\n' >&2
    IDLE_LINE_PENDING=0
  fi
}

log_step "loading config"
if ! CONFIG="$(python3 "$SCRIPT_DIR/load_config.py" "$REPO_ROOT" 2>"$CONFIG_ERR")"; then
  cat "$CONFIG_ERR" >&2
  category="$(grep -m1 '^category=' "$CONFIG_ERR" | cut -d= -f2 || true)"
  log_failure "${category:-$FAIL_UNKNOWN}" "" "" "config load failed"
  exit 1
fi

REPOS=()
while IFS= read -r r; do REPOS+=("$r"); done < <(jq -r '.repos[]' <<<"$CONFIG")
GITHUB_APP_ID="$(jq -r '.github_app_id' <<<"$CONFIG")"
OPT_OUT_LABEL="$(jq -r '.opt_out_label' <<<"$CONFIG")"
MAX_PARALLEL="$(jq -r '.max_parallel' <<<"$CONFIG")"

log_info "watched: ${REPOS[*]} (app: $GITHUB_APP_ID, opt-out: ${OPT_OUT_LABEL:-disabled}, parallel: $MAX_PARALLEL)"

# Keep installations in a parallel array for Bash 3.2, which lacks associative
# arrays. An inconclusive probe must not be treated as proof the App is missing.
log_step "resolving App installations"
REPO_INSTALL_IDS=()
for ri in "${!REPOS[@]}"; do
  repo="${REPOS[$ri]}"
  if app_auth_init "${repo%%/*}" "${repo##*/}" "$GITHUB_APP_ID"; then
    REPO_INSTALL_IDS[ri]="$PRA_INSTALLATION_ID"
  else
    init_rc=$?
    REPO_INSTALL_IDS[ri]=""
    if [[ "$init_rc" -eq 1 ]]; then
      log_info "skipped (App not installed): $repo"
    else
      log_err "installation probe failed for $repo — skipping this cycle, will retry"
    fi
  fi
done

# Advance dedup state only on success so failed reviews retry. Return zero so
# waiting for a failed worker doesn't abort the tick under set -e.
dispatch_review() {
  local owner="$1" repo_name="$2" pr_number="$3" head_sha="$4" pr_url="$5"
  shift 5
  if run_with_pr_timeout "review-dispatch" "$pr_url" "$head_sha" \
    bash "$SCRIPT_DIR/review-pr.sh" "$@"; then
    state_write "$owner" "$repo_name" "$pr_number" "$head_sha" 0
    printf 'ok\n' >"$CYCLE_OUTCOME_DIR/${owner}-${repo_name}-${pr_number}"
  else
    log_err "review failed for $pr_url: state untouched, will retry next tick"
    printf 'fail\n' >"$CYCLE_OUTCOME_DIR/${owner}-${repo_name}-${pr_number}"
  fi
  return 0
}

# macOS Bash 3.2 lacks wait -n; wait on workers in FIFO order. The cap spans repos
# because total concurrent agent load is the constraint.
review_pids=()
review_head=0

for ri in "${!REPOS[@]}"; do
  repo="${REPOS[$ri]}"
  # Warm the installation token here so calls in command substitutions reuse it.
  installation_id="${REPO_INSTALL_IDS[$ri]}"
  [[ -n "$installation_id" ]] || continue
  PRA_INSTALLATION_ID="$installation_id"
  app_auth_warm || {
    log_err "could not mint an App token for $repo — skipping this cycle"
    continue
  }

  log_step "polling $repo"
  if ! prs_json="$(run_with_app_token "$GITHUB_APP_ID" "$installation_id" \
    gh pr list --repo "$repo" --state open \
    --json number,headRefOid,isDraft,labels,url 2>/dev/null |
    jq 'sort_by(.number)')"; then
    log_err "cannot list PRs for $repo — skipping this repo"
    continue
  fi

  pr_count="$(jq 'length' <<<"$prs_json")"
  if [[ "$pr_count" -eq 0 ]]; then
    log_info "$repo: no open PRs"
    continue
  fi

  owner="${repo%%/*}"
  repo_name="${repo##*/}"

  while IFS= read -r pr_obj; do
    pr_number="$(jq -r '.number' <<<"$pr_obj")"
    head_sha="$(jq -r '.headRefOid' <<<"$pr_obj")"
    is_draft="$(jq -r '.isDraft' <<<"$pr_obj")"
    pr_url="$(jq -r '.url' <<<"$pr_obj")"

    if [[ "$is_draft" == "true" ]]; then
      log_info "skipped (draft): $pr_url"
      continue
    fi

    if [[ -n "$OPT_OUT_LABEL" ]]; then
      has_optout="$(jq --arg label "$OPT_OUT_LABEL" \
        '[.labels[]?.name] | any(. == $label)' <<<"$pr_obj")"
      if [[ "$has_optout" == "true" ]]; then
        log_info "skipped (opt-out label '$OPT_OUT_LABEL'): $pr_url"
        continue
      fi
    fi

    CYCLE_DID_WORK=1
    _LOG_QUIET=0
    flush_idle_line

    # Run replies regardless of SHA dedup. Keep this step in the foreground so
    # a reply cannot race the same PR's review when both edit or resolve threads.
    if ! run_with_pr_timeout "reply-dispatch" "$pr_url" "$head_sha" \
      bash "$SCRIPT_DIR/reply-pr.sh" --app-id "$GITHUB_APP_ID" "$pr_url"; then
      log_err "reply check failed for $pr_url — continuing to review step"
    fi

    # Fall back to local state if the reviews API can't supply the sentinel.
    last_sha=""
    if sentinel_sha="$(discover_sentinel_sha "$owner" "$repo_name" "$pr_number" "$PRA_BOT_LOGIN_REST")"; then
      last_sha="$sentinel_sha"
    else
      sentinel_rc=$?
      state="$(state_read "$owner" "$repo_name" "$pr_number")"
      last_sha="$(jq -r '.last_reviewed_sha // empty' <<<"$state")"
      # Retry next tick instead of assuming this is the first review when both sources fail.
      if [[ "$sentinel_rc" -eq 2 && -z "$last_sha" ]]; then
        log_info "skipped (discovery API down, no state fallback): $pr_url"
        continue
      fi
    fi
    if [[ -n "$last_sha" && "$head_sha" == "$last_sha" ]]; then
      log_info "skipped (same SHA ${head_sha:0:12}): $pr_url"
      continue
    fi

    log_info "reviewing: $pr_url (HEAD ${head_sha:0:12})"
    review_args=(--app-id "$GITHUB_APP_ID")
    if [[ -n "$last_sha" ]]; then
      review_args+=(--last-sha "$last_sha")
    fi
    review_args+=("$pr_url")
    dispatch_review "$owner" "$repo_name" "$pr_number" "$head_sha" \
      "$pr_url" "${review_args[@]}" &
    review_pids+=($!)
    if ((${#review_pids[@]} - review_head >= MAX_PARALLEL)); then
      wait "${review_pids[review_head]}" || true
      review_head=$((review_head + 1))
    fi
  done < <(jq -c '.[]' <<<"$prs_json")
done

# Drain workers so their state writes land before the next cycle.
wait

if [[ "$CYCLE_DID_WORK" -eq 1 ]]; then
  # Guard grep so an empty outcome directory doesn't abort under pipefail.
  rm -f "$IDLE_FILE" 2>/dev/null || true
  ok_n=$({ grep -lx ok "$CYCLE_OUTCOME_DIR"/* 2>/dev/null || true; } | wc -l | tr -d ' ')
  fail_n=$({ grep -lx fail "$CYCLE_OUTCOME_DIR"/* 2>/dev/null || true; } | wc -l | tr -d ' ')
  reviewed_n=$((ok_n + fail_n))
  repo_n=${#REPOS[@]}
  repo_noun="repos"
  if [[ "$repo_n" -eq 1 ]]; then
    repo_noun="repo"
  fi
  cycle_summary="cycle done · ${repo_n} ${repo_noun}"
  if [[ "$reviewed_n" -gt 0 ]]; then
    cycle_summary="${cycle_summary} · ${reviewed_n} reviewed"
    if [[ "$fail_n" -gt 0 ]]; then
      cycle_summary="${cycle_summary} · ${fail_n} failed"
    fi
  fi
  log_step "$cycle_summary"
else
  NEW_IDLE=$((PRIOR_IDLE + 1))
  mkdir -p "$(_state_dir)"
  printf '%s\n' "$NEW_IDLE" >"$IDLE_FILE" 2>/dev/null || true
  if [[ "$PRIOR_IDLE" -lt 1 ]]; then
    log_step "cycle done · no open PRs"
  elif [[ "$CYCLE_TTY" -eq 1 ]]; then
    printf '\r\033[K[pr-review-agent] ◷ idle · no open PRs (×%d)' "$NEW_IDLE" >&2
  fi
fi
