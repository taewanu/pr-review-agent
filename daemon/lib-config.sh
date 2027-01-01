# shellcheck shell=bash

require_commands() {
  local cmd
  for cmd in "$@"; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      log_err "missing '$cmd' on PATH"
      return 1
    fi
  done
}

# Parse .env as data rather than sourcing it, so a setting cannot run code.
# Subprocesses see only settings the shell resolves and exports.
resolve_tunable() {
  local key="$1" dotenv="$2" val
  val="${!key:-}"
  if [[ -z "$val" && -r "$dotenv" ]]; then
    # A missing key is normal under pipefail; tolerate only the grep exit.
    val="$({ grep -E "^${key}=" "$dotenv" || true; } | head -1 | cut -d= -f2- | tr -d '"'\''')"
  fi
  printf '%s' "$val"
}

# Resolve the model centrally so callers don't drift. An empty --model is invalid,
# and Codex and agy cannot use the default Claude model.
resolve_review_model() {
  local model
  model="$(resolve_tunable REVIEW_MODEL "$1")"
  if [[ "${2:-}" == codex && (-z "$model" || "$model" == claude-*) ]]; then
    log_err "REVIEW_HARNESS=codex needs REVIEW_MODEL (env or .env) set to a model the codex CLI accepts; '${model:-the default}' is a Claude model"
    return 1
  fi
  if [[ "${2:-}" == agy && -z "$model" ]]; then
    log_err "REVIEW_HARNESS=agy needs REVIEW_MODEL (env or .env) set to a model agy models lists, without its effort suffix"
    return 1
  fi
  printf '%s' "${model:-claude-opus-5-5}"
}

step_model_key() {
  case "$1" in
    risk-check) printf RISK_CHECK_MODEL ;;
    intent) printf INTENT_FINDER_MODEL ;;
    security) printf SECURITY_FINDER_MODEL ;;
    verifier-code) printf CODE_VERIFIER_MODEL ;;
    verifier-intent) printf INTENT_VERIFIER_MODEL ;;
    verifier-security) printf SECURITY_VERIFIER_MODEL ;;
    *) return 1 ;;
  esac
}

step_effort_key() {
  case "$1" in
    risk-check) printf RISK_CHECK_EFFORT ;;
    code | code-1) printf CODE_FINDER_EFFORT ;;
    code-2) printf CODE_FINDER_2_EFFORT ;;
    intent) printf INTENT_FINDER_EFFORT ;;
    security) printf SECURITY_FINDER_EFFORT ;;
    verifier-code) printf CODE_VERIFIER_EFFORT ;;
    verifier-intent) printf INTENT_VERIFIER_EFFORT ;;
    verifier-security) printf SECURITY_VERIFIER_EFFORT ;;
    *) return 1 ;;
  esac
}

default_step_target() {
  case "$1:$2" in
    risk-check:claude | verifier-*:claude) printf 'claude:haiku\n' ;;
    risk-check:agy | verifier-*:agy) printf 'agy:gemini-4-neon\n' ;;
    risk-check:codex | verifier-*:codex) printf 'codex:gpt-5.6-luna\n' ;;
    *) printf '%s:%s\n' "$2" "$3" ;;
  esac
}

parse_step_target() {
  local step="$1" spec="$2" harness="$3" review_model="$4"
  if [[ -z "$spec" ]]; then
    default_step_target "$step" "$harness" "$review_model"
  elif [[ "$spec" == *,* ]]; then
    log_err "$(step_model_key "$step") takes one model"
    return 1
  else
    parse_code_finder_models "$spec" "$harness"
  fi
}

step_effort() {
  local step="$1" spec="$2" target="$3" review_model="$4" effort="$5"
  if [[ -n "${6:-}" ]]; then
    if ! valid_effort "$6"; then
      log_err "$(step_effort_key "$step") must be one of: $REVIEW_EFFORT_LEVELS"
      return 1
    fi
    printf '%s' "$6"
  elif [[ -z "$spec" && ("$step" == risk-check || "$step" == verifier-*) ]]; then
    printf low
  elif [[ "$step" != risk-check ]]; then
    printf '%s' "$effort"
  elif [[ "${target%%:*}" == claude ]]; then
    printf low
  elif [[ "${target#*:}" == "$review_model" ]]; then
    printf '%s' "$effort"
  fi
}

valid_effort() {
  [[ -n "$1" && "$1" != *[[:space:]]* && " $REVIEW_EFFORT_LEVELS " == *" $1 "* ]]
}

resolve_step_effort() {
  local key override
  key="$(step_effort_key "$1")" || return 1
  override="$(resolve_tunable "$key" "$2")"
  step_effort "$1" "$3" "$4" "$5" "$6" "$override"
}

resolve_step_settings() {
  local key spec target effort
  key="$(step_model_key "$1")" || return 1
  spec="$(resolve_tunable "$key" "$2")"
  target="$(parse_step_target "$1" "$spec" "$3" "$4")" || return 1
  effort="$(resolve_step_effort "$1" "$2" "$spec" "$target" "$4" "$5")" || return 1
  printf '%s:%s:%s\n' "${target%%:*}" "$effort" "${target#*:}"
}

