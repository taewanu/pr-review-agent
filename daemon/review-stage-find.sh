# shellcheck shell=bash
# shellcheck disable=SC2034,SC2154

# Post (or reuse) status before the review so the author can see its scope.
STATUS_FILES="$(python3 "$SCRIPT_DIR/diff_paths.py" "$DIFF_FILE")"
STATUS_FILE_COUNT="$(printf '%s' "$STATUS_FILES" | grep -c . || true)"
if [[ $diff_scoped -eq 1 ]]; then
  STATUS_SCOPE="$(status_scope_link "$HEAD_REPO_URL" "$LAST_SHA" "$HEAD_OID" "$BASE_REF")"
else
  STATUS_SCOPE="$(status_scope_link "$HEAD_REPO_URL" "" "$HEAD_OID" "$BASE_REF")"
fi
if [[ $DRY_RUN -eq 0 ]]; then
  STATUS_COMMENT_ID="$(find_status_comment "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" "$PRA_BOT_LOGIN_REST")"
  if [[ -n "$STATUS_COMMENT_ID" ]]; then
    STATUS_TRAIL_PRIOR="$(status_comment_body "$BASE_OWNER" "$BASE_REPO" "$STATUS_COMMENT_ID" |
      python3 "$SCRIPT_DIR/status_trail.py" 2>/dev/null || true)"
  fi

  # Do not add this SHA to the trail until the review is complete.
  reviewing_body="$(render_status_comment \
    "$(render_status_headline "$PRA_BOT_LOGIN_GQL" reviewing \
      "$(status_sha_link "$HEAD_REPO_URL" "$HEAD_OID")" "$HEAD_OID")" \
    "$STATUS_SCOPE" "$STATUS_FILE_COUNT" "$STATUS_FILES" "" "$STATUS_TRAIL_PRIOR" "" \
    "$PRA_BOT_LOGIN_GQL" reviewing)"
  if [[ -n "$STATUS_COMMENT_ID" ]]; then
    edit_status_comment "$BASE_OWNER" "$BASE_REPO" "$STATUS_COMMENT_ID" "$reviewing_body"
    log_info "status comment reused (${STATUS_COMMENT_ID})"
  else
    STATUS_COMMENT_ID="$(post_status_comment "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" "$reviewing_body")"
    if [[ -n "$STATUS_COMMENT_ID" ]]; then
      log_info "status comment posted (${STATUS_COMMENT_ID})"
    else
      log_info "status comment unavailable (non-fatal)"
    fi
  fi

  check_details_url=""
  [[ -n "$STATUS_COMMENT_ID" ]] && check_details_url="${PR_URL}#issuecomment-${STATUS_COMMENT_ID}"
  CHECK_RUN_ID="$(start_check_run "$BASE_OWNER" "$BASE_REPO" "$HEAD_OID" "$check_details_url")"
  if [[ -n "$CHECK_RUN_ID" ]]; then
    log_info "check run started (${CHECK_RUN_ID})"
  else
    log_info "check run unavailable (non-fatal)"
  fi
fi

if [[ -z "${BOUNDED_AUTO_DEFAULT:-}" ]]; then
  require_review_harness "$REVIEW_HARNESS" ${PRA_BOUNDED_REVIEW:+--bounded} || exit 1
fi

# Line-numbered diff for the agents; anchoring still uses the raw diff.
python3 "$SCRIPT_DIR/anchor_findings.py" number "$DIFF_FILE" >"$NUMBERED_FILE"
if [[ -n "${PRA_BOUNDED_REVIEW:-}" ]]; then
  BOUNDED_STATE="$CODE_DIR/budget.sqlite"
  budget_rc=0
  limits="$(python3 "$SCRIPT_DIR/review_budget.py" "$BOUNDED_STATE" --init "$DIFF_FILE" \
    --numbered "$NUMBERED_FILE" --head "$HEAD_OID" ${BOUNDED_AUTO_DEFAULT:+--allow-oversized})" || budget_rc=$?
  case "$budget_rc" in
    0)
      BOUNDED_CODE_DIFF="$(jq -er .patch_mode <<<"$limits")"
      log_info "Bounded review $limits"
      ;;
    3)
      log_info "standard review: $limits"
      BOUNDED_STATE=""
      PRA_BOUNDED_REVIEW=""
      ;;
    *)
      log_failure "$FAIL_REVIEW_AGENT" "$PR_URL" "$HEAD_OID" "Bounded review incomplete during setup"
      exit 1
      ;;
  esac
