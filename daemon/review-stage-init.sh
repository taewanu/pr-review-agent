# shellcheck shell=bash
# shellcheck disable=SC2034,SC2154

KEEP_SCRATCH=0
DRY_RUN=0
LAST_SHA=""
AT_SHA=""
REPLAY_BASE=""
REPLAY_SNAPSHOT=""
APP_ID=""
WORKFLOW_MODE=""
WORKFLOW_HEAD=""
FULL_SHA='^[0-9a-f]{40}$'
while [[ $# -gt 0 ]]; do
  case "$1" in
    --workflow-test | --workflow-live)
      if [[ -n "$WORKFLOW_MODE" ]]; then
        log_err "choose one workflow mode"
        exit 1
      fi
      WORKFLOW_MODE="${1#--workflow-}"
      shift
      if [[ "$WORKFLOW_MODE" == test ]]; then
        DRY_RUN=1
        KEEP_SCRATCH=1
      else
        if [[ ! "${1:-}" =~ $FULL_SHA ]]; then
          log_err "--workflow-live requires the current full PR head SHA"
          exit 1
        fi
        WORKFLOW_HEAD="$1"
        shift
      fi
      ;;
    --keep-scratch)
      KEEP_SCRATCH=1
      shift
      ;;
    --app-id)
      if [[ $# -lt 2 || "$2" == --workflow-* ]]; then
        log_err "--app-id requires a value"
        exit 1
      fi
      APP_ID="$2"
      shift 2
      ;;
    --at-sha)
      # Force dry-run: old commit findings can mis-anchor on the live PR.
      if [[ $# -lt 2 ]]; then
        log_err "--at-sha requires a value"
        exit 1
      fi
      # GitHub's SHA fetch needs a full object ID.
      if [[ ! "$2" =~ $FULL_SHA ]]; then
        log_err "--at-sha needs a full 40-character sha, got '$2'"
        exit 1
      fi
      AT_SHA="$2"
      DRY_RUN=1
      KEEP_SCRATCH=1
      shift 2
      ;;
    --base-sha)
      if [[ ! "${2:-}" =~ $FULL_SHA ]]; then
        log_err "--base-sha requires the full historical diff base SHA"
        exit 1
      fi
      REPLAY_BASE="$2"
      shift 2
      ;;
    --replay-snapshot)
      if [[ -z "${2:-}" || "$2" == -* ]]; then
        log_err "--replay-snapshot requires a local JSON file"
        exit 1
      fi
      REPLAY_SNAPSHOT="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      if [[ "${PR_REVIEW_FROM_POLL:-0}" != 1 ]]; then
        KEEP_SCRATCH=1
      fi
      shift
      ;;
    --last-sha)
      if [[ $# -lt 2 || "$2" == --workflow-* ]]; then
        log_err "--last-sha requires a value"
        exit 1
      fi
      LAST_SHA="$2"
      shift 2
      ;;
    -*)
      log_err "unknown flag: $1"
      exit 1
      ;;
    *)
      break
      ;;
  esac
done