resolve_review_fallbacks() {
  local spec targets target
  spec="$(resolve_tunable REVIEW_FALLBACK_MODELS "$1")"
  [[ -n "$spec" ]] || return 0
  targets="$(parse_code_finder_models "$spec" explicit REVIEW_FALLBACK_MODELS)" || return 1
  while IFS= read -r target; do
    case "$target" in
      codex:* | agy:gemini-*) ;;
      *)
        log_err "REVIEW_FALLBACK_MODELS requires codex:model or agy:gemini-model"
        return 1
        ;;
    esac
  done <<<"$targets"
  printf '%s\n' "$targets"
}

workflow_codex_catalog() {
  run_with_timeout 20 bash "$SCRIPT_DIR/../bin/setup-model.sh" --list-models --harness codex
}

select_workflow_models() {
  local catalog model levels luna="" terra=""
  if ! catalog="$(workflow_codex_catalog)"; then
    log_err "Cannot check Codex models. Run bash bin/setup-model.sh --list-models --harness codex."
    return 1
  fi
  while IFS=$'\t' read -r model levels; do
    [[ ",$levels," == *,low,* && "$model" =~ ^gpt-[0-9]+([.][0-9]+)*-(luna|terra)$ ]] || continue
    case "$model" in
      gpt-5.6-luna) luna="$model" ;;
      *-luna) luna="${luna:-$model}" ;;
      *-terra) terra="${terra:-$model}" ;;
    esac
  done <<<"$catalog"
  if [[ -z "$luna" ]]; then
    log_err "Workflow requires a Codex Luna model with low effort. Check the account or run with your configured models without a workflow flag."
    return 1
  fi
  REVIEW_MODEL="$luna"
  CODE_FINDER_COUNCIL_MODELS="codex:$luna"
  if [[ -n "$terra" ]]; then
    CODE_FINDER_COUNCIL_MODELS+=",codex:$terra"
  else
    log_info "No Codex Terra model supports low effort on this account. Using one Code Finder."
  fi
}

resolve_code_finder_council() {
  local count="$2" harness="$3" model="$4" configured parsed
  configured="$(resolve_tunable CODE_FINDER_COUNCIL_MODELS "$1")"
  if [[ -z "$configured" ]]; then
    if ((count > 1)); then
      log_info "CODE_FINDER_COUNCIL_MODELS is unset; running one Code Finder ($harness:$model). Run bash bin/setup-model.sh to configure the council."
    fi
    printf '%s:%s\n' "$harness" "$model"
    return
  fi
  parsed="$(parse_code_finder_models "$configured" "$harness")" || return 1
  head -n "$count" <<<"$parsed"
}

