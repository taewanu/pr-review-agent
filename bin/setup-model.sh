#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=daemon/lib.sh disable=SC1091
source "$REPO_ROOT/daemon/lib.sh"

usage() {
  cat <<EOF
Usage:
  bash bin/setup-model.sh [ENV_FILE]
  bash bin/setup-model.sh [--harness claude|codex|agy] [--model NAME] [--effort LEVEL]
                          [--council-models LIST] [--max-parallel N] [--no-test-call] [ENV_FILE]
                          [--step-model STEP MODEL]... [--step-effort STEP LEVEL]...
  bash bin/setup-model.sh --check [--test-call] [ENV_FILE]
  bash bin/setup-model.sh --list-models [--harness claude|codex|agy] [ENV_FILE]

Sets REVIEW_HARNESS, REVIEW_MODEL, and REVIEW_EFFORT in ENV_FILE, by default
.env in this checkout. Setup prompts let you choose a harness, model, effort,
and whether to use only the review model or configure a Code Finder council.
In a terminal with an existing setup, change one setting or re-run full setup.
Interrupt setup with Ctrl-C and run the same command to resume saved choices
or start over. Set NO_COLOR to disable terminal colors.

Before saving, test calls can check the listed models using only "Reply with
OK", not repository code. Write flags read no input and, after initial setup,
leave unspecified settings alone. Changing harness requires a new model.

  --harness NAME   the agent CLI, claude, codex, or agy; default: the current
                   setting
  --model NAME     the model; required when changing harness or setting up
                   codex or agy for the first time. For agy, omit the effort
                   suffix. Initial Claude setup can use the daemon default.
  --effort LEVEL   one of: ${REVIEW_EFFORT_LEVELS}; with codex or agy, one the
                   model lists; default: keep the current effort if configured
  --council-models LIST
                   ordered comma-separated model or harness:model entries;
                   pass an empty string to clear the council
  --max-parallel N concurrent PR reviews per polling cycle (integer 1 to 16)
  --no-test-call   skip test calls with the prompt "Reply with OK"
  --step-model STEP MODEL
                   set one workflow step to a model or harness:model; empty
                   clears its override. STEP is risk-check, intent, security,
                   verifier-code, verifier-intent, or verifier-security.
                   Risk Check and Verifiers default to low effort on the review CLI.
                   Code Finders use --model / --council-models. Router has no model.
  --step-effort STEP LEVEL
                   set one workflow role's effort; empty clears its override.
                   LEVEL is one of: ${REVIEW_EFFORT_LEVELS}. Repeat for multiple roles.
  --check          check the current setting (environment, then ENV_FILE, then
                   defaults) and write nothing
  --test-call      with --check, test each model and effort pair once
  --list-models    print the models the CLI lists, one per line; for codex
                   and agy, each name, a tab, and the effort levels it takes
  -h, --help       print this help

Standard output carries only the result: the lines written, the --check
report, or the model list. Messages go to standard error.

Exit status:
  0    success
  1    a check failed or a value was refused; nothing was written
  2    usage error
  ${TIMEOUT_EXIT}  a setup prompt went unanswered; nothing was written
EOF
}

usage_error() {
  log_err "$*; run bash bin/setup-model.sh --help for usage"
  exit 2
}

DOTENV=""
mode=""
write_flags=0
harness_arg=""
model_arg=""
effort_arg=""
council_arg=""
council_write=0
max_parallel_arg=""
step_keys=() step_values=()
step_effort_keys=() step_effort_values=()
test_call=1
check_test_call=0
while (($# > 0)); do
  case "$1" in
    --step-model)
      [[ $# -ge 3 ]] || usage_error '--step-model needs a step and model (or empty string)'
      step_key="$(step_model_key "$2")" || usage_error "unknown workflow step '$2'"
      step_keys+=("$step_key")
      step_values+=("$3")
      write_flags=1
      shift 2
      ;;
    --step-effort)
      [[ $# -ge 3 ]] || usage_error '--step-effort needs a step and effort (or empty string)'
      step_effort_key_value="$(step_effort_key "$2")" || usage_error "unknown workflow step '$2'"
      if [[ -n "$3" ]] && ! valid_effort "$3"; then
        usage_error "--step-effort takes one of: ${REVIEW_EFFORT_LEVELS}, or an empty string"
      fi
      step_effort_keys+=("$step_effort_key_value")
      step_effort_values+=("$3")
      write_flags=1
      shift 2
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    --harness | --model | --effort | --council-models | --max-parallel)
      [[ $# -ge 2 && (-n "$2" || "$1" == --council-models) ]] || usage_error "$1 needs a value"
      case "$1" in
        --harness) harness_arg="$2" ;;
        --model) model_arg="$2" write_flags=1 ;;
        --effort) effort_arg="$2" write_flags=1 ;;
        --council-models) council_arg="$2" council_write=1 write_flags=1 ;;
        --max-parallel) max_parallel_arg="$2" write_flags=1 ;;
      esac
      shift
      ;;
    --no-test-call) test_call=0 write_flags=1 ;;
    --test-call) check_test_call=1 ;;
    --check | --list-models)
      [[ -z "$mode" || "$mode" == "$1" ]] || usage_error "--check and --list-models cannot be combined"
      mode="$1"
      ;;
    -*) usage_error "$1 is not a flag this script takes" ;;
    *)
      [[ -z "$DOTENV" ]] || usage_error "only one env file path is accepted"
      DOTENV="$1"
      ;;
  esac
  shift
done
case "$mode" in
  --check)
    [[ -z "$harness_arg" && "$write_flags" == 0 ]] ||
      usage_error "--check takes only --test-call and an env file path"
    ;;
  --list-models)
    [[ "$write_flags" == 0 && "$check_test_call" == 0 ]] ||
      usage_error "--list-models takes only --harness and an env file path"
    ;;
  *)
    [[ "$check_test_call" == 0 ]] ||
      usage_error "--test-call goes with --check; a write makes the test call unless --no-test-call is given"
    [[ -z "$harness_arg" ]] || write_flags=1
    mode=wizard
    [[ "$write_flags" == 0 ]] || mode=flags
    ;;
esac
DOTENV="${DOTENV:-$REPO_ROOT/.env}"
# Only the wizard reads answers, so every other mode, and every CLI it starts,
# reads no input from whatever stdin is.
[[ "$mode" == wizard ]] || exec </dev/null
terminal_wizard=0
if [[ -t 0 && -t 1 && -t 2 && -n "${TERM:-}" && "$TERM" != dumb ]]; then
  terminal_wizard=1
fi
prompt_color="" focus_color="" current_color="" hint_color="" warning_color="" error_color="" reset_color=""

setup_line() {
  printf '%s%s%s\n' "$1" "$2" "$reset_color" >&2
}

setup_error() {
  log_err "$error_color$*$reset_color"
}

WORK=""
OUT=""
resume_file="" writing_settings=0
saved_cli="" saved_model="" saved_effort="" saved_test="" saved_council="" saved_step="" council_stage="pending"
setup_action=full
picker_lines=0 picker_tty="" picker_height=0 picker_width=0

clear_picker() {
  if ((picker_lines)); then
    printf '\033[%dA\r\033[J' "$picker_lines" >&2
    picker_lines=0
  fi
}

save_progress() (
  umask 077
  local dir="${resume_file%/*}" tmp
  mkdir -p "$dir" && tmp="$(mktemp "$dir/.setup-model.XXXXXX")" || return 1
  if jq -n --arg cli "$saved_cli" --arg model "$saved_model" --arg effort "$saved_effort" \
    --arg test "$saved_test" --arg council "$saved_council" --arg stage "$council_stage" \
    --arg action "$setup_action" --arg step "$saved_step" \
    '{cli:$cli, model:$model, effort:$effort, test:$test, council:$council, stage:$stage, action:$action, step:$step}' >"$tmp" &&
    mv -f "$tmp" "$resume_file"; then
    return 0
  fi
  rm -f "$tmp"
  return 1
)