if [[ $# -ne 1 ]]; then
  if (($# == 0)); then
    log_err 'missing PR URL'
  else
    printf -v extra_args ' %q' "${@:2}"
    log_err "$(($# - 1)) extra argument(s) after the PR URL:$extra_args"
  fi
  log_err "usage: review-pr.sh [--keep-scratch] [--dry-run] [--last-sha <sha>] <pr-url>"
  log_err "       review-pr.sh [--workflow-test] --at-sha <sha> (--base-sha <sha> | --replay-snapshot <file>) <pr-url>"
  log_err "       review-pr.sh (--workflow-test | --workflow-live <head-sha>) <pr-url>"
  printf 'Example: bash daemon/review-pr.sh https://github.com/taewanu/pr-review-agent/pull/374\n' >&2
  exit 1
fi

if [[ -n "$AT_SHA" ]]; then
  if [[ -n "$LAST_SHA" || "${PR_REVIEW_FROM_POLL:-0}" == 1 ]]; then
    log_err "--at-sha does not accept incremental or polling reviews"
    exit 1
  fi
  if [[ (-z "$REPLAY_BASE" && -z "$REPLAY_SNAPSHOT") || (-n "$REPLAY_BASE" && -n "$REPLAY_SNAPSHOT") ]]; then
    log_err "--at-sha requires exactly one of --base-sha or --replay-snapshot"
    exit 1
  fi
elif [[ -n "$REPLAY_BASE" || -n "$REPLAY_SNAPSHOT" ]]; then
  log_err "--base-sha and --replay-snapshot require --at-sha"
  exit 1
fi

BOUNDED_STATE=""
BOUNDED_AUTO_DEFAULT=""
PRA_BOUNDED_REVIEW="$(resolve_tunable PRA_BOUNDED_REVIEW "$SCRIPT_DIR/../.env")"
if [[ -n "$WORKFLOW_MODE" ]]; then
  if [[ "${PR_REVIEW_FROM_POLL:-0}" == 1 || -n "$LAST_SHA" ||
    ("$WORKFLOW_MODE" == live && "$DRY_RUN" == 1) ||
    ! "$1" =~ ^https://github\.com/[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+/pull/[1-9][0-9]*$ ]]; then
    log_err "workflow requires one full PR URL. Do not use polling, incremental review or mixed live and dry-run flags."
    exit 1
  fi
  PRA_BOUNDED_REVIEW="${PRA_BOUNDED_REVIEW:-selective}"
  PRA_CONTEXT_MAP="${PRA_CONTEXT_MAP:-serena}"
  if [[ "$PRA_CONTEXT_MAP" != serena && "$PRA_CONTEXT_MAP" != select ]]; then
    log_err "PRA_CONTEXT_MAP requires serena or select for the workflow"
    exit 1
  fi
fi
case "$PRA_BOUNDED_REVIEW" in
  "" | off | shadow | selective) ;;
  *)
    log_err "PRA_BOUNDED_REVIEW requires off, shadow or selective"
    exit 1
    ;;
esac
if [[ "$PRA_BOUNDED_REVIEW" == shadow && "$DRY_RUN" != 1 && "$WORKFLOW_MODE" != live ]]; then
  log_err "PRA_BOUNDED_REVIEW requires --dry-run or --workflow-live in shadow mode"
  exit 1
fi

PR_URL="$1"

parse_pr_url "$PR_URL" || exit 1
BASE_OWNER="$PRA_PR_OWNER"
BASE_REPO="$PRA_PR_REPO"
PR_NUMBER="$PRA_PR_NUMBER"
_LOG_UI_REVIEW="$BASE_OWNER/$BASE_REPO#$PR_NUMBER"
_LOG_UI_RUN="$$"
ui_event review-start --message "$PR_URL"
trap 'ui_event review-end --code "$?"' EXIT
REVIEW_START_MS="$(_now_ms)"
stage_timer_start preflight
ui_event phase-start --name preflight --message "Checking review CLI and GitHub App access"

ask_to_setup_review_model() {
  local answer
  if [[ "${PR_REVIEW_FROM_POLL:-0}" == 1 ]] ||
    [[ ! -t 0 || ! -t 1 || ! -t 2 ]]; then
    return 1
  fi
  printf '%s [y/N] ' "$1" >&2
  IFS= read -r -t "${PR_REVIEW_ANSWER_TIMEOUT_SECONDS:-120}" answer || return 1
  [[ "$answer" == [Yy] || "$answer" == [Yy][Ee][Ss] ]]
}

run_review_model_setup() {
  local key overrides=()
  for key in REVIEW_HARNESS REVIEW_MODEL REVIEW_EFFORT CODE_FINDER_COUNCIL_MODELS; do
    [[ -z "$(printenv "$key" || true)" ]] || overrides+=("$key")
  done
  unset REVIEW_HARNESS REVIEW_MODEL REVIEW_EFFORT CODE_FINDER_COUNCIL_MODELS
  bash "$SCRIPT_DIR/../bin/setup-model.sh" || return $?
  if [[ -n "${overrides[*]:-}" ]]; then
    printf 'This review uses the saved settings. For future reviews, run unset %s in your shell; exported settings override .env.\n' \
      "${overrides[*]}" >&2
  fi
}

offer_initial_review_setup() {
  [[ -z "$(resolve_tunable REVIEW_HARNESS "$SCRIPT_DIR/../.env")" ]] || return 0
  ask_to_setup_review_model 'No review CLI configured. Pick a review CLI and model now instead of using Claude?' ||
    return 0
  run_review_model_setup
}

bounded_review_supports_configured_roles() {
  local dotenv="$1" harness="$2" model="$3" council target step key spec fallback
  local primaries=()
  council="$(resolve_code_finder_council "$dotenv" 2 "$harness" "$model")" || return 1
  while IFS= read -r target; do
    [[ "$target" == codex:* || "$target" == agy:* ]] || return 1
    primaries+=("${target%%:*}")
  done <<<"$council"
  for step in risk-check intent security verifier-code verifier-intent verifier-security; do
    key="$(step_model_key "$step")" || return 1
    spec="$(resolve_tunable "$key" "$dotenv")"
    target="$(parse_step_target "$step" "$spec" "$harness" "$model")" || return 1
    case "$step:$target" in
      risk-check:agy:gemini-* | *:codex:*) ;;
      risk-check:* | *:claude:*) return 1 ;;
      *:agy:*) ;;
      *) return 1 ;;
    esac
    primaries+=("${target%%:*}")
  done
  while IFS= read -r fallback; do
    [[ -n "$fallback" ]] || continue
    for harness in "${primaries[@]}"; do
      [[ "$harness" == "${fallback%%:*}" ]] || return 1
    done
  done <<<"$REVIEW_FALLBACK_TARGETS"
}

