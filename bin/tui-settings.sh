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
  unset RISK_CHECK_EFFORT CODE_FINDER_EFFORT CODE_FINDER_2_EFFORT
  unset INTENT_FINDER_EFFORT SECURITY_FINDER_EFFORT
  unset CODE_VERIFIER_EFFORT INTENT_VERIFIER_EFFORT SECURITY_VERIFIER_EFFORT
fi
unset MAX_PARALLEL
steps='{}'
for step in risk-check intent security verifier-code verifier-intent verifier-security; do
  key="$(step_model_key "$step")"
  steps="$(jq --arg step "$step" --arg value "$(resolve_tunable "$key" "$dotenv")" '. + {($step): $value}' <<<"$steps")"
done
step_efforts='{}'
for step in risk-check code code-2 intent security verifier-code verifier-intent verifier-security; do
  key="$(step_effort_key "$step")"
  step_efforts="$(jq --arg step "$step" --arg value "$(resolve_tunable "$key" "$dotenv")" '. + {($step): $value}' <<<"$step_efforts")"
done
max_parallel_src="$dotenv"
[[ -e "$max_parallel_src" ]] || max_parallel_src="$SCRIPT_DIR/../templates/.env.example"
max_parallel="$(
  python3 - "$max_parallel_src" <<'PY'
import re, sys
from pathlib import Path

path = Path(sys.argv[1])
if not path.is_file():
    sys.exit(0)
val = ""
for raw in path.read_text(errors="replace").splitlines():
    if not raw.strip() or raw.lstrip().startswith("#"):
        continue
    m = re.match(r"^\s*MAX_PARALLEL\s*=\s*(.*)$", raw)
    if not m:
        continue
    v = m.group(1)
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
        v = v[1:-1]
    val = v.strip()
if val.isdigit() and int(val) > 0:
    val = str(int(val))
sys.stdout.write(val)
PY
)"
jq -n \
  --arg harness "$(resolve_tunable REVIEW_HARNESS "$dotenv")" \
  --arg model "$(resolve_tunable REVIEW_MODEL "$dotenv")" \
  --arg effort "$(resolve_tunable REVIEW_EFFORT "$dotenv")" \
  --arg council "$(resolve_tunable CODE_FINDER_COUNCIL_MODELS "$dotenv")" \
  --arg maxParallel "$max_parallel" \
  --argjson steps "$steps" \
  --argjson stepEfforts "$step_efforts" \
  --arg defaultModel "$(REVIEW_MODEL='' resolve_review_model /dev/null claude)" \
  '{settings: {harness: (if $harness == "" then "claude" else $harness end), model: $model,
    effort: (if $effort == "" then "high" else $effort end), council: $council,
    maxParallel: (if $maxParallel == "" then "1" else $maxParallel end), steps: $steps,
    stepEfforts: $stepEfforts}, defaultModel: $defaultModel}'