settings_are_written() {
  local setting line
  for setting in "$@"; do
    line="$(grep -m1 "^${setting%%=*}=" "$DOTENV" 2>/dev/null)" || return 1
    [[ "${line%$'\r'}" == "$setting" ]] || return 1
  done
}

cleanup() {
  local rc="$1"
  if [[ -n "$picker_tty" ]]; then
    stty "$picker_tty" 2>/dev/null || true
    clear_picker
  fi
  if [[ -n "$resume_file" ]] && ((rc == 130 || rc == 143 || rc == TIMEOUT_EXIT)); then
    if ((writing_settings)) && settings_are_written "${settings[@]}"; then
      remove_progress
    elif [[ -n "$saved_cli" || "$setup_action" == harness ]] && ! save_progress; then
      setup_error 'could not save setup progress'
    elif [[ -f "$resume_file" ]]; then
      printf '\nSetup progress saved. Run bash bin/setup-model.sh again with the same env file to resume.\n' >&2
    fi
  fi
  rm -rf "${WORK:+$(dirname "$WORK")}" "$OUT"
}

remove_progress() {
  if [[ -n "$resume_file" ]]; then
    rm -f "$resume_file" || setup_error 'could not remove saved setup progress'
    resume_file=""
  fi
}
trap 'cleanup $?' EXIT
if [[ "$mode" == wizard ]]; then
  trap 'exit 130' INT
  trap 'exit 143' TERM
fi

ANSWER_TIMEOUT_SECONDS="${PR_REVIEW_ANSWER_TIMEOUT_SECONDS:-120}"

fail() {
  setup_error "$*"
  exit 1
}

# Prompts use stderr because callers capture stdout; TIMEOUT_EXIT means no answer.
ask() {
  printf '%s%s %s[%s]%s: ' "$prompt_color" "$1" "$current_color" "${3:-$2}" "$reset_color" >&2
  IFS= read -t "$ANSWER_TIMEOUT_SECONDS" -r prompt_reply || unanswered
  prompt_reply="${prompt_reply:-$2}"
}

unanswered() {
  printf '\n' >&2
  setup_error "no answer within ${ANSWER_TIMEOUT_SECONDS} seconds, or input ended; nothing was written to the env file"
  exit "$TIMEOUT_EXIT"
}

choice_prompt() {
  if ((terminal_wizard)); then
    printf '%s' "$1"
  else
    printf '%s, a number or a name' "$1"
  fi
}

