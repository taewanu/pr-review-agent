# shellcheck shell=bash
# shellcheck disable=SC2034,SC2154

# Confidence gate threshold: export it so the Python merge sees the .env value.
CONFIDENCE_THRESHOLD="$(resolve_tunable CONFIDENCE_THRESHOLD "$SCRIPT_DIR/../.env")"
[[ -n "$CONFIDENCE_THRESHOLD" ]] && export CONFIDENCE_THRESHOLD

MAX_FINDINGS="$(resolve_tunable MAX_FINDINGS "$SCRIPT_DIR/../.env")"
[[ -n "$MAX_FINDINGS" ]] && export MAX_FINDINGS

log_step "merging role findings"
stage_timer_start merge
# Keep duplicates together until the Verifier can compare them.
merge_rc=0
merge_args=("${LENS_RAW_FILES[@]}")
if [[ -n "${BOUNDED_STATE:-}" ]]; then
  merge_args+=(--strict-findings)
fi
if ((code_member_count > 1)) && [[ -n "${FAILED_FINDER_RAWS[0]:-}" ]]; then
  review_rc=0
  for role_i in "${!FAILED_FINDER_RAWS[@]}"; do
    finder_rc="${FAILED_FINDER_CODES[$role_i]}"
    case "${FAILED_FINDER_ROLES[$role_i]}" in
      code | code-*)
        finder_raw="${FAILED_FINDER_RAWS[$role_i]}"
        merge_args+=(--failed-lens "$finder_raw")
        log_info "merge-skip: ${finder_raw##*/} exited ${finder_rc}"
        ;;
      *) ((review_rc == TIMEOUT_EXIT)) || review_rc="$finder_rc" ;;
    esac
  done
