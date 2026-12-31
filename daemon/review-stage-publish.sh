# shellcheck shell=bash
# shellcheck disable=SC2034,SC2154

stage_timer_start publish
if [[ -n "${WORKFLOW_HEAD:-}" ]]; then
  current_meta="$(derive_pr_metadata "$PR_URL")" || exit 1
  check_workflow_head "$(jq -r '.headRefOid' <<<"$current_meta")"
fi

if [[ -n "${REPLAY_MODE:-}" ]]; then
  jq --arg mode "$REPLAY_MODE" --arg repo "$BASE_OWNER/$BASE_REPO" --argjson pr "$PR_NUMBER" \
    --arg head "$HEAD_OID" --arg base "$BASE_OID" '
    {mode:$mode, repo:$repo, pr:$pr, head_sha:$head, base_sha:$base,
      source:(.source // "operator-pinned Git trees"),
      omitted:(if $mode == "code-only" then ["title","body","commits","linked_issues"] else [] end)}
  ' <<<"$review_meta" >"$SCRATCH/.pr-review-replay.json"
fi

if [[ $DRY_RUN -eq 1 ]]; then
  ui_event phase-start --name publish --message "Rendering dry-run review payload"
else
  ui_event phase-start --name publish --message "Combining verified findings and posting review"
fi

review_url=""
coverage_note=""
if [[ -n "${LIMITED_ROLES:-}" ]]; then
  coverage_note="Limited source exploration for $LIMITED_ROLES. Some optional lookups could not be completed."
  if [[ $DRY_RUN -eq 1 ]]; then
    jq --arg note "$coverage_note" '.summary += ("\n\n" + $note)' "$FINDINGS_FILE" >"$CODE_DIR/limited.json"
    mv "$CODE_DIR/limited.json" "$FINDINGS_FILE"
  fi
fi
if [[ "${WORKFLOW_MODE:-}" == test && -n "${BOUNDED_STATE:-}" ]]; then
  python3 "$SCRIPT_DIR/review_budget.py" "$BOUNDED_STATE" >"$SCRATCH/.pr-review-budget.json"
fi
if [[ "$new_findings_total" -gt 0 || -n "${WORKFLOW_MODE:-}" ]]; then
  token_usage="$(python3 "$SCRIPT_DIR/review_tokens.py" "$SCRATCH" ${CODE_DIR:+"$CODE_DIR"})"
  if [[ -n "${WORKFLOW_MODE:-}" ]]; then
    log_info "${token_usage:-Token usage unavailable}"
  fi
fi
if [[ "$new_findings_total" -gt 0 ]]; then
  post_summary="$SUMMARY_FILE"
  if [[ -n "$coverage_note" ]]; then
    post_summary="$CODE_DIR/post-summary.txt"
    cat "$SUMMARY_FILE" >"$post_summary"
    printf '\n%s\n' "$coverage_note" >>"$post_summary"
  fi
  post_args=(
    --owner "$BASE_OWNER"
    --repo "$BASE_REPO"
    --number "$PR_NUMBER"
    --head-sha "$HEAD_OID"
    --head-repo-url "$HEAD_REPO_URL"
    --summary-file "$post_summary"
    --payload-file "$PAYLOAD_FILE"
    --anchored "$ANCHORED_FILE"
    --file-level "$FILE_LEVEL_FILE"
    --unanchored "$UNANCHORED_FILE"
    --dropped-combo "$DROPPED_COMBO"
    --token-usage "$token_usage"
    --app-slug "$PRA_BOT_LOGIN_GQL"
  )
fi

if [[ "$new_findings_total" -gt 0 && $DRY_RUN -eq 1 ]]; then
  log_info "dry-run: ${new_findings_total} finding(s), posting nothing"
  if ! bash "$SCRIPT_DIR/create-review.sh" "${post_args[@]}" --dry-run >/dev/null 2>"$POST_ERR"; then
    cat "$POST_ERR" >&2
    log_failure "$(extract_category "$POST_ERR")" "$PR_URL" "$HEAD_OID" "review preview failed"
    exit 1
  fi
elif [[ "$new_findings_total" -gt 0 ]]; then
  log_step "submitting review"
  if [[ -n "${WORKFLOW_HEAD:-}" ]]; then
    post_args+=(--require-current-head)
  fi
  post_args+=(--app-id "$APP_ID" --installation-id "$PRA_INSTALLATION_ID")
  if ! bash "$SCRIPT_DIR/create-review.sh" "${post_args[@]}" >"$POST_OUT" 2>"$POST_ERR"; then
    cat "$POST_ERR" >&2
    category="$(extract_category "$POST_ERR")"
    log_failure "$category" "$PR_URL" "$HEAD_OID" "review POST failed"
    exit 1
  fi
  review_id="$(jq -r '.id // empty' "$POST_OUT" 2>/dev/null || true)"
  review_url="$(jq -r '.html_url // empty' "$POST_OUT" 2>/dev/null || true)"
  log_ok "submitted review${review_id:+ #$review_id}"
  # Surface file-level POST failures even on success: the finding fell back
  # to the body and the rest of stderr isn't shown.
  file_level_failed="$(extract_file_level_failed "$POST_ERR")"
  if [[ "$file_level_failed" -gt 0 ]]; then
    threaded_count=$((threaded_count - file_level_failed))
    advisory_count=$((advisory_count + file_level_failed))
    log_info "${file_level_failed} file-level comment(s) failed to post; rendered in the review body"
    cat "$POST_ERR" >&2
  fi
elif [[ $DRY_RUN -eq 1 ]]; then
  # A zero-finding eval is a result, not a pipeline failure.
  log_info "dry-run: no findings at $HEAD_OID, posting nothing"
else
  log_info "no new findings at $HEAD_OID; skipping review object (ADR 0020)"
fi

if [[ $DRY_RUN -eq 1 && $KEEP_SCRATCH -eq 1 ]]; then
  emit_dryrun_contract "$new_findings_total"
elif [[ $DRY_RUN -eq 1 ]]; then
  result_args=("$FINDINGS_FILE")
  if [[ "$new_findings_total" -gt 0 ]]; then
    result_args+=("$PAYLOAD_FILE")
  fi
  if ! save_dry_run_result "${result_args[@]}"; then
    log_failure "$FAIL_UNKNOWN" "$PR_URL" "$HEAD_OID" "could not save dry-run results"
    exit 1
  fi
fi

STATUS_DONE=1

delta_args=()
if [[ -n "$LAST_SHA" && $DRY_RUN -eq 0 ]]; then
  push_fixed=0
  if ! current_head="$(run_with_app_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" \
    --timeout "${GH_API_CALL_TIMEOUT:-90}" \
    gh api "repos/${BASE_OWNER}/${BASE_REPO}/pulls/${PR_NUMBER}" --jq .head.sha)" ||
    [[ -z "$current_head" || "$current_head" != "$HEAD_OID" ]]; then
    log_info "resolution skipped: PR head is unavailable or changed"
  else
    log_step "commit-driven resolution"
    resolution || log_info "resolution skipped (non-fatal)"
  fi
  delta_args=(--new "$threaded_count" --fixed "$push_fixed")
