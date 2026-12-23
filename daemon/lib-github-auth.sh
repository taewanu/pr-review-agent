# shellcheck shell=bash

# App endpoints reject gh's Authorization: token scheme; send JWTs with curl.

APP_KEY_PATH="${APP_KEY_PATH:-$HOME/.pr-review-agent/app.pem}"

require_app_key() {
  if [[ ! -r "$APP_KEY_PATH" ]]; then
    log_err "App private key not readable at $APP_KEY_PATH — place it there or set APP_KEY_PATH (ADR 0036)"
    return 1
  fi
}

_b64url() {
  openssl base64 -A | tr '+/' '-_' | tr -d '='
}

# Backdate iat to tolerate a fast local clock and keep exp below GitHub's ten-minute ceiling.
_app_jwt() {
  local app_id="$1" now header payload signing_input signature stderr_capture
  now="$(date +%s)"

  header="$(printf '{"alg":"RS256","typ":"JWT"}' | _b64url)"
  payload="$(printf '{"iat":%d,"exp":%d,"iss":"%s"}' "$((now - 60))" "$((now + 540))" "$app_id" | _b64url)"
  signing_input="${header}.${payload}"

  stderr_capture="$(mktemp -t pr-review-app.XXXXXX)"
  if ! signature="$(printf '%s' "$signing_input" | openssl dgst -sha256 -sign "$APP_KEY_PATH" 2>"$stderr_capture" | _b64url)"; then
    log_err "could not sign the App JWT with ${APP_KEY_PATH}: $(<"$stderr_capture")"
    rm -f "$stderr_capture"
    return 1
  fi
  rm -f "$stderr_capture"

  printf '%s.%s' "$signing_input" "$signature"
}

# Do not log the token response; extract only safe error fields on failure.
_mint_installation_token() {
  local app_id="$1" installation_id="$2" jwt response token expires_at
  local api_message stderr_capture

  jwt="$(_app_jwt "$app_id")" || return 1

  stderr_capture="$(mktemp -t pr-review-app.XXXXXX)"
  if ! response="$(curl -sS -X POST \
    --connect-timeout 10 --max-time 30 \
    -H "Authorization: Bearer ${jwt}" \
    -H "Accept: application/vnd.github+json" \
    "https://api.github.com/app/installations/${installation_id}/access_tokens" 2>"$stderr_capture")"; then
    log_err "installation token request failed for installation ${installation_id}: $(<"$stderr_capture")"
    rm -f "$stderr_capture"
    return 1
  fi
  rm -f "$stderr_capture"

  # Reject non-JSON responses before reading fields under errexit.
  if ! jq -e . >/dev/null 2>&1 <<<"$response"; then
    log_err "installation token response was not JSON for installation ${installation_id}"
    return 1
  fi

  # Bash's tab-delimited read collapses empty columns and could mistake an API error for a token.
  token="$(jq -r '.token // empty' <<<"$response")"
  expires_at="$(jq -r '.expires_at // empty' <<<"$response")"

  if [[ -z "$token" ]]; then
    api_message="$(jq -r '.message // empty' <<<"$response")"
    log_err "installation token rejected: ${api_message:-no message in response}"
    return 1
  fi

  printf '%s %s' "$token" "$expires_at"
}

_app_get() {
  local jwt="$1" url="$2" response stderr_capture
  stderr_capture="$(mktemp -t pr-review-app.XXXXXX)"
  if ! response="$(curl -sS -w '\n%{http_code}' \
    --connect-timeout 10 --max-time 30 \
    -H "Authorization: Bearer ${jwt}" \
    -H "Accept: application/vnd.github+json" \
    "$url" 2>"$stderr_capture")"; then
    log_err "GET ${url} failed: $(<"$stderr_capture")"
    rm -f "$stderr_capture"
    return 1
  fi
  rm -f "$stderr_capture"
  printf '%s' "$response"
}

# A 404 means not installed (1); a transport or server failure is inconclusive (2).
_app_installation_body() {
  local owner="$1" repo="$2" app_id="$3" jwt response http_code

  jwt="$(_app_jwt "$app_id")" || return 2
  response="$(_app_get "$jwt" "https://api.github.com/repos/${owner}/${repo}/installation")" || return 2

  http_code="$(tail -1 <<<"$response")"
  case "$http_code" in
    200) ;;
    404) return 1 ;;
    *)
      log_err "installation probe for ${owner}/${repo} answered ${http_code}"
      return 2
      ;;
  esac

  sed '$d' <<<"$response"
}

# A 404 means not installed (1); a transport or server failure is inconclusive (2).
app_installation_id() {
  local owner="$1" repo="$2" app_id="$3" body id rc=0

  body="$(_app_installation_body "$owner" "$repo" "$app_id")" || rc=$?
  ((rc == 0)) || return "$rc"

  if ! id="$(jq -r '.id // empty' <<<"$body" 2>/dev/null)"; then
    log_err "installation probe for ${owner}/${repo} returned unparseable JSON"
    return 2
  fi
  if [[ -z "$id" ]]; then
    log_err "installation probe for ${owner}/${repo} answered 200 with no installation id"
    return 2
  fi
  printf '%s' "$id"
}

