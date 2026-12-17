# shellcheck shell=bash

# App endpoints reject the Authorization: token scheme gh uses. Use curl for
# the JWT leg; only the installation-token leg can use gh.

APP_KEY_PATH="${APP_KEY_PATH:-$HOME/.pr-review-agent/app.pem}"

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

  # openssl's own message separates a missing key from an unreadable or malformed
  # one, which "could not sign" alone cannot.
  stderr_capture="$(mktemp -t pr-review-app.XXXXXX)"
  if ! signature="$(printf '%s' "$signing_input" | openssl dgst -sha256 -sign "$APP_KEY_PATH" 2>"$stderr_capture" | _b64url)"; then
    log_err "could not sign the App JWT with ${APP_KEY_PATH}: $(<"$stderr_capture")"
    rm -f "$stderr_capture"
    return 1
  fi
  rm -f "$stderr_capture"

  printf '%s.%s' "$signing_input" "$signature"
}

# _mint_installation_token <app-id> <installation-id>
# Exchanges a JWT for an installation token, printing "<token> <expires_at>".
# curl rather than gh because of the Bearer requirement above. The response is
# parsed rather than trusted: a 4xx returns an error body with no `token` key,
# which would otherwise print as an empty credential and fail far from here.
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

  # Validate the body parses before reading any field. Guarded because an
  # unparseable body (proxy HTML, an empty 502) exits jq non-zero, and a bare
  # assignment would take the daemon down with `set -e` instead of returning.
  if ! jq -e . >/dev/null 2>&1 <<<"$response"; then
    log_err "installation token response was not JSON for installation ${installation_id}"
    return 1
  fi

  # Read fields separately: tab-delimited Bash read collapses empty columns,
  # which can put an API error in the token slot.
  token="$(jq -r '.token // empty' <<<"$response")"
  expires_at="$(jq -r '.expires_at // empty' <<<"$response")"

  if [[ -z "$token" ]]; then
    # The error message is safe to log; the token never is.
    api_message="$(jq -r '.message // empty' <<<"$response")"
    log_err "installation token rejected: ${api_message:-no message in response}"
    return 1
  fi

  printf '%s %s' "$token" "$expires_at"
}

# Distinguish transport failures from HTTP status codes so callers can decide
# whether a repository is uninstalled or the check was inconclusive.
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
app_installation_id() {
  local owner="$1" repo="$2" app_id="$3" jwt response id http_code

  jwt="$(_app_jwt "$app_id")" || return 2
  response="$(_app_get "$jwt" "https://api.github.com/repos/${owner}/${repo}/installation")" || return 2

  http_code="$(tail -1 <<<"$response")"
  case "$http_code" in
    200) ;;
    404) return 1 ;;
    *)
      # Logged because rc=2 leaves the repo in the watch list: without a line
      # here a 500 sweep is silent, and the operator sees only the per-PR
      # failures that follow.
      log_err "installation probe for ${owner}/${repo} answered ${http_code}"
      return 2
      ;;
  esac

  if ! id="$(sed '$d' <<<"$response" | jq -r '.id // empty' 2>/dev/null)"; then
    log_err "installation probe for ${owner}/${repo} returned unparseable JSON"
    return 2
  fi
  # A 200 body that parses but carries no `id` skips the guard above, and rc=2
  # keeps the repo in the watch list, so without a line here the operator has
  # nothing to correlate the per-PR failures against.
  if [[ -z "$id" ]]; then
    log_err "installation probe for ${owner}/${repo} answered 200 with no installation id"
    return 2
  fi
  printf '%s' "$id"
}

# Return the missing repos and log them together to avoid probing twice. Use
# this at startup rather than probing every repo every cycle; a failed probe
# is not evidence that the App is missing.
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

# Match artifacts by the App login: REST comments use `<slug>[bot]`, but GraphQL
# author nodes use `<slug>`. Both come from the same installation response.
app_auth_init() {
  local owner="$1" repo="$2" app_id="$3" jwt response http_code body id slug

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

  body="$(sed '$d' <<<"$response")"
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

# Warm the cache in the main shell: a mint in command substitution would
# disappear with the subshell and the next invocation would mint again.
app_auth_warm() {
  _gh_token "$PRA_APP_ID" "$PRA_INSTALLATION_ID" || return 1
}

_rfc3339_to_epoch() {
  date -u -j -f '%Y-%m-%dT%H:%M:%SZ' "$1" +%s 2>/dev/null ||
    date -u -d "$1" +%s 2>/dev/null ||
    true
}

# Treat a token as expired this many seconds early, covering the gap the naive
# check leaves: one that passes validation and then dies mid-request, failing a
# write that may not be safe to retry. An internal safety margin rather than an
# operator dial, so it carries no .env key; tests override it by assignment.
GH_TOKEN_REFRESH_MARGIN=300

# Assign the token without printing or exporting it: a command substitution
# would lose the cache, while exporting would expose it to agent children.
# Key the memory-only cache by installation; avoid persisting bearer credentials.
_gh_token() {
  local app_id="$1" installation_id="$2"
  local cache_key cached now token expires_at expiry minted

  # Cleared first so a failed mint cannot leave the previous call's token behind
  # for a caller that forgets to check the exit code.
  _GH_TOKEN_VALUE=""

  # Indirect expansion needs a name, so sanitize the id into one.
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

  # An unparseable expiry falls back to GitHub's documented hour rather than
  # failing the call: the token itself is valid, and the margin above absorbs
  # the imprecision.
  expiry="$(_rfc3339_to_epoch "$expires_at")"
  [[ -n "$expiry" ]] || expiry=$((now + 3600))

  printf -v "$cache_key" '%s %s' "$token" "$expiry"
  _GH_TOKEN_VALUE="$token"
}

# Check the mint before launching the allowed command. Prefixing gh with
# GH_TOKEN from a failed substitution can fall back to the operator's login.
#
# Allowlist gh and trusted daemon Python helpers, not arbitrary interpreters or
# wrappers. Allowed commands must not spawn agents that inherit the token.
#
# Apply the timeout to the command after minting. Wrapping this function itself
# would mint in a subshell and discard the cache; curl already bounds the mint.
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
