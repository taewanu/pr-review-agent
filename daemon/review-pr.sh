#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/lib.sh"

REVIEW_CHECK_ACCOUNT=1
REVIEW_RETRY_ARGS=("$@")

offer_review_model_retry() {
  [[ "${PR_REVIEW_MODEL_RETRY:-0}" != 1 ]] || return 0
  ask_to_setup_review_model 'Pick another review model and retry this PR?' || return 0
  run_review_model_setup || return 0
  export PR_REVIEW_MODEL_RETRY=1
  exec bash "$SCRIPT_DIR/review-pr.sh" "${REVIEW_RETRY_ARGS[@]}"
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