fi
if [[ -n "${BOUNDED_AUTO_DEFAULT:-}" ]]; then
  require_review_harness "$REVIEW_HARNESS" ${PRA_BOUNDED_REVIEW:+--bounded} || exit 1
fi
DIFF_SECTIONS="$(LC_ALL=C awk '
  sub(/^ *│diff --git /, "") {
    sections = sections NR " " $0 "\n"
    if (length(sections) > 1024) exit
  }
  END { if (length(sections) <= 1024) printf "%s", sections }
' "$NUMBERED_FILE")" || DIFF_SECTIONS=""

stage_timer_start route
semgrep_config="$(resolve_tunable SEMGREP_CONFIG "$SCRIPT_DIR/../.env")"
route_args=("$DIFF_FILE" --meta-stdin --repo-dir "$SCRATCH")
set_context_map_default
if context_map_enabled; then
  route_args+=(--context)
fi
if [[ -n "$semgrep_config" ]]; then
  route_args+=("--semgrep-config=$semgrep_config")
fi
route="$(python3 "$SCRIPT_DIR/route_diff.py" route "${route_args[@]}" <<<"$review_meta")"
stage_timer_end route
PR_KIND="$(jq -r '.pr_kind' <<<"$route")"
PR_RISKY="$(jq -r '.risky' <<<"$route")"
RUN_INTENT_FINDER="$(jq -r '.run_intent_finder' <<<"$route")"
INTENT_REASON="$(jq -r '.intent_reason // ""' <<<"$route")"
risky_path_count="$(jq '.risky_paths | length' <<<"$route")"
semgrep_rule_count="$(jq '.semgrep_findings | length' <<<"$route")"
REVIEW_EFFORT="$(resolve_review_effort "$SCRIPT_DIR/../.env")"
CLAUDE_SLOT_POOL_SIZE="$(resolve_tunable CLAUDE_SLOT_POOL_SIZE "$SCRIPT_DIR/../.env")"
[[ -n "$CLAUDE_SLOT_POOL_SIZE" ]] && export CLAUDE_SLOT_POOL_SIZE
# Check mandatory Finders before Risk Check can spend quota. Risk selects the others.
first_finder="$(resolve_code_finder_council "$SCRIPT_DIR/../.env" 1 "$REVIEW_HARNESS" "$REVIEW_MODEL")"
if [[ "${first_finder%%:*}" != "$REVIEW_HARNESS" ]]; then
  require_review_harness "${first_finder%%:*}" || exit 1
fi
if [[ "$RUN_INTENT_FINDER" == true ]]; then
  intent_target="$(resolve_step_settings intent "$SCRIPT_DIR/../.env" "$REVIEW_HARNESS" "$REVIEW_MODEL" "$REVIEW_EFFORT")"
  if [[ "${intent_target%%:*}" != "$REVIEW_HARNESS" ]]; then
    require_review_harness "${intent_target%%:*}" || exit 1
  fi
fi
model_risky=skipped
if [[ "$PR_RISKY" == false && "$PR_KIND" != tidying && -s "$DIFF_FILE" ]]; then
  stage_timer_start risk_check
  if ! model_risky="$(run_risk_check "$NUMBERED_FILE" "$CODE_DIR" "$REVIEW_MODEL")"; then
    stage_timer_end risk_check
    stop_on_review_account_failure "$CODE_DIR/.pr-review-raw-risk-check.txt"
    if [[ -n "${BOUNDED_STATE:-}" ]]; then
      log_failure "$FAIL_REVIEW_AGENT" "$PR_URL" "$HEAD_OID" "Bounded review incomplete during risk check"
      exit 1
    fi
    log_info "warning: diff-only risk check failed or returned invalid output; continuing without its signal"
    model_risky=unavailable
  elif [[ "$model_risky" == oversized ]]; then
    stage_timer_end risk_check
    # Request security coverage without adding a second Code Finder on size alone.
    route="$(jq -c '.run_security_finder = true' <<<"$route")"
  elif [[ "$model_risky" == true ]]; then
    stage_timer_end risk_check
    PR_RISKY=true
    route="$(python3 "$SCRIPT_DIR/route_diff.py" route "$DIFF_FILE" --meta-stdin --model-risky <<<"$review_meta")"
  else
    stage_timer_end risk_check
  fi
