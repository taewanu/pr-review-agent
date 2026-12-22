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
max_parallel_src="$dotenv"
[[ -e "$max_parallel_src" ]] || max_parallel_src="$SCRIPT_DIR/../templates/.env.example"
default_model="$(REVIEW_MODEL='' resolve_review_model /dev/null claude)"

step_specs=()
for step in risk-check intent security verifier-code verifier-intent verifier-security; do
  step_specs+=("step:${step}=$(step_model_key "$step")")
done
for step in risk-check code code-2 intent security verifier-code verifier-intent verifier-security; do
  step_specs+=("effort:${step}=$(step_effort_key "$step")")
done

python3 - "$dotenv" "$max_parallel_src" "$default_model" "${step_specs[@]}" <<'PY'
import json
import os
import re
import sys
from pathlib import Path

dotenv_path = Path(sys.argv[1])
max_parallel_path = Path(sys.argv[2])
default_model = sys.argv[3]
specs = sys.argv[4:]

dotenv_lines: list[str] = []
if dotenv_path.is_file() and os.access(dotenv_path, os.R_OK):
    dotenv_lines = dotenv_path.read_text(errors="replace").splitlines()

# Match daemon/lib-config.sh resolve_tunable: env wins, else first ^KEY= line with quotes stripped.
dotenv_first: dict[str, str] = {}
for line in dotenv_lines:
    if "=" not in line:
        continue
    k, v = line.split("=", 1)
    if k not in dotenv_first:
        dotenv_first[k] = v.replace('"', "").replace("'", "")


def resolve_tunable(key: str) -> str:
    val = os.environ.get(key, "")
    if val:
        return val
    return dotenv_first.get(key, "")


max_parallel = ""
if max_parallel_path.is_file():
    for raw in max_parallel_path.read_text(errors="replace").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = re.match(r"^\s*MAX_PARALLEL\s*=\s*(.*)$", raw)
        if not m:
            continue
        v = m.group(1)
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
            v = v[1:-1]
        max_parallel = v.strip()
    if max_parallel.isdigit() and int(max_parallel) > 0:
        max_parallel = str(int(max_parallel))

steps: dict[str, str] = {}
step_efforts: dict[str, str] = {}
for spec in specs:
    kind, rest = spec.split(":", 1)
    step, key = rest.split("=", 1)
    value = resolve_tunable(key)
    if kind == "step":
        steps[step] = value
    else:
        step_efforts[step] = value

harness = resolve_tunable("REVIEW_HARNESS") or "claude"
effort = resolve_tunable("REVIEW_EFFORT") or "high"
payload = {
    "settings": {
        "harness": harness,
        "model": resolve_tunable("REVIEW_MODEL"),
        "effort": effort,
        "council": resolve_tunable("CODE_FINDER_COUNCIL_MODELS"),
        "maxParallel": max_parallel or "1",
        "steps": steps,
        "stepEfforts": step_efforts,
    },
    "defaultModel": default_model,
}
print(json.dumps(payload))
PY