if [[ -n "$WORKFLOW_MODE" ]]; then
  REVIEW_HARNESS=codex
  REVIEW_MODEL=gpt-5.6-luna
  REVIEW_EFFORT=low
  REVIEW_FALLBACK_TARGETS=""
  CODE_FINDER_COUNCIL_MODELS="codex:$REVIEW_MODEL,codex:gpt-5.6-terra"
  for step in intent security verifier-code verifier-intent verifier-security; do
    printf -v "$(step_model_key "$step")" '%s' "codex:$REVIEW_MODEL"
  done
  RISK_CHECK_MODEL=agy:gemini-4-neon
  for step in risk-check code code-2 intent security verifier-code verifier-intent verifier-security; do
    printf -v "$(step_effort_key "$step")" '%s' "$REVIEW_EFFORT"
  done
else
  offer_initial_review_setup
  REVIEW_HARNESS="$(resolve_review_harness "$SCRIPT_DIR/../.env")"
  REVIEW_MODEL="$(resolve_review_model "$SCRIPT_DIR/../.env" "$REVIEW_HARNESS")"
  REVIEW_FALLBACK_TARGETS="$(resolve_review_fallbacks "$SCRIPT_DIR/../.env")" || exit 1
fi
if [[ -z "$PRA_BOUNDED_REVIEW" && "$DRY_RUN" == 0 && ("$REVIEW_HARNESS" == codex || "$REVIEW_HARNESS" == agy) ]]; then
  if bounded_review_supports_configured_roles "$SCRIPT_DIR/../.env" "$REVIEW_HARNESS" "$REVIEW_MODEL" 2>/dev/null; then
    PRA_BOUNDED_REVIEW=selective
    BOUNDED_AUTO_DEFAULT=1
  else
    log_info "standard review: configured roles are incompatible with bounded review or its quota fallbacks"
  fi
fi
if [[ "$PRA_BOUNDED_REVIEW" == off ]]; then
  PRA_BOUNDED_REVIEW=""
fi
if [[ -n "${PRA_BOUNDED_DIFF:-}" && (-z "$PRA_BOUNDED_REVIEW" ||
  ! "$PRA_BOUNDED_DIFF" =~ ^(inline|lookup)$) ]]; then
  log_err "PRA_BOUNDED_DIFF requires inline or lookup and bounded review"
  exit 1