fi
CODE_FINDER_MODELS="$(jq -r '.code_finder_models' <<<"$route")"
RUN_SECURITY_FINDER="$(jq -r '.run_security_finder' <<<"$route")"
log_info "pre-review router: kind=$PR_KIND risky=$PR_RISKY code_models=$CODE_FINDER_MODELS intent=$RUN_INTENT_FINDER security=$RUN_SECURITY_FINDER risky_paths=$risky_path_count semgrep_rules=$semgrep_rule_count model_risky=$model_risky"
ui_event route --detail "$route"
if [[ "$PR_KIND" == tidying ]]; then
  ROUTE_VERDICT="prose-only"
else
  ROUTE_VERDICT="behaviour"
fi

# Use parallel arrays to keep finder payloads index-aligned on Bash 3.2.
LENS_LABELS=(code intent)
LENS_RAW_FILES=(
  "$RAW_FILE"
  ".pr-review-raw-intent.txt"
)
if [[ "$RUN_INTENT_FINDER" == true ]]; then
  INTENT_DIR="$(mktemp -d /tmp/pr-review-intent.XXXXXX)"
  INTENT_FILE="$INTENT_DIR/.pr-review-intent.md"
  LENS_RAW_FILES[1]="$INTENT_DIR/${LENS_RAW_FILES[1]}"
  stage_timer_start intent_prep
  build_intent_file
  stage_timer_end intent_prep
else
  LENS_LABELS=(code)
  LENS_RAW_FILES=("$RAW_FILE")
  if [[ "$INTENT_REASON" == no_actionable_requirement ]]; then
    log_info "intent role skipped: no actionable requirement in description or linked issues"
  else
    log_info "intent role skipped: no description and no linked issue"
  fi
fi
if [[ "$RUN_SECURITY_FINDER" == true ]]; then
  LENS_LABELS+=(security)
  LENS_RAW_FILES+=("$CODE_DIR/.pr-review-raw-security.txt")
fi

AUTHOR_FILE="${INTENT_DIR:-$SCRATCH}/.pr-review-author.json"

stage_timer_start guidance
GUIDANCE_BASENAME=".pr-review-guidance.json"
if ! run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" --timeout "${GH_API_CALL_TIMEOUT:-90}" \
  python3 "$SCRIPT_DIR/review_guidance.py" "$SCRATCH" "${BASE_OWNER}/${BASE_REPO}" "$BASE_OID" "$DIFF_FILE" \
  >"$SCRATCH/$GUIDANCE_BASENAME"; then
  stage_timer_end guidance
  if [[ -n "${BOUNDED_STATE:-}${REPLAY_MODE:-}" ]]; then
    log_failure "$FAIL_REVIEW_AGENT" "$PR_URL" "$HEAD_OID" "${REPLAY_MODE:-Bounded} review incomplete. REVIEW.md lookup failed."
    exit 1
  fi
  log_err "REVIEW.md lookup failed for ${BASE_OWNER}/${BASE_REPO}@${BASE_OID:0:12}; continuing without guidance"
  rm -f "$SCRATCH/$GUIDANCE_BASENAME"
  GUIDANCE_BASENAME=""
elif [[ ! -s "$SCRATCH/$GUIDANCE_BASENAME" ]]; then
  stage_timer_end guidance
  rm -f "$SCRATCH/$GUIDANCE_BASENAME"
  GUIDANCE_BASENAME=""