discover_missing_installations() {
  local app_id="$1" repo owner name rc missing=()
  shift

  for repo in "$@"; do
    owner="${repo%%/*}"
    name="${repo##*/}"
    app_installation_id "$owner" "$name" "$app_id" >/dev/null && continue
    rc=$?
    if [[ "$rc" -eq 1 ]]; then
      missing+=("$repo")
      printf '%s\n' "$repo"
    fi
  done

  if [[ ${#missing[@]} -gt 0 ]]; then
    log_err "App not installed on: ${missing[*]} (skipped until you install it)"
  fi
}

# REST comment logins add [bot]; GraphQL author logins do not.
app_auth_init() {
  local owner="$1" repo="$2" app_id="$3" body id slug rc=0

  body="$(_app_installation_body "$owner" "$repo" "$app_id")" || rc=$?
  ((rc == 0)) || return "$rc"

  if ! id="$(jq -r '.id // empty' <<<"$body" 2>/dev/null)"; then
    log_err "installation probe for ${owner}/${repo} returned unparseable JSON"
    return 2
  fi
  slug="$(jq -r '.app_slug // empty' <<<"$body")"
  if [[ -z "$id" || -z "$slug" ]]; then
    log_err "installation probe for ${owner}/${repo} answered 200 without an id or app_slug"
    return 2
  fi

  PRA_APP_ID="$app_id"
  PRA_INSTALLATION_ID="$id"
  # shellcheck disable=SC2034
  PRA_BOT_LOGIN_REST="${slug}[bot]"
  # shellcheck disable=SC2034
  PRA_BOT_LOGIN_GQL="$slug"
}

# Command substitutions lose newly minted cache entries with their subshell.
app_auth_warm() {
  _gh_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" || return 1
}

app_auth_bootstrap() {
  local owner="$1" repo="$2" app_id="$3" env_file="$4"
  [[ -n "$app_id" ]] || app_id="$(resolve_tunable GITHUB_APP_ID "$env_file")"
  if [[ -z "$app_id" ]]; then
    log_err "no GITHUB_APP_ID (pass --app-id or set it in .env) — cannot authenticate as the App (ADR 0036)"
    return 1
  fi
  if ! app_auth_init "$owner" "$repo" "$app_id"; then
    log_err "App not installed on ${owner}/${repo}, or the installation probe failed"
    return 1
  fi
  app_auth_warm || {
    log_err "could not mint an App token for ${owner}/${repo}"
    return 1
  }
}

_rfc3339_to_epoch() {
  date -u -j -f '%Y-%m-%dT%H:%M:%SZ' "$1" +%s 2>/dev/null ||
    date -u -d "$1" +%s 2>/dev/null ||
    true
}

# Expire cached tokens early so a new call doesn't start with a nearly expired token.
GH_TOKEN_REFRESH_MARGIN=300

# Assign the token without printing or exporting it: a command substitution
# would lose the cache, while exporting would expose it to agent children.
# Key the memory-only cache by installation; avoid persisting bearer credentials.
_gh_token() {
  local app_id="$1" installation_id="$2"
  local cache_key cached now token expires_at expiry minted

  # Clear the token first so a failed mint can't reuse the last token.
  _GH_TOKEN_VALUE=""

  cache_key="_GH_TOKEN_CACHE_${installation_id//[^0-9A-Za-z]/_}"
  now="$(date +%s)"
  cached="${!cache_key:-}"

  if [[ -n "$cached" ]]; then
    token="${cached%% *}"
    expiry="${cached##* }"
    if ((now + GH_TOKEN_REFRESH_MARGIN < expiry)); then
      _GH_TOKEN_VALUE="$token"
      return 0
    fi
  fi

  minted="$(_mint_installation_token "$app_id" "$installation_id")" || return 1
  token="${minted%% *}"
  expires_at="${minted##* }"

  # An invalid expiry doesn't invalidate the token; use GitHub's documented hour.
  expiry="$(_rfc3339_to_epoch "$expires_at")"
  [[ -n "$expiry" ]] || expiry=$((now + 3600))

  printf -v "$cache_key" '%s %s' "$token" "$expiry"
  _GH_TOKEN_VALUE="$token"
}

# Mint first: Bash still runs a command if its inline assignment's substitution fails.
# Scope the token to the allowed command so unrelated subprocesses never inherit it.
run_with_app_token() {
  local app_id="$1" installation_id="$2" token command timeout_secs=""
  shift 2

  if [[ "${1:-}" == "--timeout" ]]; then
    timeout_secs="${2:-}"
    if [[ ! "$timeout_secs" =~ ^[0-9]+$ ]]; then
      log_err "run_with_app_token --timeout needs a whole number of seconds, got '${timeout_secs}'"
      return 1
    fi
    shift 2
  fi

  if [[ $# -eq 0 ]]; then
    log_err "run_with_app_token needs a command to run"
    return 1
  fi

  command="$(basename -- "$1")"
  case "$command" in
    gh) ;;
    python3)
      if [[ "${2:-}" != *.py ]]; then
        log_err "run_with_app_token refuses 'python3 ${2:-}': the interpreter may hold an App token only to run a .py helper, never inline code (ADR 0036 decision 5)"
        return 1
      fi
      ;;
    *)
      log_err "run_with_app_token refuses '${command}': only gh and the daemon's .py helpers may hold an App token (ADR 0036 decision 5)."
      return 1
      ;;
  esac

  if ! _gh_token "$app_id" "$installation_id" || [[ -z "$_GH_TOKEN_VALUE" ]]; then
    log_err "no App installation token for installation ${installation_id}: refusing to run '$1' unauthenticated"
    return 1
  fi
  token="$_GH_TOKEN_VALUE"

  if [[ -n "$timeout_secs" ]]; then
    GH_TOKEN="$token" run_with_timeout "$timeout_secs" "$@"
  else
    GH_TOKEN="$token" "$@"
  fi
}
