#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/lib.sh"
REPO_ROOT="$SCRIPT_DIR/.."

dry_run=0
if [[ $# -eq 1 && "$1" == --dry-run ]]; then
  dry_run=1
elif [[ $# -ne 0 ]]; then
  log_err "usage: poll.sh [--dry-run]"
  exit 1
fi

if PAUSE_UNTIL="$(session_pause_active)"; then
  log_info "session limit pause active, polling resumes at $(format_clock_time "$PAUSE_UNTIL")"
  exit 0
fi

require_commands gh jq python3 openssl curl || exit 1
require_app_key || exit 1

CONFIG_ERR="$(mktemp -t pr-review-poll-config.XXXXXX)"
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
  category="$(extract_category "$CONFIG_ERR")"
  log_failure "$category" "" "" "config load failed"
  exit 1
fi

REPOS=()
while IFS= read -r r; do REPOS+=("$r"); done < <(jq -r '.repos[]' <<<"$CONFIG")
GITHUB_APP_ID="$(jq -r '.github_app_id' <<<"$CONFIG")"
OPT_OUT_LABEL="$(jq -r '.opt_out_label' <<<"$CONFIG")"
MAX_PARALLEL="$(jq -r '.max_parallel' <<<"$CONFIG")"

log_info "watched: ${REPOS[*]} (app: $GITHUB_APP_ID, opt-out: ${OPT_OUT_LABEL:-disabled}, parallel: $MAX_PARALLEL)"

# Bash 3.2 lacks associative arrays; an inconclusive probe is not a missing installation.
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

# A failed worker must not advance dedup or abort polling under errexit.
dispatch_review() {
  local owner="$1" repo_name="$2" pr_number="$3" head_sha="$4" pr_url="$5"
  shift 5
  if PR_REVIEW_FROM_POLL=1 run_with_pr_timeout "review-dispatch" "$pr_url" "$head_sha" \
    bash "$SCRIPT_DIR/review-pr.sh" "$@"; then
    if [[ "$dry_run" -eq 0 ]]; then
      state_write "$owner" "$repo_name" "$pr_number" "$head_sha" 0
    fi
    printf 'ok\n' >"$CYCLE_OUTCOME_DIR/${owner}-${repo_name}-${pr_number}"
  else
    log_err "review failed for $pr_url: state untouched, will retry next tick"
    printf 'fail\n' >"$CYCLE_OUTCOME_DIR/${owner}-${repo_name}-${pr_number}"
  fi
  return 0
}

retry_review_resolutions() (
  local owner="$1" repo="$2" pr="$3" head_sha="$4" pr_url="$5"
  local lock work count meta head_repo pending pending_head current_head
  pending="$(resolution_pending_path "$owner" "$repo" "$pr")"
  [[ -f "$pending" ]] || return 0
  lock="$(acquire_pr_lock "$owner" "$repo" "$pr")" || return 0
  work=""
  trap 'release_pr_lock "$lock"; [[ -z "$work" ]] || rm -rf "$work"' EXIT
  [[ -f "$pending" ]] || return 0
  pending_head="$(jq -er '.head_sha' "$pending")" || return 1
  if [[ "$pending_head" != "$head_sha" ]]; then
    current_head="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
      --timeout "${GH_API_CALL_TIMEOUT:-90}" \
      gh api "repos/$owner/$repo/pulls/$pr" --jq .head.sha)" || return 1
    if [[ "$current_head" == "$head_sha" && "$current_head" =~ ^[0-9a-f]{40}$ ]]; then
      rm -f "$pending" || return 1
    fi
    return 0
  fi
  work="$(mktemp -d "$CYCLE_OUTCOME_DIR/.retry.XXXXXX")" || return 1
  fetch_open_review_threads "$owner" "$repo" "$pr" >"$work/threads" || return 1
  python3 "$SCRIPT_DIR/resolve_threads.py" select-retry --threads "$work/threads" \
    --operator "$PRA_BOT_LOGIN_GQL" --head-sha "$head_sha" --pending "$pending" >"$work/retry" || return 1
  if ! jq -e 'length > 0' "$work/retry" >/dev/null; then
    return 0
  fi
  count="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" --timeout "$PER_PR_TIMEOUT" \
    python3 "$SCRIPT_DIR/resolve_threads.py" act --retry "$work/retry" \
    --base-owner "$owner" --base-repo "$repo" --pr-number "$pr" --head-sha "$head_sha" \
    --pending "$pending")" || return 1
  if [[ "$count" != 0 ]]; then
    meta="$(derive_pr_metadata "$pr_url")" || return 1
    head_repo="$(jq -r '[.headRepositoryOwner.login, .headRepository.name] | join("/")' <<<"$meta")" || return 1
    _refresh_review_verdict "$owner" "$repo" "$pr" "$head_sha" "https://github.com/$head_repo"
  fi
)

dry_run_result_path() {
  local pr_url="$1" head_sha="$2" path
  [[ "$head_sha" =~ ^[0-9a-f]{40}$ ]] &&
    [[ "$pr_url" =~ ^https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)$ ]] || return 1
  path="$(_state_dir)/dry-run-results/${BASH_REMATCH[1]}/${BASH_REMATCH[2]}/$head_sha/latest"
  [[ "$path" == /* ]] || path="$PWD/${path#./}"
  [[ -f "$path/.pr-review-findings.json" ]] && printf '%s' "$path"
}

# Bash 3.2 lacks wait -n; wait in FIFO order.
review_pids=()
review_head=0

for ri in "${!REPOS[@]}"; do
  repo="${REPOS[$ri]}"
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

    if [[ "$dry_run" -eq 1 ]] && results_path="$(dry_run_result_path "$pr_url" "$head_sha")"; then
      log_info "skipped (dry run already reviewed ${head_sha:0:12}): $pr_url"
      pr_path="${pr_url#https://github.com/}"
      _LOG_UI_REVIEW="${pr_path%/pull/*}#$pr_number" _LOG_UI_RUN="$$" \
        ui_event dry-run-results --name skipped --message "$results_path"
      continue
    fi

    # Run replies in the foreground so they can't mutate a thread concurrently with its review.
    if [[ "$dry_run" -eq 0 ]] && ! run_with_pr_timeout "reply-dispatch" "$pr_url" "$head_sha" \
      bash "$SCRIPT_DIR/reply-pr.sh" --app-id "$GITHUB_APP_ID" "$pr_url"; then
      log_err "reply check failed for $pr_url — continuing to review step"
    fi

    if [[ "$dry_run" -eq 0 ]] &&
      ! retry_review_resolutions "$owner" "$repo_name" "$pr_number" "$head_sha" "$pr_url"; then
      log_info "resolution retry failed for $pr_url (non-fatal)"
    fi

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

    if PAUSE_UNTIL="$(session_pause_active --read-only)"; then
      log_info "session limit pause active, polling resumes at $(format_clock_time "$PAUSE_UNTIL")"
      break 2
    fi
    pause_scope="$(review_pause_scope "$dry_run" "$owner" "$repo_name" "$pr_number" "$head_sha")"
    if PAUSE_UNTIL="$(session_pause_active --read-only "$pause_scope")"; then
      log_info "skipped (quota until $(format_clock_time "$PAUSE_UNTIL")): $pr_url"
      continue
    fi
    log_info "reviewing: $pr_url (HEAD ${head_sha:0:12})"
    review_args=(--app-id "$GITHUB_APP_ID")
    if [[ "$dry_run" -eq 1 ]]; then
      review_args+=(--dry-run)
    fi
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