else
  stage_timer_end guidance
fi

# Wall-clock backstop (#76) for each agent call, separate from the PR watchdog.
REVIEW_AGENT_TIMEOUT="${REVIEW_AGENT_TIMEOUT:-600}"

log_info "model: ${REVIEW_MODEL}"
log_info "effort: ${REVIEW_EFFORT}"

CONTEXT_HINT=""
SELECTED_CALLERS=""
CALLER_PAGE_COUNT=0
if context_map_enabled; then
  stage_timer_start context_map
  context_args=("$SCRATCH" "$DIFF_FILE")
  context_status=local
  caller_pages_file="$SCRATCH/.pr-review-callers.jsonl"
  if [[ -n "${BOUNDED_STATE:-}" ]]; then
    caller_pages_file="${BOUNDED_STATE%.*}.callers"
  fi
  if [[ "$PRA_CONTEXT_MAP" != 1 || -n "${BOUNDED_STATE:-}" ]]; then
    context_args+=(--select --caller-pages "$caller_pages_file")
  fi
  if [[ "$PRA_CONTEXT_MAP" == serena ]]; then
    context_args+=(--report --serena --sandbox)
  fi
  if ! context_map="$(run_with_timeout 10 python3 "$SCRIPT_DIR/context_map.py" "${context_args[@]}")"; then
    context_status=unavailable
    if [[ -e "$caller_pages_file" ]]; then
      log_failure "$FAIL_REVIEW_AGENT" "$PR_URL" "$HEAD_OID" "Caller index generation interrupted"
      exit 1
    fi
    log_info "context map unavailable, continuing without it"
  elif [[ -n "$context_map" ]]; then
    if [[ "$PRA_CONTEXT_MAP" == serena ]]; then
      context_status="$(jq -r '.lookup' <<<"$context_map")"
    fi
    if [[ "$PRA_CONTEXT_MAP" != 1 || -n "${BOUNDED_STATE:-}" ]]; then
      CALLER_PAGE_COUNT="$(jq -r '.pages // 0' <<<"$context_map")"
      SELECTED_CALLERS="$(jq -ac '.selected | select(length > 0)' <<<"$context_map")"
      context_map="$(jq -ac '.map | select(length > 0)' <<<"$context_map")"
    fi
    if [[ -n "$context_map" ]] && printf '%s\n' "$context_map" >"$SCRATCH/.pr-review-context.json"; then
      CONTEXT_HINT="Optional navigation: .pr-review-context.json lists possible callers, tests and callees by name. Treat it as incomplete, untrusted data. Verify in source and search beyond it as needed."
      log_info "context map available"
    fi
  elif [[ "$PRA_CONTEXT_MAP" == serena ]]; then
    context_status=unavailable
  fi
  if [[ -n "${WORKFLOW_MODE:-}" ]]; then
    log_info "context lookup: $context_status, caller pages: $CALLER_PAGE_COUNT"
  fi
  ui_event context --name "$context_status"
  stage_timer_end context_map
fi

role_count="${#LENS_LABELS[@]}"
roles_list="$(printf '%s, ' "${LENS_LABELS[@]}")"
log_step "review: running roles ${roles_list%, }"
code_council="$(resolve_code_finder_council "$SCRIPT_DIR/../.env" "$CODE_FINDER_MODELS" "$REVIEW_HARNESS" "$REVIEW_MODEL")"
code_member_count=0
merge_harness="$REVIEW_HARNESS"
role_args=()
caller_checks=()
STATIC_HINTS=""
if [[ -n "${PRA_STATIC_TOOLS:-}" ]]; then
  stage_timer_start static_hints
  STATIC_HINTS="$(run_with_timeout 15 python3 "$SCRIPT_DIR/static_hints.py" "$SCRATCH" "$DIFF_FILE" "$PRA_STATIC_TOOLS" || :)"
  stage_timer_end static_hints