fi
if [[ -n "$PRA_BOUNDED_REVIEW" ]]; then
  if [[ "${SKIP_EDITOR:-0}" != 0 ]]; then
    log_err "PRA_BOUNDED_REVIEW requires verification enabled; set PRA_BOUNDED_REVIEW=off to opt out"
    exit 1
  fi
  if [[ "$REVIEW_HARNESS" != codex && "$REVIEW_HARNESS" != agy ]]; then
    log_err "Bounded review supports only Codex and agy"
    exit 1
  fi
fi
if [[ "$DRY_RUN" == 0 || -n "$WORKFLOW_MODE" ]]; then
  unset PRA_MCP_PYTHON
fi
if [[ -n "$WORKFLOW_MODE" ]]; then
  log_info "workflow $WORKFLOW_MODE: $PRA_CONTEXT_MAP, ${PRA_BOUNDED_REVIEW:-off}, risk check $RISK_CHECK_MODEL, Codex $REVIEW_EFFORT"
fi
log_info "harness: ${REVIEW_HARNESS}"

require_commands gh "$REVIEW_HARNESS" jq git python3 openssl curl || exit 1
# Resolve Codex shims before authentication. Claude's sandbox probe needs an open review check.
if [[ "$REVIEW_HARNESS" == codex ]]; then
  require_review_harness "$REVIEW_HARNESS" ${PRA_BOUNDED_REVIEW:+--bounded} || exit 1
fi
# The App key substitutes for gh auth login; the App ID is resolved for the base repo.
require_app_key || exit 1

log_set_pr_context "$BASE_REPO" "$PR_NUMBER"

HEAD_OID=""

STATUS_COMMENT_ID=""

STATUS_TRAIL_PRIOR=""

STATUS_DONE=0

LAST_FAILURE_CATEGORY=""

STATUS_PAUSE_UNTIL=""

CHECK_RUN_ID=""
CHECK_RUN_CONCLUDED=0

LOCK_FILE=""
CODE_DIR=""
INTENT_DIR=""
INTENT_FILE=""

# Read only reserved cost files before cleanup deletes scratch.
log_total_review_cost() {
  [[ -n "${SCRATCH:-}" ]] || return 0
  # Without a cost sidecar the ledger records unknown, not $0.
  local total_cost="" cost_file
  while IFS= read -r cost_file; do
    total_cost="$(awk -v a="${total_cost:-0}" -v b="$(cat "$cost_file")" 'BEGIN { printf "%.3f", a + b }')"
  done < <(find "$SCRATCH" ${CODE_DIR:+"$CODE_DIR"} -maxdepth 1 -name ".pr-review-*.cost" -type f)
  if [[ -n "$total_cost" ]]; then
    log_info "total review cost: \$${total_cost}"
  fi
  if [[ -n "${REVIEW_START_MS:-}" ]]; then
    local now_ms total_wall_ms
    now_ms="$(_now_ms)"
    total_wall_ms=$((now_ms - REVIEW_START_MS))
    ((total_wall_ms >= 0)) || total_wall_ms=0
    stage_timer_record review_total "$total_wall_ms"
    REVIEW_START_MS=""
  fi
  local attribution_summary="" timing_ledger_args=()
  if [[ -n "${PR_URL:-}" ]]; then
    mkdir -p "$(_state_dir)" 2>/dev/null || true
    timing_ledger_args=(
      --timing-ledger "$(_state_dir)/timing-observations.jsonl"
      --pr "$PR_URL"
      --sha "${HEAD_OID:-}"
    )
    [[ "${DRY_RUN:-0}" -ne 1 ]] || timing_ledger_args+=(--dry-run)
  fi
  if attribution_summary="$(python3 "$SCRIPT_DIR/cost_attribution.py" summarize \
    ${TIMINGS_FILE:+--timings "$TIMINGS_FILE"} \
    "${timing_ledger_args[@]}" \
    --json-out "$SCRATCH/.pr-review-cost-attribution.json" \
    --summary-line "$SCRATCH" ${CODE_DIR:+"$CODE_DIR"} ${INTENT_DIR:+"$INTENT_DIR"} 2>/dev/null)" &&
    [[ -n "$attribution_summary" && (-n "${WORKFLOW_MODE:-}" || "${DRY_RUN:-0}" -eq 1) ]]; then
    log_info "$attribution_summary"
  fi
  # Exclude dry-run attempts so eval repetitions don't skew production routing metrics.
  if [[ -n "${ROUTE_VERDICT:-}" && $DRY_RUN -eq 0 ]]; then
    record_route_observation "$PR_URL" "$HEAD_OID" "$ROUTE_VERDICT" "$total_cost"
  fi
}