print_options() {
  local options=("$@") width=0 k
  for ((k = 0; k < ${#options[@]}; k += 2)); do
    ((${#options[$k]} <= width)) || width=${#options[$k]}
  done
  for ((k = 0; k < ${#options[@]}; k += 2)); do
    if [[ -n "${options[$((k + 1))]}" ]]; then
      printf '  %d) %-*s  %s\n' "$((k / 2 + 1))" "$width" "${options[$k]}" "${options[$((k + 1))]}" >&2
    else
      printf '  %d) %s\n' "$((k / 2 + 1))" "${options[$k]}" >&2
    fi
  done
}

picker_size() {
  local size
  ((terminal_wizard)) && size="$(stty size 2>/dev/null)" &&
    [[ "$size" =~ ^([0-9]+)\ ([0-9]+)$ ]] &&
    ((BASH_REMATCH[1] >= 9 && BASH_REMATCH[2] >= 44)) || return 1
  picker_height="${BASH_REMATCH[1]}" picker_width="${BASH_REMATCH[2]}"
}

if [[ -z "${NO_COLOR+x}" ]] && picker_size; then
  prompt_color="$(_sgr 1 36)"
  focus_color="$(_sgr 1 32)"
  current_color="$(_sgr 33)"
  hint_color="$(_sgr 36)"
  warning_color="$(_sgr 33)"
  error_color="$(_sgr 1 31)"
  reset_color="$(_sgr 0)"
fi

picker_row() {
  local width="$1" color="$2" row="$3" tag="$4" detail="$5"
  printf '%s%s%s' "$color" "${row:0:width}" "$reset_color" >&2
  width=$((width - ${#row}))
  if ((width > 0)) && [[ -n "$tag" ]]; then
    printf '%s%s%s' "$current_color" "${tag:0:width}" "$reset_color" >&2
    width=$((width - ${#tag}))
  fi
  if ((width > 0)) && [[ -n "$detail" ]]; then
    printf '%s' "${detail:0:width}" >&2
  fi
  printf '\n' >&2
}

read_picker_key() {
  local suffix
  IFS= read -rsn1 -t "$ANSWER_TIMEOUT_SECONDS" key || {
    clear_picker
    unanswered
  }
  [[ "$key" == $'\e' ]] || return 0
  IFS= read -rsn1 -t 1 suffix || return 1
  [[ "$suffix" == '[' || "$suffix" == O ]] || return 1
  IFS= read -rsn1 -t 1 suffix || return 1
  case "$suffix" in A) key=k ;; B) key=j ;; *) return 1 ;; esac
}

single_picker() {
  local heading="$1" default="$2" key focus=0 top=0 count visible i marker label tag detail color
  shift 2
  local options=("$@")
  count=$((${#options[@]} / 2))
  visible=$((picker_height - 3))
  ((visible <= count)) || visible="$count"
  for ((i = 0; i < count; i++)); do
    [[ "${options[i * 2]}" != "$default" ]] || focus="$i"
  done
  picker_tty="$(stty -g)"
  while true; do
    ((focus >= top)) || top="$focus"
    ((focus < top + visible)) || top=$((focus - visible + 1))
    clear_picker
    setup_line "$prompt_color" "${heading:0:picker_width-1}"
    for ((i = top; i < top + visible; i++)); do
      marker=' ' color="" tag="" detail=""
      [[ "$i" != "$focus" ]] || {
        marker='>'
        color="$focus_color"
      }
      label="${options[i * 2]}"
      [[ "$label" != "$default" ]] || tag=' (default)'
      [[ -z "${options[i * 2 + 1]}" ]] || detail="  ${options[i * 2 + 1]}"
      picker_row "$((picker_width - 1))" "$color" "$marker $label" "$tag" "$detail"
    done
    setup_line "$hint_color" 'Up/Down or j/k: move   Enter: select'
    picker_lines=$((visible + 2))
    read_picker_key || continue
    case "$key" in
      j) ((focus == count - 1)) || focus=$((focus + 1)) ;;
      k) ((focus == 0)) || focus=$((focus - 1)) ;;
      '' | $'\r')
        prompt_reply="${options[focus * 2]}"
        clear_picker
        picker_tty=""
        printf '%s%s%s %s\n' "$prompt_color" "$heading" "$reset_color" "$prompt_reply" >&2
        return
        ;;
    esac
  done
}

menu() {
  local heading="$1" prompt="$2" default="$3" answer k
  shift 3
  if picker_size; then
    single_picker "$heading" "$default" "$@"
    return
  fi
  local options=("$@")
  prompt="$(choice_prompt "$prompt")"
  printf '%s\n' "$heading" >&2
  print_options "$@"
  while true; do
    ask "$prompt" "$default"
    answer="$prompt_reply"
    if [[ "$answer" =~ ^[0-9]{1,3}$ ]] && ((10#$answer >= 1 && 10#$answer * 2 <= ${#options[@]})); then
      answer="${options[$((10#$answer * 2 - 2))]}"
    fi
    for ((k = 0; k < ${#options[@]}; k += 2)); do
      [[ "${options[$k]}" != "$answer" ]] || {
        prompt_reply="$answer"
        return
      }
    done
    setup_line "$warning_color" 'Choose a number or a name from the list.'
  done
}

ask_model() {
  while true; do
    ask "$1" "$2"
    if [[ -z "$prompt_reply" ]]; then
      setup_line "$warning_color" 'A model name is required.'
    elif [[ "$prompt_reply" =~ $DOTENV_VALUE_RE ]]; then
      return
    else
      setup_line "$warning_color" 'A model name holds only letters, digits, and . _ : / @ [ ] -'
    fi
  done
}

cli_label() {
  case "$1" in
    claude) printf 'Claude Code' ;;
    codex) printf 'Codex CLI' ;;
    agy) printf 'Antigravity CLI' ;;
  esac
}

offer_resume() {
  local id data value council=""
  local fields=()
  id="$(python3 -c 'import hashlib, os, sys
print(hashlib.sha256(os.fsencode(os.path.realpath(sys.argv[1]))).hexdigest())' "$DOTENV")"
  resume_file="$(_state_dir)/setup-model-$id.json"
  [[ -f "$resume_file" ]] || return 0
  if data="$(jq -ser 'select(length == 1) | .[0]
    | [.cli, .model, .effort, .test, (.council | strings | gsub("\t"; " ")), .stage, (.step // ""), (.action // "full")]
    | select(all(.[]; type == "string" and (test("[[:cntrl:]]") | not))) | .[]' "$resume_file" 2>/dev/null)"; then
    while IFS= read -r value; do fields+=("$value"); done <<<"$data"
  fi
  if ((${#fields[@]} != 8)) ||
    { [[ ! "${fields[0]}" =~ ^(claude|codex|agy)$ ]] &&
      [[ -n "${fields[0]}${fields[1]}${fields[2]}${fields[3]}${fields[4]}" ||
        "${fields[5]}" != pending || "${fields[7]}" != harness ]]; } ||
    [[ ! "${fields[1]:-}" =~ $DOTENV_VALUE_RE ]] ||
    [[ -n "${fields[3]}" && "${fields[3]}" != send && "${fields[3]}" != skip ]] ||
    [[ "${fields[5]:-}" != pending && "${fields[5]:-}" != picking && "${fields[5]:-}" != confirmed ]] ||
    [[ ! "${fields[6]}" =~ $DOTENV_VALUE_RE ]] ||
    [[ ! "${fields[7]}" =~ ^(full|harness|model|effort|council|risk-check|verifier-(code|intent|security))$ ]] ||
    { [[ -n "${fields[4]}" ]] && ! council="$(parse_code_finder_models "${fields[4]}" "${fields[0]}" 2>/dev/null)"; }; then
    setup_line "$warning_color" 'Saved setup progress could not be read; starting over.'
    rm -f "$resume_file"
    return
  fi
  council="${council//$'\n'/,}"
  printf 'Saved setup progress\n  CLI: %s\n  Model: %s\n  Effort: %s\n  Test calls: %s\n  Council picks: %s\n' \
    "${fields[0]:-not picked}" "${fields[1]:-not picked}" "${fields[2]:-not picked}" \
    "${fields[3]:-not picked}" "${council:-none}" >&2
  menu 'Continue setup?' 'Setup progress' resume \
    resume 'Resume where you left off' restart 'Start over'
  if [[ "$prompt_reply" == restart ]]; then
    rm -f "$resume_file"
    return
  fi
  saved_cli="${fields[0]}" saved_model="${fields[1]}" saved_effort="${fields[2]}"
  saved_test="${fields[3]}" saved_council="$council" council_stage="${fields[5]}"
  saved_step="${fields[6]}" setup_action="${fields[7]}"
}

set_cli() {
  cli="$1"
  product="$(cli_label "$cli")"
  [[ "$cli" == claude ]] || product="the $product"
}

check_on_path() {
  command -v "$cli" >/dev/null 2>&1 && return
  setup_error "$cli is not on PATH; install ${product}, then re-run bash bin/setup-model.sh"
  return 1
}

check_claude_login() {
  # The status JSON names the account, so only its loggedIn field is read.
  claude auth status --json 2>/dev/null | jq -e .loggedIn >/dev/null 2>&1 && return
  setup_error "Claude Code is not logged in; run claude auth login"
  return 1
}

find_real_codex() {
  require_real_codex && resolve_codex_bin
}

resolve_codex_bin() {
  codex_bin="$(python3 -c 'import os, sys
sys.path.insert(0, sys.argv[1])
import codex_exec
print(codex_exec.find_codex(os.environ.get("PATH", os.defpath))[0])' "$REPO_ROOT/daemon")"
}

check_codex_login() {
  "$codex_bin" login status >/dev/null 2>&1 && return
  setup_error "Codex is not logged in; run codex login"
  return 1
}

check_agy_login() {
  local version
  version="$(agy --version 2>/dev/null)" || version=""
  version="${version%% *}"
  if [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] &&
    (($(_version_key "$version") >= $(_version_key 1.5.28))); then
    agy login --status </dev/null >/dev/null 2>&1 && return
    setup_error "Antigravity CLI is not signed in; run agy login, or agy login --no-browser, then re-run setup"
    return 1
  fi
  agy usage >/dev/null 2>&1 && return
  setup_error "Antigravity CLI is not signed in; run agy once to sign in"
  return 1
}

make_work_dirs() {
  WORK="$(make_clone_dir pr-review-setup)"
  OUT="$(make_temp_dir pr-review-setup-out)"
}

check_temp_root() {
  local temp_root
  temp_root="$(cd "$WORK/../.." && pwd -P)"
  case "$temp_root/" in
    /tmp/* | /private/tmp/* | /var/tmp/* | /private/var/tmp/*)
      setup_error "$(cli_label "$cli") refuses to run in ${temp_root}, where each per-PR clone would land, because its sandbox denies the system temp directories; run export TMPDIR=\"\$HOME/.pr-review-agent/tmp\" && mkdir -p \"\$TMPDIR\" in the shell that starts the daemon, then re-run bash bin/setup-model.sh there; nothing was written"
      return 1
      ;;
  esac
}

check_model() {
  resolve_review_model "$DOTENV" "$cli" >/dev/null
}

refuse_bad_harness() {
  local source="${DOTENV}"
  [[ -z "${REVIEW_HARNESS:-}" ]] || source="the environment"
  fail "REVIEW_HARNESS is set to $(resolve_tunable REVIEW_HARNESS "$DOTENV") in ${source}, which is not claude, codex, or agy; pass --harness with one of them, or fix it there${1:-}"
}

catalog_command() {
  case "$cli" in
    codex) printf 'codex debug models' ;;
    agy) printf 'agy models' ;;
  esac
}

# Group agy's per-effort slugs so the picker can list only supported levels.
catalog_json() {
  if [[ "$cli" == codex ]]; then
    # Without --bundled the catalog is the account's own list, not the binary's.
    "$codex_bin" debug models 2>/dev/null
    return
  fi
  local listing
  listing="$(agy models 2>/dev/null)" || return 1
  jq -R -s --arg levels "$REVIEW_EFFORT_LEVELS" '
    ($levels | split(" ")) as $lv
    | [split("\n")[] | select(contains("\t")) | split("\t")[0] | . as $s
        | ($lv | map(. as $x | select($s | endswith("-" + $x))) | first) as $l
        | {base: (if $l then $s[0:($s | length) - ($l | length) - 1] else $s end), level: $l}]
    | reduce .[] as $e ([];
        if any(.[]; .slug == $e.base)
        then map(if .slug == $e.base then .supported_reasoning_levels += [$e.level | values] else . end)
        else . + [{slug: $e.base, visibility: "list", priority: length, description: "",
                   supported_reasoning_levels: [$e.level | values]}] end)
    | {models: .}' <<<"$listing"
}

load_catalog() {
  local slug description
  slugs=()
  descriptions=()
  catalog="$(catalog_json)" || {
    catalog=""
    return 1
  }
  while IFS=$'\t' read -r slug description; do
    [[ -n "$slug" && "$slug" =~ $DOTENV_VALUE_RE ]] || continue
    slugs+=("$slug")
    descriptions+=("$description")
  done < <(jq -r '[.models[]? | select(.visibility == "list" and (.slug | type) == "string")]
    | sort_by(.priority)[]
    | [.slug, ((.description // "") | tostring | gsub("[[:cntrl:]]"; ""))] | @tsv' <<<"$catalog" 2>/dev/null || true)
  ((${#slugs[@]} > 0)) || catalog=""
}

usable_levels() {
  local supported="" level out=""
  if [[ -n "$catalog" ]]; then
    # A level may be an object with an effort field or a plain string.
    supported="$(jq -r --arg m "$1" 'first(.models[]? | select(.slug == $m)
      | [.supported_reasoning_levels[]? | if type == "object" then .effort else . end | strings]
      | join(" ")) // ""' <<<"$catalog" 2>/dev/null)" || supported=""
  fi
  if [[ -z "$supported" ]]; then
    printf '%s' "$REVIEW_EFFORT_LEVELS"
    return
  fi
  for level in $REVIEW_EFFORT_LEVELS; do
    [[ " $supported " != *" $level "* ]] || out="${out:+$out }$level"
  done
  printf '%s' "$out"
}

check_effort() {
  local levels
  levels="$(usable_levels "$model")"
  [[ " $levels " != *" $effort "* ]] || return 0
  setup_error "$model on $cli takes effort ${levels// /, }, not ${effort}; set REVIEW_EFFORT to one of them"
  return 1
}

run_test_call() (
  # shellcheck disable=SC2034  # run_agent reads them
  REVIEW_HARNESS="$cli" REVIEW_MODEL="$model" REVIEW_EFFORT="$effort"
  # The agent runs in an empty directory, so the call carries no code.
  printf 'Reply with OK\n' >"$OUT/prompt.txt"
  local rc=0
  (cd "$WORK" && run_agent read-only 120 "$OUT/prompt.txt" "$OUT/raw.txt" "test call") || rc=$?
  if ((rc != 0)) || [[ ! -s "$OUT/raw.txt" ]]; then
    setup_error "${model} did not answer on ${cli} and nothing was written; run bash bin/setup-model.sh --check, and confirm the model name with --list-models"
    if [[ -s "$OUT/raw.txt.stderr" ]]; then
      printf 'Its last stderr lines:\n' >&2
      tail -n 5 "$OUT/raw.txt.stderr" >&2
    fi
    return 1
  fi
  printf '%s answered on %s.\n' "$model" "$cli" >&2
)

test_council_member() {
  local cli="${1%%:*}" model="${1#*:}" product codex_bin
  set_cli "$cli"
  check_on_path || return 1
  case "$cli" in
    claude) require_claude_version && check_claude_login || return 1 ;;
    codex) find_real_codex && check_codex_login && check_temp_root || return 1 ;;
    agy) check_agy_login && check_temp_root || return 1 ;;
  esac
  run_test_call
}

extra_probe_targets() {
  local member tested=$'\n'"$cli:$model"$'\n'
  while IFS= read -r member; do
    [[ -n "$member" && "$tested" != *$'\n'"$member"$'\n'* ]] || continue
    printf '%s\n' "$member"
    tested+="$member"$'\n'
  done <<<"$1"
}

test_step_models() {
  local i target probe_effort seen=$'\n'"$cli:$model|$effort"$'\n'
  for i in "${!probe_step_names[@]}"; do
    target="${probe_step_targets[$i]}"
    probe_effort="${probe_step_efforts[$i]}"
    [[ "$seen" != *$'\n'"$target|$probe_effort"$'\n'* ]] || continue
    seen+=$'\n'"$target|$probe_effort"$'\n'
    effort="$probe_effort" test_council_member "$target" || return 1
  done
}

check_effort_rows() (
  local harness="$1" i slug level ready=0
  for i in "${!probe_step_names[@]}"; do
    [[ "${probe_step_targets[$i]%%:*}" == "$harness" ]] || continue
    [[ "$mode" == --check || "${probe_validate_effort[$i]}" == 1 ]] || continue
    level="${probe_step_efforts[$i]}"
    [[ -n "$level" ]] || continue
    if ((ready == 0)); then
      if [[ "$cli" != "$harness" ]]; then
        set_cli "$harness"
        check_on_path || return 1
        if [[ "$harness" == codex ]]; then
          resolve_codex_bin || return 1
        else
          check_agy_login || return 1
        fi
        load_catalog || true
      fi
      if [[ -z "${catalog:-}" ]]; then
        setup_error "Cannot check workflow efforts because $harness returned no model list."
        return 1
      fi
      ready=1
    fi
    slug="${probe_step_targets[$i]#*:}"
    if ! jq -e --arg slug "$slug" --arg level "$level" 'any(.models[]?; .slug == $slug and
      any(.supported_reasoning_levels[]?; (if type == "object" then .effort else . end) == $level))' \
      <<<"$catalog" >/dev/null; then
      setup_error "$harness does not list $slug with $level effort for ${probe_step_names[$i]}. Choose a supported model or effort."
      return 1
    fi
  done
)

check_secondary_harnesses() {
  local harness target
  for harness in claude codex; do
    [[ "$cli" != "$harness" ]] || continue
    for target in "${probe_step_targets[@]}"; do
      [[ "${target%%:*}" == "$harness" ]] || continue
      require_review_harness "$harness" || return 1
      break
    done
  done
}

check_probe_efforts() {
  check_effort_rows codex && check_effort_rows agy
}

add_step_probe() {
  local step="$1" spec="$2" target="$3" key i level override validate=0
  key="$(step_effort_key "$step")" || return 1
  override="$(resolve_tunable "$key" "$DOTENV")"
  [[ -z "$override" ]] || validate=1
  for i in "${!step_effort_keys[@]}"; do
    if [[ "${step_effort_keys[$i]}" == "$key" ]]; then
      override="${step_effort_values[$i]}"
      validate=1
    fi
  done
  level="$(step_effort "$step" "$spec" "$target" "$model" "$effort" "$override")" || return 1
  probe_step_names+=("$step")
  probe_step_targets+=("$target")
  probe_step_efforts+=("$level")
  probe_validate_effort+=("$validate")
}

build_step_probe_plan() {
  local step key spec target i
  probe_step_names=() probe_step_targets=() probe_step_efforts=() probe_validate_effort=()
  for step in risk-check intent security verifier-code verifier-intent verifier-security; do
    key="$(step_model_key "$step")"
    spec="$(resolve_tunable "$key" "$DOTENV")"
    for i in "${!step_keys[@]}"; do
      [[ "${step_keys[$i]}" != "$key" ]] || spec="${step_values[$i]}"
    done
    target="$(parse_step_target "$step" "$spec" "$cli" "$model")" || return 1
    add_step_probe "$step" "$spec" "$target" || return 1
  done
  for step in code code-2; do
    IFS= read -r target || break
    add_step_probe "$step" "$target" "$target" || return 1
  done <<<"${council:-$cli:$model}"
}

print_probe_notice() {
  local member harness providers=" "
  printf '\nThe probe sends only "Reply with OK", without repository code, to:\n' >&2
  while IFS= read -r member; do
    harness="${member%%:*}"
    printf '  %s: %s\n' "$(cli_label "$harness")" "${member#*:}" >&2
    [[ "$providers" == *" $harness "* ]] || providers+="$harness "
  done < <(
    printf '%s:%s\n' "$cli" "$model"
    extra_probe_targets "$1"
  )
  printf '\n' >&2
  setup_line "$warning_color" 'Before using these providers to review private repositories:'
  if [[ "$providers" == *" agy "* ]]; then
    printf '%s\n' 'Antigravity CLI: Google records and stores service interactions, which can include code from PR reviews. Check the Antigravity terms and your data settings.' >&2
  fi
  if [[ "$providers" == *" codex "* ]]; then
    printf '%s\n' 'Codex CLI: On personal plans, submitted content can be used for training by default. Check "Improve the model for everyone" in ChatGPT Data controls and "Include environments" in Codex.' >&2
  fi
  if [[ "$providers" == *" claude "* ]]; then
    printf '%s\n' 'Claude Code: On consumer plans, training depends on your settings at claude.ai/settings/data-privacy-controls.' >&2
  fi
  printf '\n' >&2
}

choose_council() {
  local current="$1" p model_slug levels parsed="" initial="$1" default
  local choices=() actions=()
  if [[ "$council_stage" == picking ]]; then
    initial="$saved_council"
  elif picker_size; then
    default='Use only the review model'
    if [[ -n "$current" ]]; then
      default='Keep the existing council'
      actions+=("$default" "")
    fi
    actions+=('Use only the review model' '' 'Choose council models' '')
    single_picker 'Code Finder council:' "$default" "${actions[@]}"
    case "$prompt_reply" in
      'Keep the existing council')
        saved_council="$current"
        return
        ;;
      'Use only the review model')
        saved_council=""
        return
        ;;
    esac
  fi
  for p in claude codex agy; do
    if command -v "$p" >/dev/null 2>&1; then
      while IFS=$'\t' read -r model_slug levels; do
        [[ -n "$model_slug" ]] || continue
        [[ -z "$levels" || ",$levels," == *",$effort,"* ]] || continue
        choices+=("$p:$model_slug")
      done < <(bash "$SCRIPT_DIR/setup-model.sh" --list-models --harness "$p" "$DOTENV" 2>/dev/null)
    fi
  done
  if [[ " ${choices[*]-} " != *" $cli:$model "* ]]; then
    choices+=("$cli:$model")
  fi

  if picker_size &&
    { [[ -z "$initial" ]] || parsed="$(parse_code_finder_models "$initial" "$cli" 2>/dev/null)"; }; then
    council_picker "$picker_height" "$picker_width" "${parsed:-}" "${choices[@]}"
  else
    council_numbered "$current" "${choices[@]}"
  fi
}

council_numbered() {
  local current="$1" default answer entry picked batch parsed spec
  shift
  local options=("done" "Finish; with no selections, use only the review model") entries specs
  [[ -z "$current" ]] || options+=(keep "Keep the existing council")
  for entry in "$@"; do
    options+=("$entry" "$(cli_label "${entry%%:*}")")
  done
  options+=(custom "Enter a model name or harness:model")
  printf 'Code Finder council models (in selection order):\n' >&2
  print_options "${options[@]}"
  printf 'Enter comma-separated numbers or names to finish in one step.\n' >&2

  while true; do
    default="done"
    [[ -z "$current" || "$council_stage" == picking ]] || default=keep
    ask 'Council models' "$default"
    answer="$prompt_reply"
    if [[ "$answer" == *, ]]; then
      printf 'Enter a model in each position of the list.\n' >&2
      continue
    fi
    batch=0
    [[ "$answer" != *,* ]] || batch=1
    specs=""
    IFS=, read -r -a entries <<<"$answer"
    for entry in "${entries[@]}"; do
      picked="${entry#"${entry%%[![:space:]]*}"}"
      picked="${picked%"${picked##*[![:space:]]}"}"
      if [[ -z "$picked" ]]; then
        printf 'Enter a model in each position of the list.\n' >&2
        continue 2
      fi
      if [[ "$picked" =~ ^[0-9]+$ ]]; then
        if ((${#picked} > 3 || 10#$picked < 1 || 10#$picked * 2 > ${#options[@]})); then
          printf 'Choose a number from the list.\n' >&2
          continue 2
        fi
        picked="${options[$((10#$picked * 2 - 2))]}"
      fi
      case "$picked" in
        done | keep | custom)
          if ((batch)); then
            printf 'Use %s on its own, or enter a list of models.\n' "$picked" >&2
            continue 2
          fi
          case "$picked" in
            done) break 2 ;;
            keep)
              if [[ -n "$current" && "$council_stage" != picking ]]; then
                saved_council="$current"
                return
              fi
              printf 'Choose keep before adding models, or press Enter to finish.\n' >&2
              continue 2
              ;;
            custom)
              ask_model 'Council model name' ''
              picked="$prompt_reply"
              ;;
          esac
          ;;
      esac
      specs+="${specs:+,}$picked"
    done
    spec="${saved_council:+$saved_council,}$specs"
    parsed="$(parse_code_finder_models "$spec" "$cli")" || continue
    saved_council="${parsed//$'\n'/,}"
    council_stage=picking
    ((batch == 0)) || break
  done
}

council_picker() {
  local height="$1" width="$2" current="$3"
  shift 3
  local p entry key i j order marker line visible label tag color top=0 focus=1 custom_at=0
  local rows=() selected=("")
  picker_tty="$(stty -g)"
  council_stage=picking
  saved_council="${current//$'\n'/,}"
  while IFS= read -r entry; do
    [[ -z "$entry" ]] || selected+=("$entry")
  done <<<"$current"
  for p in claude codex agy; do
    local group=0
    for entry in "$@" "${selected[@]:1}"; do
      [[ "$entry" == "$p:"* && " ${rows[*]-} " != *" $entry "* ]] || continue
      ((group)) || rows+=("$(cli_label "$p")")
      rows+=("$entry")
      group=1
    done
  done
  while true; do
    visible=$((height - 5))
    if ((visible > ${#rows[@]})); then visible=${#rows[@]}; fi
    if ((focus < top)); then top=$focus; fi
    if ((focus >= top + visible)); then top=$((focus - visible + 1)); fi
    if ((focus == top && top > 0)) && [[ "${rows[$((top - 1))]}" != *:* ]]; then
      top=$((top - 1))
    fi
    clear_picker
    setup_line "$prompt_color" "Code Finder council ($((${#selected[@]} - 1)) selected)"
    setup_line "$hint_color" 'Up/Down or j/k: move   Space: toggle'
    setup_line "$hint_color" 'Enter: confirm   c: add a custom model'
    for ((i = top; i < top + visible; i++)); do
      entry="${rows[$i]}"
      tag="" color=""
      if [[ "$entry" != *:* ]]; then
        line="  $entry"
      else
        marker=" " order="[ ]"
        if ((i == focus)); then
          marker='>'
          color="$focus_color"
        fi
        for j in "${!selected[@]}"; do
          [[ "${selected[$j]}" != "$entry" ]] || order="[x] $j."
        done
        label="${entry#*:}"
        if ((custom_at && i >= custom_at)); then label="$entry"; fi
        line="$marker $order $label"
        if [[ "$entry" == "$cli:$model" ]]; then tag=" (review model)"; fi
      fi
      picker_row "$((width - 1))" "$color" "$line" "$tag" ""
    done
    setup_line "$hint_color" "Rows $((top + 1))-$((top + visible)) of ${#rows[@]}; none = review model"
    picker_lines=$((visible + 4))

    read_picker_key || continue
    case "$key" in
      j | k)
        i=$focus
        if [[ "$key" == j ]]; then j=1; else j=-1; fi
        while ((i + j >= 0 && i + j < ${#rows[@]})); do
          i=$((i + j))
          if [[ "${rows[$i]}" == *:* ]]; then
            focus=$i
            break
          fi
        done
        ;;
      ' ' | c)
        entry="${rows[$focus]}"
        if [[ "$key" == c ]]; then
          clear_picker
          while true; do
            ask_model 'Add council model (name or harness:model)' ''
            entry="$(parse_code_finder_models "$prompt_reply" "$cli")" && break
          done
          if [[ " ${rows[*]} " != *" $entry "* ]]; then
            if ((custom_at == 0)); then
              custom_at=${#rows[@]}
              rows+=("Custom models")
            fi
            rows+=("$entry")
            focus=$((${#rows[@]} - 1))
          fi
        fi
        for j in "${!selected[@]}"; do
          if [[ "${selected[$j]}" == "$entry" ]]; then
            if [[ "$key" == ' ' ]]; then
              unset 'selected[j]'
              selected=("${selected[@]}")
              printf -v saved_council '%s,' "${selected[@]:1}"
              saved_council="${saved_council%,}"
            fi
            continue 2
          fi
        done
        selected+=("$entry")
        saved_council+="${saved_council:+,}$entry"
        ;;
      '' | $'\r')
        clear_picker
        picker_tty=""
        return
        ;;
    esac
  done
}

for cmd in jq python3; do
  command -v "$cmd" >/dev/null 2>&1 || fail "$cmd is not on PATH; install it, then re-run bash bin/setup-model.sh"
done

case "$harness_arg" in
  "" | claude | codex | agy) ;;
  *) fail "--harness takes claude, codex, or agy, not ${harness_arg}; nothing was written" ;;
esac

if [[ "$mode" == --list-models ]]; then
  if [[ -n "$harness_arg" ]]; then
    set_cli "$harness_arg"
  else
    current="$(resolve_review_harness "$DOTENV" 2>/dev/null)" || refuse_bad_harness
    set_cli "$current"
  fi
  if [[ "$cli" == claude ]]; then
    printf '%s\n' "$(REVIEW_MODEL='' resolve_review_model /dev/null)"
    printf 'Claude Code has no command that lists models, so this is the daemon default; --model takes any model name or alias the claude CLI accepts.\n' >&2
    exit 0
  fi
  check_on_path || exit 1
  if [[ "$cli" == codex ]]; then
    resolve_codex_bin || exit 1
  else
    check_agy_login || exit 1
  fi
  load_catalog || fail "$(catalog_command) failed, so there is no model list; check the sign-in, then re-run"
  ((${#slugs[@]} > 0)) || fail "$(catalog_command) listed no models; pass a model name the $cli CLI accepts to --model"
  for slug in "${slugs[@]}"; do
    levels="$(usable_levels "$slug")"
    [[ -n "$levels" ]] || continue
    printf '%s\t%s\n' "$slug" "${levels// /,}"
  done
  exit 0
fi

if [[ "$mode" == --check ]]; then
  failed=0
  check() {
    local name="$1"
    shift
    if "$@"; then
      printf '%s: ok\n' "$name"
    else
      printf '%s: failed\n' "$name"
      failed=1
      return 1
    fi
  }
  skip() { printf '%s: not checked\n' "$1"; }
  if ! current="$(resolve_review_harness "$DOTENV" 2>/dev/null)"; then
    printf 'harness: %s\n' "$(resolve_tunable REVIEW_HARNESS "$DOTENV")"
    printf 'harness is claude, codex, or agy: failed\n'
    fail "REVIEW_HARNESS is not claude, codex, or agy; set it to one of them, or run bash bin/setup-model.sh --harness claude"
  fi
  set_cli "$current"
  model="$(resolve_tunable REVIEW_MODEL "$DOTENV")"
  [[ "$cli" != claude ]] || model="$(resolve_review_model "$DOTENV")"
  effort="$(resolve_review_effort "$DOTENV")"
  printf 'harness: %s\nmodel: %s\neffort: %s\n' "$cli" "${model:-(not set)}" "$effort"
  council_arg="$(resolve_tunable CODE_FINDER_COUNCIL_MODELS "$DOTENV")"
  council=""
  if [[ -n "$council_arg" ]]; then
    printf 'council models: %s\n' "$council_arg"
    if council="$(parse_code_finder_models "$council_arg" "$cli")"; then
      printf 'council model list: ok\n'
    else
      printf 'council model list: failed\n'
      failed=1
    fi
  fi
  for step in risk-check intent security verifier-code verifier-intent verifier-security; do
    step_key="$(step_model_key "$step")"
    step_value="$(resolve_tunable "$step_key" "$DOTENV")"
    [[ -n "$step_value" || "$step" == risk-check || "$step" == verifier-* ]] || continue
    if step_target="$(parse_step_target "$step" "$step_value" "$cli" "$model")"; then
      printf '%s model: %s\n' "$step" "$step_target"
    else
      printf '%s model: failed\n' "$step"
      failed=1
    fi
  done
  if build_step_probe_plan; then
    for step_i in "${!probe_step_names[@]}"; do
      printf '%s effort: %s\n' "${probe_step_names[$step_i]}" "${probe_step_efforts[$step_i]:-(model default)}"
    done
  else
    failed=1
    probe_step_names=() probe_step_targets=() probe_step_efforts=() probe_validate_effort=()
    printf 'workflow efforts: failed\n'
  fi
  make_work_dirs
  codex_bin=""
  if [[ "$cli" == claude ]]; then
    if check "claude on PATH" check_on_path; then
      if check "claude version" require_claude_version; then
        check "claude sandbox" check_claude_sandbox || true
      else
        skip "claude sandbox"
      fi
      check "claude logged in" check_claude_login || true
    else
      skip "claude version"
      skip "claude sandbox"
      skip "claude logged in"
    fi
  else
    cli_ok=0
    if [[ "$cli" == agy ]]; then
      if check "agy on PATH" check_on_path; then
        check "agy signed in" check_agy_login && cli_ok=1
      else
        skip "agy signed in"
      fi
    elif check "codex on PATH" check_on_path; then
      if check "codex is the real binary" find_real_codex; then
        cli_ok=1
        check "codex logged in" check_codex_login || true
      else
        skip "codex logged in"
      fi
    else
      skip "codex is the real binary"
      skip "codex logged in"
    fi
    model_ok=0
    check "model set for $cli" check_model && model_ok=1
    if [[ "$cli_ok" == 0 || "$model_ok" == 0 ]]; then
      skip "effort listed for the model"
    elif load_catalog && [[ -n "$catalog" ]]; then
      check "effort listed for the model" check_effort || true
    else
      printf '%s returned no model list, so the effort was not checked.\n' "$(catalog_command)" >&2
      skip "effort listed for the model"
    fi
    check "per-PR clones outside the system temp directories" check_temp_root || true
  fi
  if ((${#probe_step_targets[@]})); then
    check_secondary_harnesses || failed=1
    if [[ "$failed" != 0 || ("$cli" != claude && -z "${catalog:-}") ]]; then
      skip "workflow efforts supported"
    else
      check "workflow efforts supported" check_probe_efforts || true
    fi
  fi
  if [[ "$check_test_call" == 1 ]]; then
    if [[ "$failed" == 0 ]]; then
      check "test call" run_test_call || true
      if ((${#probe_step_targets[@]})); then
        check "workflow test calls" test_step_models || true
      fi
    else
      skip "test call"
    fi
  fi
  exit "$failed"
fi

[[ ! -e "$DOTENV" || -w "$DOTENV" ]] ||
  fail "${DOTENV} is not writable, so it is unchanged; make it writable with chmod u+w and re-run"

configured_harness="$(REVIEW_HARNESS='' resolve_tunable REVIEW_HARNESS "$DOTENV")"
if [[ "$mode" == flags && -z "$configured_harness" ]] &&
  ((${#step_keys[@]} || ${#step_effort_keys[@]})); then
  configured_harness=claude
fi
configured=0 partial=0
[[ ! "$configured_harness" =~ ^(claude|codex|agy)$ ]] || configured=1
if [[ "$mode" == flags ]] && ((configured)); then
  current_harness="$configured_harness"
elif ! current_harness="$(resolve_review_harness "$DOTENV" 2>/dev/null)"; then
  [[ "$mode" == wizard || -n "$harness_arg" ]] || refuse_bad_harness "; nothing was written"
  current_harness=claude
fi
current_effort="$(resolve_review_effort "$DOTENV" 2>/dev/null)"
write_harness=1 write_model=1 write_effort=1
if [[ "$mode" == wizard ]]; then
  offer_resume
  if [[ -z "$saved_cli" && "$setup_action" == full ]] && ((configured)) && [[ -t 0 ]]; then
    menu 'What do you want to change?' 'Setup option' full \
      harness 'Change the agent CLI and choose a model' \
      model 'Change the review model' effort 'Change reasoning effort' \
      council 'Change the Code Finder council' full 'Re-run full setup' \
      risk-check 'Change the Risk Check model' \
      verifier-code 'Change the Code Verifier model' \
      verifier-intent 'Change the Intent Verifier model' \
      verifier-security 'Change the Security Verifier model'
    setup_action="$prompt_reply"
  fi
  if [[ "$setup_action" != full ]]; then
    ((configured)) || fail "the setup changed since this draft; run setup again and choose Start over"
    partial=1
    current_harness="$configured_harness"
    current_effort="$(REVIEW_EFFORT='' resolve_review_effort "$DOTENV" 2>/dev/null)"
  fi
  case "$setup_action" in
    full | harness) ;;
    *)
      [[ -z "$saved_cli" || "$saved_cli" == "$current_harness" ]] ||
        fail "the harness changed since this draft; run setup again and choose Start over"
      saved_cli="$current_harness"
      ;;
  esac
  if [[ -z "$saved_cli" ]]; then
    menu 'Agent CLI:' 'Agent CLI' "$current_harness" \
      claude "$(cli_label claude)" codex "$(cli_label codex)" agy "$(cli_label agy)"
    saved_cli="$prompt_reply"
  fi
  set_cli "$saved_cli"
  case "$setup_action" in
    harness)
      if [[ "$cli" == "$current_harness" ]]; then
        remove_progress
        printf 'No settings changed.\n' >&2
        exit 0
      fi
      write_effort=0
      ;;
    model) write_harness=0 write_effort=0 ;;
    effort) write_harness=0 write_model=0 ;;
    council | risk-check | verifier-*) write_harness=0 write_model=0 write_effort=0 ;;
  esac
else
  set_cli "${harness_arg:-$current_harness}"
  [[ -z "$model_arg" || "$model_arg" =~ $DOTENV_VALUE_RE ]] ||
    fail "a model name holds only letters, digits, and . _ : / @ [ ] -; nothing was written"
  [[ -z "$effort_arg" || " $REVIEW_EFFORT_LEVELS " == *" $effort_arg "* ]] ||
    fail "--effort takes one of: ${REVIEW_EFFORT_LEVELS}; nothing was written"
  if [[ -n "$max_parallel_arg" ]]; then
    if [[ ! "$max_parallel_arg" =~ ^[1-9][0-9]*$ ]] || ((max_parallel_arg < 1 || max_parallel_arg > 16)); then
      fail "--max-parallel takes an integer from 1 to 16; nothing was written"
    fi
  fi
  if ((configured)); then
    partial=1
    current_effort="$(REVIEW_EFFORT='' resolve_review_effort "$DOTENV" 2>/dev/null)"
    write_harness=0 write_model=0 write_effort=0
    [[ -z "$harness_arg" ]] || write_harness=1
    [[ -z "$model_arg" ]] || write_model=1
    [[ -z "$effort_arg" ]] || write_effort=1
    if [[ "$cli" != "$current_harness" ]]; then
      [[ -n "$model_arg" ]] || usage_error "--model is required when changing the harness"
    elif [[ -z "$model_arg" ]]; then
      model_arg="$(REVIEW_MODEL='' resolve_tunable REVIEW_MODEL "$DOTENV")"
    fi
  fi
  if [[ "$cli" != claude ]]; then
    [[ -n "$model_arg" ]] ||
      usage_error "--model is required with $cli, which has no default model; bash bin/setup-model.sh --list-models --harness $cli lists the names"
    REVIEW_MODEL="$model_arg" resolve_review_model "$DOTENV" "$cli" >/dev/null || exit 1
  fi
fi

check_on_path || exit 1
make_work_dirs
if [[ "$cli" == claude ]]; then
  require_claude_version || exit 1
  check_claude_login || exit 1
elif [[ "$cli" == codex ]]; then
  find_real_codex || exit 1
  check_codex_login || exit 1
  check_temp_root || exit 1
else
  check_agy_login || exit 1
  check_temp_root || exit 1
fi

current_model=""
if [[ "$current_harness" == "$cli" ]]; then
  if ((partial)); then
    current_model="$(REVIEW_MODEL='' resolve_tunable REVIEW_MODEL "$DOTENV")"
  else
    current_model="$(resolve_tunable REVIEW_MODEL "$DOTENV")"
  fi
fi
catalog=""
if [[ "$cli" != claude ]]; then
  load_catalog || true
  if [[ "$mode" == flags ]]; then
    model="$model_arg"
  elif ((write_model == 0)); then
    model="$current_model"
  elif [[ -n "$saved_model" ]]; then
    model="$saved_model"
  elif ((${#slugs[@]} == 0)); then
    printf '\n%s listed no models, so type a model name the %s CLI accepts.\n' "$(catalog_command)" "$cli" >&2
    ask_model 'Model' "$current_model"
    model="$prompt_reply"
  else
    printf '\nModels your %s account lists:\n' "$cli" >&2
    model_options=()
    current_listed=0
    for i in "${!slugs[@]}"; do
      model_options+=("${slugs[$i]}" "${descriptions[$i]}")
      [[ "${slugs[$i]}" != "$current_model" ]] || current_listed=1
    done
    if picker_size; then
      model_default="${current_model:-${slugs[0]}}"
      if [[ ! "$current_model" =~ $DOTENV_VALUE_RE ]]; then
        model_default="${slugs[0]}"
      elif ((current_listed == 0)) && [[ -n "$current_model" ]]; then
        model_options+=("$current_model" "current model")
      fi
      custom_model='type a model name'
      single_picker 'Model:' "$model_default" "${model_options[@]}" "$custom_model" ""
      if [[ "$prompt_reply" == "$custom_model" ]]; then
        ask_model 'Model name' "$current_model"
      fi
      model="$prompt_reply"
    else
      print_options "${model_options[@]}"
      printf '  %d) type a model name\n' "$((${#slugs[@]} + 1))" >&2
      while true; do
        ask_model "$(choice_prompt Model)" "${current_model:-1}"
        model="$prompt_reply"
        [[ "$model" =~ ^[0-9]+$ ]] || break
        pick=$((10#$model))
        if ((pick >= 1 && pick <= ${#slugs[@]})); then
          model="${slugs[$((pick - 1))]}"
          break
        elif ((pick == ${#slugs[@]} + 1)); then
          ask_model 'Model name' "$current_model"
          model="$prompt_reply"
          break
        fi
        printf 'Choose a number or a name from the list.\n' >&2
      done
    fi
  fi
  REVIEW_MODEL="$model" resolve_review_model "$DOTENV" "$cli" >/dev/null || exit 1
  model_out="$model"
else
  daemon_model="$(REVIEW_MODEL='' resolve_review_model /dev/null)"
  if [[ "$mode" == flags ]]; then
    model="${model_arg:-$daemon_model}"
  elif ((write_model == 0)); then
    model="${current_model:-$daemon_model}"
  elif [[ -n "$saved_model" ]]; then
    model="$saved_model"
  else
    printf '\nModel the claude CLI runs; the default is %s. From claude --help:\n' "$daemon_model" >&2
    claude --help 2>/dev/null | awk '/^ +--model /{on=1; print; next} on && /^   /{print; next} {on=0}' |
      LC_ALL=C tr -d '\000-\011\013-\037\177' >&2 || true
    ask_model 'Model' "${current_model:-$daemon_model}"
    model="$prompt_reply"
  fi
  model_out="$model"
  if [[ "$model" == "$daemon_model" ]]; then
    model_out=""
    if ((write_model)); then
      printf 'REVIEW_MODEL stays empty, so reviews follow the daemon default, now %s.\n' "$daemon_model" >&2
    fi
  elif ((write_model)) && [[ "$model" != *claude-* ]]; then
    setup_line "$warning_color" "$model is not a full model name; if it is an alias, the model it names can change when the claude CLI updates."
  fi
fi
[[ "$mode" != wizard ]] || saved_model="$model"

levels="$(usable_levels "$model")"
[[ -n "$levels" ]] || fail "$model supports none of the effort levels the daemon accepts ($REVIEW_EFFORT_LEVELS); nothing was written"
daemon_effort="$(REVIEW_EFFORT='' resolve_review_effort /dev/null)"
if [[ "$mode" == flags ]]; then
  default_effort="$daemon_effort"
  effort_source=default
  if ((configured)); then
    default_effort="$current_effort"
    effort_source=current
  fi
  effort="${effort_arg:-$default_effort}"
  if [[ " $levels " != *" $effort "* ]]; then
    [[ -z "$effort_arg" ]] ||
      fail "$model on $cli takes effort ${levels// /, }, not ${effort}; nothing was written"
    fail "$model on $cli takes effort ${levels// /, }, not the $effort_source ${effort}; pass --effort with one of them; nothing was written"
  fi
elif ((write_effort == 0)) && [[ " $levels " == *" $current_effort "* ]]; then
  effort="$current_effort"
elif ((write_effort == 0)) && [[ "$setup_action" != harness ]]; then
  fail "$model on $cli takes effort ${levels// /, }, not the current $current_effort; set a compatible effort or pass --model and --effort together; nothing was written"
elif [[ -n "$saved_effort" && " $levels " == *" $saved_effort "* ]]; then
  write_effort=1
  effort="$saved_effort"
else
  write_effort=1
  default_effort="$current_effort"
  [[ " $levels " == *" $default_effort "* ]] || default_effort="${levels%% *}"
  effort_options=()
  for level in $levels; do
    description=""
    [[ -z "$catalog" ]] || description="$(jq -r --arg m "$model" --arg l "$level" 'first(.models[]?
      | select(.slug == $m) | .supported_reasoning_levels[]? | objects | select(.effort == $l)
      | .description | strings | gsub("[[:cntrl:]]"; "")) // ""' <<<"$catalog" 2>/dev/null)" || description=""
    effort_options+=("$level" "$description")
  done
  printf '\n' >&2
  menu "Effort levels $model takes:" 'Effort' "$default_effort" "${effort_options[@]}"
  effort="$prompt_reply"
fi
[[ "$mode" != wizard ]] || saved_effort="$effort"
effort_out="$effort"
# Pin effort for codex and agy: a future default might not suit the pinned model.
if [[ "$cli" == claude && "$effort" == "$daemon_effort" ]]; then
  effort_out=""
  if ((write_effort)); then
    printf 'REVIEW_EFFORT stays empty, so reviews follow the daemon default, now %s.\n' "$daemon_effort" >&2
  fi
fi

if [[ "$mode" == wizard && ("$setup_action" == full || "$setup_action" == council) ]]; then
  current_council="$(CODE_FINDER_COUNCIL_MODELS='' resolve_tunable CODE_FINDER_COUNCIL_MODELS "$DOTENV")"
  if [[ "$council_stage" != confirmed ]]; then
    saved_test=""
    choose_council "$current_council"
    council_stage=confirmed
  fi
  council_arg="$saved_council"
  if [[ "$current_council" != "$council_arg" || ("$setup_action" == full && -n "$current_council") ]]; then
    council_write=1
  fi
elif [[ "$council_write" == 0 ]]; then
  if ((partial)); then
    council_arg="$(CODE_FINDER_COUNCIL_MODELS='' resolve_tunable CODE_FINDER_COUNCIL_MODELS "$DOTENV")"
  else
    council_arg="$(resolve_tunable CODE_FINDER_COUNCIL_MODELS "$DOTENV")"
  fi
  council_stage=confirmed
fi
council=""
if [[ -n "$council_arg" ]]; then
  council="$(parse_code_finder_models "$council_arg" "$cli")" || exit 1
fi
if [[ "$mode" == wizard && ("$setup_action" == risk-check || "$setup_action" == verifier-*) ]]; then
  step_key="$(step_model_key "$setup_action")"
  if [[ -z "$saved_step" ]]; then
    default_target="$(default_step_target "$setup_action" "$cli" "$model")"
    current_spec="$(resolve_tunable "$step_key" "$DOTENV")"
    while true; do
      ask "Model for $setup_action (:default uses $default_target)" "${current_spec:-:default}"
      if [[ "$prompt_reply" == :default ]]; then
        saved_step=:default
        break
      fi
      if step_target="$(parse_step_target "$setup_action" "$prompt_reply" "$cli" "$model" 2>/dev/null)"; then
        saved_step="$step_target"
        break
      fi
      setup_line "$warning_color" 'Enter one model or harness:model.'
    done
  fi
  step_keys+=("$step_key")
  step_values+=("${saved_step#:default}")
fi
for step_i in "${!step_keys[@]}"; do
  step_value="${step_values[$step_i]}"
  [[ "$step_value" != *,* ]] || fail 'a workflow step takes one model'
  if [[ -n "$step_value" ]]; then
    parse_code_finder_models "$step_value" "$cli" >/dev/null || exit 1
  fi
done
build_step_probe_plan || exit 1
check_probe_efforts || exit 1
if [[ "$mode" == wizard ]] || ((test_call)); then
  print_probe_notice "$(printf '%s\n' "${probe_step_targets[@]}")"
fi
if [[ "$mode" == wizard ]]; then
  test_call=0
  if [[ -z "$saved_test" ]]; then
    menu 'Test call (the prompt "Reply with OK"):' 'Test call' send \
      send "Check the models listed above" skip "Write the settings without checking"
    saved_test="$prompt_reply"
  fi
  [[ "$saved_test" != send ]] || test_call=1
  council_display="${council//$'\n'/, }"
  printf '\nReview setup\n  CLI: %s\n  Model: %s\n  Effort: %s\n  Code Finder council: %s\n' \
    "$(cli_label "$cli")" "$model" "$effort" "${council_display:-default review model}" >&2
  if [[ "$test_call" == 1 ]]; then
    printf '  Test calls: send before saving\n\n' >&2
  else
    printf '  Test calls: skip\n\n' >&2
  fi
fi
if [[ "$test_call" == 1 ]]; then
  if [[ "$cli" == claude ]]; then
    check_claude_sandbox || exit 1
  fi
  check_secondary_harnesses || exit 1
  run_test_call || exit 1
  test_step_models || exit 1
else
  setup_line "$warning_color" "$model on $cli is not verified; the first review will show whether it works."
fi

settings=()
((write_harness == 0)) || settings+=("REVIEW_HARNESS=$cli")
((write_model == 0)) || settings+=("REVIEW_MODEL=$model_out")
((write_effort == 0)) || settings+=("REVIEW_EFFORT=$effort_out")
if [[ "$council_write" == 1 ]]; then
  settings+=("CODE_FINDER_COUNCIL_MODELS=${council//$'\n'/,}")
fi
[[ -z "$max_parallel_arg" ]] || settings+=("MAX_PARALLEL=$max_parallel_arg")
for step_i in "${!step_keys[@]}"; do
  settings+=("${step_keys[$step_i]}=${step_values[$step_i]}")
done
for step_i in "${!step_effort_keys[@]}"; do
  settings+=("${step_effort_keys[$step_i]}=${step_effort_values[$step_i]}")
done
if ((${#settings[@]} == 0)); then
  remove_progress
  printf 'No settings changed.\n' >&2
  exit 0
fi
writing_settings=1
set_dotenv_keys "$DOTENV" "${settings[@]}" || exit 1
remove_progress
printf '%s\n' "${settings[@]}"
printf 'Wrote these lines to %s.\n' "$DOTENV" >&2
for key in REVIEW_HARNESS REVIEW_MODEL REVIEW_EFFORT CODE_FINDER_COUNCIL_MODELS; do
  [[ -z "$(printenv "$key" || true)" ]] ||
    setup_line "$warning_color" "$key is also set in your shell environment, which overrides .env."
done
for key in "${!step_keys[@]}"; do
  key="${step_keys[$key]}"
  [[ -z "$(printenv "$key" || true)" ]] ||
    setup_line "$warning_color" "$key is also set in your shell environment, which overrides .env."
done
for key in "${!step_effort_keys[@]}"; do
  key="${step_effort_keys[$key]}"
  [[ -z "$(printenv "$key" || true)" ]] ||
    setup_line "$warning_color" "$key is also set in your shell environment, which overrides .env."
done
printf 'The daemon reads these settings every polling cycle, so a running daemon uses them from its next cycle without a restart.\n' >&2

plist="$HOME/Library/LaunchAgents/com.user.pr-review.plist"
if [[ -e "$plist" ]]; then
  plist_path="$(plutil -extract EnvironmentVariables.PATH raw -o - "$plist" 2>/dev/null)" || plist_path=""
  cli_dir="$(dirname "$(command -v "$cli")")"
  [[ ":$plist_path:" == *":$cli_dir:"* ]] ||
    setup_line "$warning_color" "The installed launchd job's PATH does not include $cli_dir, where $cli lives; re-run bash bin/install.sh so the background daemon can find it."
fi