parse_code_finder_models() {
  local spec selected_harness selected_model i entries=() selected=()
  local setting="${3:-CODE_FINDER_COUNCIL_MODELS}"
  if [[ "$1" == *$'\n'* || "$1" == *, ]]; then
    log_err "$setting must be a comma-separated list of models"
    return 1
  fi
  IFS=, read -r -a entries <<<"$1"
  for ((i = 0; i < ${#entries[@]}; i++)); do
    spec="${entries[$i]}"
    spec="${spec#"${spec%%[![:space:]]*}"}"
    spec="${spec%"${spec##*[![:space:]]}"}"
    selected_harness="$2"
    selected_model="$spec"
    if [[ "$spec" == *:* ]]; then
      selected_harness="${spec%%:*}"
      selected_model="${spec#*:}"
    fi
    if [[ "$selected_harness" != claude && "$selected_harness" != codex && "$selected_harness" != agy ]] ||
      [[ -z "$selected_model" || "$selected_model" == -* || "$selected_model" == *:* || ! "$selected_model" =~ $DOTENV_VALUE_RE ]] ||
      [[ "$selected_harness" == codex && "$selected_model" == claude-* ]]; then
      log_err "$setting entry $((i + 1)) must be a model or harness:model"
      return 1
    fi
    if ((i > 0)) && [[ " ${selected[*]} " == *" $selected_harness:$selected_model "* ]]; then
      log_err "$setting must list distinct models"
      return 1
    fi
    selected+=("$selected_harness:$selected_model")
  done
  printf '%s\n' "${selected[@]}"
}

# Pin effort so a model change doesn't silently change review depth. Claude
# warns and uses its model default if effort is invalid.
resolve_review_effort() {
  local effort default=high
  effort="$(resolve_tunable REVIEW_EFFORT "$1")"
  if [[ -z "$effort" ]]; then
    effort="$default"
  elif ! valid_effort "$effort"; then
    log_info "ignoring invalid REVIEW_EFFORT='${effort}', using default ${default}"
    effort="$default"
  fi
  printf '%s' "$effort"
}

REVIEW_EFFORT_LEVELS="low medium high xhigh max"

resolve_review_harness() {
  local harness
  harness="$(resolve_tunable REVIEW_HARNESS "$1")"
  case "${harness:-claude}" in
    claude | codex | agy) printf '%s' "${harness:-claude}" ;;
    *)
      log_err "REVIEW_HARNESS='${harness}' is not claude, codex, or agy"
      return 1
      ;;
  esac
}

DOTENV_VALUE_RE='^[]A-Za-z0-9._:/@[-]*$'

# Rename beside the resolved .env so readers never see a partial file and a
# symlinked .env still points to the updated file. Stage under an ignored name.
set_dotenv_keys() (
  dotenv="$1"
  shift
  for pair in "$@"; do
    value="${pair#*=}"
    [[ "${pair%%=*}" != CODE_FINDER_COUNCIL_MODELS ]] || value="${value//,/}"
    if [[ "$pair" != *=* || ! "${pair%%=*}" =~ ^[A-Z_][A-Z0-9_]*$ || ! "$value" =~ $DOTENV_VALUE_RE ]]; then
      log_err "not writing ${pair%%=*}: the value has a character other than letters, digits, and . _ : / @ [ ] -"
      exit 1
    fi
  done
  real="$(physical_path "$dotenv")" || exit 1
  src="$real"
  if [[ -e "$src" && ! -w "$src" ]]; then
    log_err "${dotenv} is not writable, so it is unchanged; make it writable with chmod u+w and re-run"
    exit 1
  fi
  [[ -e "$src" ]] || src="$(dirname "${BASH_SOURCE[0]}")/../templates/.env.example"
  tmpdir=""
  trap 'rm -rf "$tmpdir"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if tmpdir="$(mktemp -d "$(dirname "$real")/.env.XXXXXX")" && python3 -c '
import re, sys
src, out, *pairs = sys.argv[1:]
data = open(src, "rb").read()
for pair in pairs:
    line = pair.encode()
    key = line.split(b"=", 1)[0]
    if key == b"MAX_PARALLEL":
        matches = list(re.finditer(rb"^[ \t]*MAX_PARALLEL[ \t]*=[^\r\n]*", data, re.M))
        found = matches[-1] if matches else None
    else:
        found = re.search(rb"^" + re.escape(key) + rb"=[^\r\n]*", data, re.M)
    if found:
        data = data[: found.start()] + line + data[found.end() :]
    else:
        data += (b"" if data.endswith(b"\n") or not data else b"\n") + line + b"\n"
open(out, "wb").write(data)
' "$src" "$tmpdir/.env" "$@" && chmod 600 "$tmpdir/.env" && mv -f "$tmpdir/.env" "$real"; then
    exit 0
  fi
  log_err "could not write ${dotenv}; it is unchanged"
  exit 1
)

OFFER_TIMEOUT_SECONDS="${PR_REVIEW_OFFER_TIMEOUT_SECONDS:-30}"

# A blank REVIEW_HARNESS key opts into the offer; no key leaves the file alone.
# Declining suppresses future offers; no answer does not. Don't fail without a TTY:
# launchd would restart the job.
offer_model_setup() {
  local answer rc=0
  [[ -z "${REVIEW_HARNESS:-}" && -z "${REVIEW_MODEL:-}" ]] || return 0
  [[ "$({ grep -E '^REVIEW_HARNESS=' "$1" 2>/dev/null || true; } | head -1)" == REVIEW_HARNESS= ]] || return 0
  if [[ ! -t 0 ]]; then
    log_info "no agent CLI or model chosen, so reviews run on the defaults; run bash bin/setup-model.sh in a terminal to choose them"
    return 0
  fi
  printf 'No agent CLI or model chosen for reviews. Set them up now? [Y/n] ' >&2
  if ! IFS= read -t "$OFFER_TIMEOUT_SECONDS" -r answer; then
    printf '\n' >&2
    log_info "no answer, so the daemon continues on the defaults; run bash bin/setup-model.sh to choose an agent CLI and model later"
    return 0
  fi
  case "$answer" in
    "" | [Yy]*)
      bash "$(dirname "${BASH_SOURCE[0]}")/../bin/setup-model.sh" "$1" || rc=$?
      if ((rc == TIMEOUT_EXIT)); then
        log_info "the daemon continues on the defaults; run bash bin/setup-model.sh to choose an agent CLI and model later"
        return 0
      fi
      return "$rc"
      ;;
    *)
      set_dotenv_keys "$1" REVIEW_HARNESS=claude || return 0
      log_info "continuing on the defaults; wrote REVIEW_HARNESS=claude to .env so this is not asked again; run bash bin/setup-model.sh to choose later"
      ;;
  esac
}

warn_env_drift() {
  local env_file="$1" template_file="$2" key missing=()
  [[ -r "$env_file" && -r "$template_file" ]] || return 0
  while IFS= read -r key; do
    [[ -n "${!key:-}" ]] && continue
    grep -qE "^${key}=" "$env_file" || missing+=("$key")
  done < <(sed -nE 's/^([A-Za-z_][A-Za-z0-9_]*)=.*/\1/p' "$template_file")
  ((${#missing[@]} > 0)) || return 0
  log_info "config drift: ${missing[*]} in templates/.env.example but not in .env; running on code defaults; add the key(s) to .env if that is not intended"
}