cleanup() {
  release_pr_lock "${LOCK_FILE:-}"
  if [[ -n "${CODE_DIR:-}" ]]; then
    if [[ $KEEP_SCRATCH -eq 1 && -d "$SCRATCH" ]]; then
      local artifact
      for artifact in "$CODE_DIR"/.pr-review-*; do
        [[ ! -f "$artifact" ]] || mv "$artifact" "$SCRATCH/"
      done
    fi
    rm -rf "$CODE_DIR"
  fi
  if [[ -n "$INTENT_DIR" ]]; then
    rm -rf "$INTENT_DIR"
  fi
  if [[ $KEEP_SCRATCH -eq 0 && -n "${SCRATCH:-}" ]]; then
    rm -rf "$(dirname "$SCRATCH")"
  fi
}

# An in-progress check can block merging; daemon failure isn't a PR verdict.
conclude_check_incomplete() {
  [[ -n "${CHECK_RUN_ID:-}" ]] || return 0
  [[ "${CHECK_RUN_CONCLUDED:-0}" -eq 0 ]] || return 0
  log_info "review did not complete; concluding check run ${CHECK_RUN_ID} as neutral"
  complete_check_run "$BASE_OWNER" "$BASE_REPO" "$CHECK_RUN_ID" neutral \
    "Review did not complete" \
    "No verdict was reached, so this run does not gate the merge. The daemon reviews this commit again on a later polling cycle; the status comment carries why this one stopped."
  CHECK_RUN_CONCLUDED=1
  return 0
}

flip_status_failed() {
  local rc="$1"
  [[ "$rc" -ne 0 ]] || return 0
  log_total_review_cost
  [[ "${STATUS_DONE:-0}" -eq 0 ]] || return 0
  [[ -n "${STATUS_COMMENT_ID:-}" ]] || return 0
  local reason failed_head failed_block failed_body
  reason="$(status_failure_reason "${LAST_FAILURE_CATEGORY:-unknown}" || true)"
  if [[ -n "${STATUS_PAUSE_UNTIL:-}" ]]; then
    failed_head="⚠️ Review paused for $(status_sha_link "$HEAD_REPO_URL" "$HEAD_OID"), retrying after $(format_clock_time "$STATUS_PAUSE_UNTIL")"
  else
    failed_head="⚠️ Review failed for $(status_sha_link "$HEAD_REPO_URL" "$HEAD_OID"), will retry next cycle"
  fi
  failed_block=""
  [[ -n "$reason" ]] && failed_block="> ${reason}"
  failed_body="$(render_status_comment \
    "$failed_head" "$STATUS_SCOPE" "$STATUS_FILE_COUNT" "$STATUS_FILES" "$failed_block" "$STATUS_TRAIL_PRIOR" "" \
    "${PRA_BOT_LOGIN_GQL:-}")"
  edit_status_comment "$BASE_OWNER" "$BASE_REPO" "$STATUS_COMMENT_ID" "$failed_body"
  log_info "status comment flipped to failed (${LAST_FAILURE_CATEGORY:-unknown})"
  return 0
}

