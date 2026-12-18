#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$SCRIPT_DIR/../daemon/lib.sh"
dotenv="${1:-$SCRIPT_DIR/../.env}"
if [[ "${PRA_TUI_EFFECTIVE:-0}" != 1 ]]; then
  unset REVIEW_HARNESS REVIEW_MODEL REVIEW_EFFORT CODE_FINDER_COUNCIL_MODELS
  unset RISK_CHECK_MODEL INTENT_FINDER_MODEL SECURITY_FINDER_MODEL
  unset CODE_VERIFIER_MODEL INTENT_VERIFIER_MODEL SECURITY_VERIFIER_MODEL
fi
unset MAX_PARALLEL
steps='{}'
for step in risk-check intent security verifier-code verifier-intent verifier-security; do
  key="$(step_model_key "$step")"
  steps="$(jq --arg step "$step" --arg value "$(resolve_tunable "$key" "$dotenv")" '. + {($step): $value}' <<<"$steps")"
done
jq -n \
  --arg harness "$(resolve_tunable REVIEW_HARNESS "$dotenv")" \
  --arg model "$(resolve_tunable REVIEW_MODEL "$dotenv")" \
  --arg effort "$(resolve_tunable REVIEW_EFFORT "$dotenv")" \
  --arg council "$(resolve_tunable CODE_FINDER_COUNCIL_MODELS "$dotenv")" \
  --arg maxParallel "$(resolve_tunable MAX_PARALLEL "$dotenv")" \
  --argjson steps "$steps" \
  --arg defaultModel "$(REVIEW_MODEL='' resolve_review_model /dev/null claude)" \
  '{settings: {harness: (if $harness == "" then "claude" else $harness end), model: $model,
    effort: (if $effort == "" then "high" else $effort end), council: $council,
    maxParallel: (if $maxParallel == "" then "1" else $maxParallel end), steps: $steps}, defaultModel: $defaultModel}'