fi
defer_cap=0
if ((${#LENS_RAW_FILES[@]} > 1)) && [[ "${SKIP_EDITOR:-0}" -ne 1 ]]; then
  defer_cap=1
  merge_args+=(--defer-cap)
fi
merge_role_payloads "$merge_harness" "$AUTHOR_FILE" "$EXTRACT_ERR" \
  "${merge_args[@]}" || merge_rc=$?
stage_timer_end merge
if [[ "$review_rc" -eq "$TIMEOUT_EXIT" && "$MERGE_CATEGORY" != session-limit ]]; then
  log_failure review-timeout "$PR_URL" "$HEAD_OID" "review roles exceeded ${REVIEW_AGENT_TIMEOUT}s"
  exit 1
fi
if [[ "$merge_rc" -ne 0 ]]; then
  log_failure "$MERGE_CATEGORY" "$PR_URL" "$HEAD_OID" "merge_findings.py exited non-zero"
  exit 1
fi
if [[ "$review_rc" -ne 0 ]]; then
  log_failure "$FAIL_REVIEW_AGENT" "$PR_URL" "$HEAD_OID" "review roles exited ${review_rc}"
  exit 1
fi
log_degradation_warnings "$EXTRACT_ERR"
TRUNCATED_COUNT="$(extract_truncated_count "$EXTRACT_ERR")"

if [[ -n "${BOUNDED_STATE:-}" ]]; then
  reflection_args=(--author "$AUTHOR_FILE" --diff "$DIFF_FILE")
  if [[ "${PR_RISKY:-true}" != false || "${RUN_SECURITY_FINDER:-true}" == true ]]; then
    reflection_args+=(--risky)
  fi
  if [[ "$PRA_BOUNDED_REVIEW" == selective ]]; then
    stage_timer_start reflection
    plan="$(python3 "$SCRIPT_DIR/review_reflection.py" "${reflection_args[@]}")"
    stage_timer_end reflection
    log_info "Selective verification $plan"
    if [[ "${WORKFLOW_MODE:-}" == test ]]; then
      printf '%s\n' "$plan" >"$SCRATCH/.pr-review-reflection.json"
    fi
    jq --argjson plan "$plan" '
      if ($plan.contradicted_indices | length) > 0 then .summary = "" else . end |
      .comments |= [. as $all | $plan.verify_indices[] as $i | $all[$i]]' \
      "$AUTHOR_FILE" >"$CODE_DIR/.pr-review-selected.json"
    AUTHOR_FILE="$CODE_DIR/.pr-review-selected.json"
  fi
fi

# Do not leak the PR description into non-Intent verification.
EDIT_ARGS=(--author "$AUTHOR_FILE" --diff "$DIFF_FILE" --truncated-count "$TRUNCATED_COUNT")
if ((defer_cap)); then
  EDIT_ARGS+=(--cap-findings)
fi
if [[ "${WORKFLOW_MODE:-}" == test ]]; then
  EDIT_ARGS+=(--diagnostics "$SCRATCH/.pr-review-consolidation.json")
fi
if declare -F stage_timer_start >/dev/null; then
  stage_timer_start verify
fi
if [[ "${SKIP_EDITOR:-0}" -ne 1 && "$(jq '.comments | length' "$AUTHOR_FILE")" -gt 0 ]]; then
  if [[ -z "$INTENT_DIR" ]]; then
    INTENT_DIR="$(mktemp -d /tmp/pr-review-intent.XXXXXX)"
  fi
  VERIFIER_BATCHES_FILE="$INTENT_DIR/.pr-review-verifier-batches.tsv"
  verifier_prompt_args=(
    --author "$AUTHOR_FILE"
    --diff "$DIFF_FILE"
    --out-dir "$INTENT_DIR"
    --prefix ".pr-review-verifier-prompt"
  )
  if [[ -n "${BOUNDED_STATE:-}" ]]; then
    verifier_prompt_args+=(--bounded)
    EDIT_ARGS+=(--require-intent-quote)
  fi
  if [[ -s "$INTENT_FILE" ]]; then
    verifier_prompt_args+=(--intent "$INTENT_FILE")
    EDIT_ARGS+=(--intent "$INTENT_FILE")
  fi
  python3 "$SCRIPT_DIR/verifier_prompt.py" "${verifier_prompt_args[@]}" >"$VERIFIER_BATCHES_FILE"
  EDITOR_AGENT_TIMEOUT="${EDITOR_AGENT_TIMEOUT:-600}"
  batch_finders=()
  batch_raw_files=()
  batch_pids=()
  verifier_checks=()
  if [[ -n "${BOUNDED_STATE:-}" && "${CALLER_PAGE_COUNT:-0}" -gt 0 ]] &&
    grep -q $'^code\t' "$VERIFIER_BATCHES_FILE"; then
    verifier_checks=(--require-callers verifier-code)
    check_review_budget --plan-callers "${verifier_checks[@]}"
  fi
  while IFS=$'\t' read -r batch_finder batch_prompt; do
    [[ -n "$batch_prompt" ]] || continue
    if [[ -n "${BOUNDED_STATE:-}" ]] || context_map_enabled; then
      print_context_hint "$batch_finder" >>"$batch_prompt"
    fi
    batch_idx="${#batch_pids[@]}"
    batch_raw="$INTENT_DIR/.pr-review-edit-raw-${batch_idx}.txt"
    log_step "verifier (${batch_finder}): running"
    PRA_UI_AGENT_NAME="verifier-$batch_finder" \
      run_agent_in_slot "$SCRATCH" editor \
      read-only "$EDITOR_AGENT_TIMEOUT" "$batch_prompt" "$batch_raw" \
      editor review-agent-editor &
    batch_finders+=("$batch_finder")
    batch_raw_files+=("$batch_raw")
    batch_pids+=("$!")
  done <"$VERIFIER_BATCHES_FILE"

  batch_results=()
  for batch_pid in "${batch_pids[@]}"; do
    edit_rc=0
    wait "$batch_pid" || edit_rc=$?
    batch_results+=("$edit_rc")
  done

  # A failed batch must not discard the cost of its completed peers.
  for batch_raw in "${batch_raw_files[@]}"; do
    for artifact in "${batch_raw}.cost" "${batch_raw}.tokens" "${batch_raw}.usage.json"; do
      [[ ! -f "$artifact" ]] || mv "$artifact" "$SCRATCH/"
    done
  done

  if [[ -n "${BOUNDED_STATE:-}" ]]; then
    check_review_budget ${verifier_checks[@]+"${verifier_checks[@]}"}
  fi
  for ((batch_idx = 0; batch_idx < ${#batch_pids[@]}; batch_idx++)); do
    batch_finder="${batch_finders[$batch_idx]}"
    batch_raw="${batch_raw_files[$batch_idx]}"
    edit_rc="${batch_results[$batch_idx]}"
    if ((edit_rc != 0)); then
      stop_on_review_account_failure "$batch_raw"
      stop_on_review_quota_failure "${batch_raw_files[@]}"
    fi
    if [[ "$edit_rc" -eq "$TIMEOUT_EXIT" ]]; then
      log_failure "$FAIL_EDIT_TIMEOUT" "$PR_URL" "$HEAD_OID" "verifier (${batch_finder}) exceeded ${EDITOR_AGENT_TIMEOUT}s"
      exit 1
    fi
    if [[ ! -s "$batch_raw" ]]; then
      log_failure "$FAIL_EDIT_EMPTY" "$PR_URL" "$HEAD_OID" "verifier (${batch_finder}) produced no output"
      exit 1
    fi
    if [[ "$edit_rc" -ne 0 ]]; then
      log_failure "$FAIL_EDIT_AGENT" "$PR_URL" "$HEAD_OID" "verifier (${batch_finder}) exited ${edit_rc}"
      exit 1
    fi
    EDIT_ARGS+=(--edits "$batch_raw")
    if [[ -n "${BOUNDED_STATE:-}" ]]; then
      reflection_args+=(--edits "$batch_raw")
    fi
  done
fi

log_step "applying edits"
if ! python3 "$SCRIPT_DIR/apply_edits.py" "${EDIT_ARGS[@]}" >"$FINDINGS_FILE" 2>"$EDIT_ERR"; then
  if declare -F stage_timer_end >/dev/null; then
    stage_timer_end verify
  fi
  cat "$EDIT_ERR" >&2
  log_failure "$(extract_category "$EDIT_ERR")" "$PR_URL" "$HEAD_OID" "apply_edits.py exited non-zero"
  exit 1
fi
if declare -F stage_timer_end >/dev/null; then
  stage_timer_end verify
fi
if [[ -n "${BOUNDED_STATE:-}" && "${PRA_BOUNDED_REVIEW:-}" == shadow ]]; then
  comparison="$(python3 "$SCRIPT_DIR/review_reflection.py" "${reflection_args[@]}")"
  log_info "Verification shadow $comparison"
  if [[ "${WORKFLOW_MODE:-}" == test ]]; then
    printf '%s\n' "$comparison" >"$SCRATCH/.pr-review-reflection.json"
  fi
fi
# The editor can exit zero with warnings; forward them before deleting scratch.
log_degradation_warnings "$EDIT_ERR"

log_step "anchoring findings"
stage_timer_start anchor
python3 "$SCRIPT_DIR/anchor_findings.py" split \
  "$FINDINGS_FILE" "$DIFF_FILE" \
  --anchored "$ANCHORED_FILE" \
  --file-level "$FILE_LEVEL_FILE" \
  --unanchored "$UNANCHORED_FILE" \
  >"$ANCHOR_OUT"
stage_timer_end anchor
DROPPED_COMBO="$(extract_kv_field dropped_forbidden_combo "$ANCHOR_OUT")"
DROPPED_COMBO="${DROPPED_COMBO:-0}"

jq -r '.summary' "$FINDINGS_FILE" >"$SUMMARY_FILE"

anchored_count="$(jq 'length' "$ANCHORED_FILE")"
file_level_count="$(jq 'length' "$FILE_LEVEL_FILE")"
unanchored_count="$(jq 'length' "$UNANCHORED_FILE")"
new_findings_total=$((anchored_count + file_level_count + unanchored_count))
threaded_count=$((anchored_count + file_level_count))
advisory_count=$unanchored_count
if [[ "$file_level_count" -gt 0 ]]; then
  quote_miss="$(extract_kv_field file_level_quote_miss "$ANCHOR_OUT")"
  quote_miss="${quote_miss:-0}"
  log_info "file-level: ${file_level_count} finding(s), ${quote_miss} from a quote that matched no diff line"
fi
