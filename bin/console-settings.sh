#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/../daemon/lib.sh"
dotenv="${1:-$SCRIPT_DIR/../.env}"
unset REVIEW_HARNESS REVIEW_MODEL REVIEW_EFFORT CODE_FINDER_COUNCIL_MODELS
jq -n \
  --arg harness "$(resolve_tunable REVIEW_HARNESS "$dotenv")" \
  --arg model "$(resolve_tunable REVIEW_MODEL "$dotenv")" \
  --arg effort "$(resolve_tunable REVIEW_EFFORT "$dotenv")" \
  --arg council "$(resolve_tunable CODE_FINDER_COUNCIL_MODELS "$dotenv")" \
  --arg defaultModel "$(REVIEW_MODEL='' resolve_review_model /dev/null claude)" \
  '{settings: {harness: (if $harness == "" then "claude" else $harness end), model: $model,
    effort: (if $effort == "" then "high" else $effort end), council: $council}, defaultModel: $defaultModel}'