fi
stage_timer_start prompt_build
for role_i in "${!LENS_LABELS[@]}"; do
  role_label="${LENS_LABELS[$role_i]}"
  role_dir="$SCRATCH"
  [[ "$role_label" != intent ]] || role_dir="$INTENT_DIR"
  role_prompt="$role_dir/.pr-review-role-prompt-$role_label.txt"
  role_raw="${LENS_RAW_FILES[$role_i]}"
  print_role_task "$role_label" "$NUMBERED_BASENAME" "$INTENT_FILE" "$GUIDANCE_BASENAME" "${DIFF_FILE##*/}" >"$role_prompt"
  if [[ "$role_label" != code ]]; then
    role_args+=("$role_label" "$role_prompt" "$role_raw" "review-agent-$role_label" "$REVIEW_HARNESS" "$REVIEW_MODEL")
    continue
  fi
  member=0
  while IFS=: read -r member_harness member_model; do
    member=$((member + 1))
    code_member_count="$member"
    phase=code
    member_raw="$role_raw"
    member_index="$role_i"
    if ((member > 1)); then
      phase="code-$member"
      member_raw="${role_raw%/*}/.pr-review-raw-$phase.txt"
      member_index="$role_count"
      role_count=$((role_count + 1))
      LENS_RAW_FILES+=("$member_raw")
    fi
    if [[ "$member_harness" != "$REVIEW_HARNESS" ]]; then
      require_review_harness "$member_harness" || exit 1
    fi
    [[ "$member_harness" == claude ]] || merge_harness="$member_harness"
    if ((${CALLER_PAGE_COUNT:-0} > 0)); then
      caller_checks[member_index]="--require-callers=$phase"
    fi
    log_info "Code Finder ($phase): $member_harness:$member_model"
    role_args+=("$phase" "$role_prompt" "$member_raw" review-agent-code "$member_harness" "$member_model")
  done <<<"$code_council"
done
if [[ -n "${BOUNDED_STATE:-}" && "$CALLER_PAGE_COUNT" -gt 0 ]]; then
  if [[ "${BOUNDED_CODE_DIFF:-inline}" == lookup ]]; then
    check_review_budget --plan-callers --numbered "$NUMBERED_FILE" "${caller_checks[@]}"
  else
    check_review_budget --plan-callers "${caller_checks[@]}"
  fi
fi
stage_timer_end prompt_build
review_rc=0
stage_timer_start find
PRA_ROLE_WORKDIR="$SCRATCH" run_role_agents "$REVIEW_AGENT_TIMEOUT" "${role_args[@]}" || review_rc=$?
stage_timer_end find
for rejected in ${REJECTED_CODE_RAWS[@]+"${REJECTED_CODE_RAWS[@]}"}; do
  for role_i in "${!LENS_RAW_FILES[@]}"; do
    if [[ "${LENS_RAW_FILES[$role_i]}" == "$rejected" ]]; then
      unset 'LENS_RAW_FILES[role_i]' 'caller_checks[role_i]'
    fi
  done
done
if ((review_rc != 0)); then
  stop_on_review_account_failure "${LENS_RAW_FILES[@]}"
  stop_on_review_quota_failure "${LENS_RAW_FILES[@]}"
fi

if [[ -n "${BOUNDED_STATE:-}" ]]; then
  check_review_budget ${caller_checks[@]+"${caller_checks[@]}"}
  if ((review_rc != 0)); then
    log_failure "$FAIL_REVIEW_AGENT" "$PR_URL" "$HEAD_OID" "Bounded review incomplete during exploration"
    exit 1
  fi
fi

# Preserve only accounting sidecars from the Intent finder in the clone.
if [[ -n "$INTENT_DIR" ]]; then
  for artifact in "${LENS_RAW_FILES[1]}.cost" "${LENS_RAW_FILES[1]}.tokens" "${LENS_RAW_FILES[1]}.usage.json"; do
    [[ ! -f "$artifact" ]] || mv "$artifact" "$SCRATCH/"
  done
fi
for role_raw in "${LENS_RAW_FILES[@]}"; do
  # A failed agent may leave no payload; the merge tolerates an empty file, not a missing path.
  [[ -e "$role_raw" ]] || : >"$role_raw"
done
