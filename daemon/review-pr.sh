#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/lib.sh"

REVIEW_CHECK_ACCOUNT=1
REVIEW_RETRY_ARGS=("$@")

offer_review_model_retry() {
  local answer
  if [[ "${PR_REVIEW_FROM_POLL:-0}" == 1 || "${PR_REVIEW_MODEL_RETRY:-0}" == 1 ]] ||
    [[ ! -t 0 || ! -t 1 || ! -t 2 ]]; then
    return 0
  fi
  printf 'Pick another review model and retry this PR? [y/N] ' >&2
  IFS= read -r -t "${PR_REVIEW_ANSWER_TIMEOUT_SECONDS:-120}" answer || return 0
  case "$answer" in
    y | Y | yes | YES)
      unset REVIEW_HARNESS REVIEW_MODEL REVIEW_EFFORT CODE_FINDER_COUNCIL_MODELS
      bash "$SCRIPT_DIR/../bin/setup-model.sh" || return 0
      export PR_REVIEW_MODEL_RETRY=1
      exec bash "$SCRIPT_DIR/review-pr.sh" "${REVIEW_RETRY_ARGS[@]}"
      ;;
  esac
}

# shellcheck source=daemon/review-stage-init.sh
source "$SCRIPT_DIR/review-stage-init.sh"
# shellcheck source=daemon/review-stage-checkout.sh
source "$SCRIPT_DIR/review-stage-checkout.sh"
# shellcheck source=daemon/review-stage-find.sh
source "$SCRIPT_DIR/review-stage-find.sh"
# shellcheck source=daemon/review-stage-verify.sh
source "$SCRIPT_DIR/review-stage-verify.sh"
# shellcheck source=daemon/review-stage-publish.sh
source "$SCRIPT_DIR/review-stage-publish.sh"