fi

# Read fresh threads after posting and resolving; a read failure can't undo a landed review.
if [[ $DRY_RUN -eq 0 ]]; then
  log_step "rendering status index"
  index_threads_file="$SCRATCH/.pr-review-index-threads.json"
  index_block=""
  if fetch_open_review_threads "$BASE_OWNER" "$BASE_REPO" "$PR_NUMBER" >"$index_threads_file" &&
    open_findings="$(count_open_findings "$index_threads_file" "$PRA_BOT_LOGIN_GQL")"; then
    review_state="$(review_state_for_open_threads "$open_findings" "${LIMITED_ROLES:-}")"
    index_block="$(python3 "$SCRIPT_DIR/findings_index.py" \
      --threads "$index_threads_file" --operator "$PRA_BOT_LOGIN_GQL" \
      --advisory "$advisory_count" --review-url "$review_url" \
      --summary-file "$SUMMARY_FILE" \
      ${delta_args[@]+"${delta_args[@]}"} 2>/dev/null || true)"
  else
    log_info "could not verify open review threads (non-fatal)"
    review_state=threads_unavailable
  fi
  if [[ -n "$coverage_note" ]]; then
    if [[ "$index_block" == '**No findings**'* ]]; then
      index_block="${index_block#'**No findings**'}"
    fi
    index_block="> $coverage_note"$'\n<!-- pr-review-agent:limited -->\n\n'"$index_block"
  fi
  status_trail_block="$(printf '%s' "$STATUS_TRAIL_PRIOR" |
    python3 "$SCRIPT_DIR/status_trail.py" \
      --add-sha "${HEAD_OID:0:7}" --add-time "$(date -u +'%Y-%m-%d %H:%M UTC')" \
      2>/dev/null || true)"
  reviewed_body="$(render_status_comment \
    "$(render_status_headline "$PRA_BOT_LOGIN_GQL" "$review_state" \
      "$(status_sha_link "$HEAD_REPO_URL" "$HEAD_OID")" "$HEAD_OID")" \
    "$STATUS_SCOPE" "$STATUS_FILE_COUNT" "$STATUS_FILES" "$index_block" "$status_trail_block" \
    "$HEAD_OID" "$PRA_BOT_LOGIN_GQL")"
  edit_status_comment "$BASE_OWNER" "$BASE_REPO" "$STATUS_COMMENT_ID" "$reviewed_body"

  conclude_review_check "$BASE_OWNER" "$BASE_REPO" "$CHECK_RUN_ID" "$review_state" || true
  CHECK_RUN_CONCLUDED=1
fi

stage_timer_end publish
ui_event phase-end --name publish --code 0
log_total_review_cost
log_step "done"