# Close the check before watchdog escalation; release the lock only after cleanup.
on_exit() {
  conclude_check_incomplete
  flip_status_failed "$1"
  if [[ "$1" -ne 0 && -n "${FAILED_FINDER_RAWS[0]:-}" && $DRY_RUN -eq 1 && $KEEP_SCRATCH -eq 0 ]]; then
    save_dry_run_result --failed-run || log_info "could not save failed dry-run diagnostics"
  fi
  ui_event review-end --code "$1"
  cleanup
  if [[ "${REVIEW_ACCOUNT_FAILED:-0}" == 1 && -z "${WORKFLOW_MODE:-}" ]]; then
    offer_review_model_retry
  fi
}

# Parse the `file_level_failed=<n>` count; a missing count means none failed.
extract_file_level_failed() {
  local n
  n="$(extract_kv_field file_level_failed "$1")"
  [[ "$n" =~ ^[0-9]+$ ]] && printf '%s' "$n" || printf '0'
}

extract_truncated_count() {
  local n
  n="$(extract_kv_field truncated_count "$1")"
  [[ -n "$n" ]] && printf '%s' "$n" || printf '0'
}

# resolution: best-effort because the review has already landed.
resolution() {
  local threads_file candidates_file retry_file notes_file notes_jsonl finding_file judge_raw pending
  threads_file="$SCRATCH/.pr-review-threads.json"
  candidates_file="$SCRATCH/.pr-review-candidates.json"
  retry_file="$SCRATCH/.pr-review-retry.json"
  notes_file="$SCRATCH/.pr-review-stamps.json"
  notes_jsonl="$SCRATCH/.pr-review-stamps.jsonl"
  pending="$(resolution_pending_path "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER")"

  if ! fetch_open_review_threads "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" >"$threads_file"; then
    log_info "reviewThreads query failed; skipping resolution"
    return 0
  fi

  if ! python3 "$SCRIPT_DIR/resolve_threads.py" select-retry \
    --threads "$threads_file" --operator "$PRA_BOT_LOGIN_GQL" --head-sha "$HEAD_OID" \
    --pending "$pending" >"$retry_file"; then
    printf '[]' >"$retry_file"
  fi

  # A fix may land off the flagged line; use the base diff if a rebase invalidates incremental coordinates.
  local untouched_cap="${RESOLVE_UNTOUCHED_CAP:-5}"
  local touched_cap="${RESOLVE_TOUCHED_CAP:-10}"
  local select_args=(--threads "$threads_file" --diff "$DIFF_FILE" --operator "$PRA_BOT_LOGIN_GQL"
    --head-sha "$HEAD_OID" --untouched-cap "$untouched_cap" --touched-cap "$touched_cap")
  if [[ $diff_scoped -eq 0 ]]; then
    select_args+=(--all-open)
  fi
  if ! python3 "$SCRIPT_DIR/resolve_threads.py" select "${select_args[@]}" >"$candidates_file"; then
    log_info "candidate selection failed; skipping judgment"
    printf '[]' >"$candidates_file"
  fi

  : >"$notes_jsonl"
  local n
  n="$(jq 'length' "$candidates_file")"
  if [[ "$n" -gt 0 ]]; then
    log_info "judging ${n} candidate thread(s) for commit-driven resolution"
    local fix_check_timeout="${FIX_CHECK_AGENT_TIMEOUT:-180}"
    local i tid loc verdict fixed rationale rc judge_prompt budget_report reads_before reads_after
    for ((i = 0; i < n; i++)); do
      tid="$(jq -r ".[$i].thread_id" "$candidates_file")"
      loc="$(jq -r ".[$i] | .path + (if .line == null then \"\" else \":\" + (.line | tostring) end)" \
        "$candidates_file")"
      finding_file="$SCRATCH/.pr-review-finding-${i}.json"
      jq ".[$i] | {path, line, finding_body}" "$candidates_file" >"$finding_file"

      judge_raw="$SCRATCH/.pr-review-judge-${i}.txt"
      judge_prompt="$SCRATCH/.pr-review-judge-prompt-${i}.txt"
      {
        printf 'Judge this Finding per your instructions and emit the verdict JSON.\n'
        printf 'The PR under review: %s\n' "$PR_URL"
        if [[ -n "${BOUNDED_STATE:-}" ]]; then
          printf 'The Finding JSON is inline below. Use only the supplied review tools to read source at HEAD.\n'
          cat "$finding_file"
        else
          printf 'The Finding to judge is at: %s\n' "$(basename "$finding_file")"
        fi
      } >"$judge_prompt"
      if [[ -n "${BOUNDED_STATE:-}" ]]; then
        if ! budget_report="$(python3 "$SCRIPT_DIR/review_budget.py" "$BOUNDED_STATE")"; then
          log_info "fix-check tool budget incomplete for ${loc} (${tid}); leaving open"
          break
        fi
        reads_before="$(jq -er '.roles["judge-fix"].file_reads // 0' <<<"$budget_report")"
      fi
      rc=0
      (run_agent_in_slot "$SCRATCH" judge-fix \
        read-only "$fix_check_timeout" "$judge_prompt" "$judge_raw" \
        judge-fix review-agent-fix-check) || rc=$?
      if ((rc != 0)); then stop_on_review_account_failure "$judge_raw" || break; fi
      if [[ "$rc" -ne 0 || ! -s "$judge_raw" ]]; then
        log_info "fix-check failed for ${loc} (${tid}), rc=${rc}; leaving open"
        continue
      fi
      if [[ -n "${BOUNDED_STATE:-}" ]]; then
        if ! budget_report="$(python3 "$SCRIPT_DIR/review_budget.py" "$BOUNDED_STATE")"; then
          log_info "fix-check tool budget incomplete for ${loc} (${tid}); leaving open"
          break
        fi
        reads_after="$(jq -er '.roles["judge-fix"].file_reads // 0' <<<"$budget_report")"
      fi

      verdict="$(python3 "$SCRIPT_DIR/resolve_threads.py" parse-verdict "$judge_raw")"
      fixed="$(jq -r 'if .invalid then "invalid" else .fixed end' <<<"$verdict")"
      rationale="$(jq -r '.rationale' <<<"$verdict")"
      if [[ "$fixed" != "invalid" && -n "${BOUNDED_STATE:-}" ]] && ((reads_after <= reads_before)); then
        log_info "fix-check returned a verdict without reading HEAD source for ${loc} (${tid}); leaving open"
        continue
      fi
      if [[ "$fixed" == "true" ]]; then
        log_info "fix detected ${loc} (${tid}): ${rationale}"
        jq -c --argjson i "$i" --arg rationale "$rationale" \
          '.[$i] + {rationale: $rationale}' \
          "$candidates_file" >>"$notes_jsonl"
      else
        log_info "left open ${loc} (${tid}): ${rationale}"
        if [[ "$fixed" == "false" ]]; then
          jq -c --argjson i "$i" '.[$i] | select(.comment_body != null) + {fixed: false}' \
            "$candidates_file" >>"$notes_jsonl"
        fi
      fi
    done
  fi
  jq -sc '.' "$notes_jsonl" >"$notes_file" 2>/dev/null || printf '[]' >"$notes_file"

  local notes_n retry_n
  notes_n="$(jq 'length' "$notes_file")"
  retry_n="$(jq 'length' "$retry_file")"
  if [[ "$notes_n" -eq 0 && "$retry_n" -eq 0 ]]; then
    log_info "no resolution updates or retries"
    return 0
  fi

  log_info "updating ${notes_n} resolution stamp(s), retrying ${retry_n} resolve(s)"
  if ! push_fixed="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    python3 "$SCRIPT_DIR/resolve_threads.py" act \
    --notes "$notes_file" --retry "$retry_file" --pending "$pending" \
    --base-owner "$BASE_OWNER" --base-repo "$BASE_REPO" --pr-number "$PR_NUMBER" \
    --head-owner "$HEAD_REPO_OWNER" --head-repo "$HEAD_REPO_NAME" --head-sha "$HEAD_OID")"; then
    push_fixed=0
    log_info "resolution updates failed (non-fatal)"
  fi
  return 0
}
