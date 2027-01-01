"""Exercise the opt-in integrated workflow without provider or GitHub access."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

DAEMON = Path(__file__).parents[1] / "daemon"
PR = "https://github.com/owner/repo/pull/1"
HEAD = "a" * 40
FUTURE_MARKERS = ("CURRENT_BODY", "FUTURE_FIX", "LIVE_ISSUE", "LIVE_GUIDANCE")
FROZEN_CLAIM = "FROZEN_CLAIM: Convert empty tallies to zero."


def _preset(
    tmp_path: Path, flag: str, *, poll: bool = False, **settings: str
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "bash",
            "-c",
            r"""
set -euo pipefail
SCRIPT_DIR="$1"
source "$SCRIPT_DIR/lib.sh"
require_commands() { :; }
workflow_codex_catalog() {
  [[ "${CATALOG:-}" != unavailable ]] || return 1
  if [[ -n "${CATALOG+x}" ]]; then printf '%s\n' "$CATALOG"
  else printf 'gpt-5.6-luna\tlow,high\ngpt-5.6-terra\tlow\n'; fi
}
require_review_harness() { printf 'preflight: %s\n' "$*" >&2; }
resolve_review_harness() { printf '%s' "${REVIEW_HARNESS:-missing}"; }
resolve_review_model() { printf '%s' "${REVIEW_MODEL:-missing}"; }
require_app_key() {
  printf '%s|%s|%s|%s|%s|%s|%s|%s\n' "$DRY_RUN" "$PRA_BOUNDED_REVIEW" "$REVIEW_HARNESS" \
    "$REVIEW_MODEL" "${REVIEW_EFFORT:-}" "${RISK_CHECK_MODEL:-}" "${CODE_FINDER_COUNCIL_MODELS:-}" \
    "${SECURITY_FINDER_MODEL:-}"
  exit 0
}
if [[ "$2" == --workflow-live ]]; then
  set -- "$2" "$4" "$3"
elif [[ -z "$2" ]]; then
  set -- "$3"
else
  set -- "$2" "$3"
fi
source "$SCRIPT_DIR/review-stage-init.sh"
""",
            "bash",
            str(DAEMON),
            flag,
            PR,
            HEAD,
        ],
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "PR_REVIEW_FROM_POLL": "1" if poll else "0",
            "HOME": str(tmp_path),
            **settings,
        },
        timeout=15,
    )


@pytest.mark.parametrize(("flag", "dry"), [("--workflow-test", "1"), ("--workflow-live", "0")])
def test_workflow_flags_are_explicit_single_pr_presets(tmp_path, flag, dry):
    result = _preset(tmp_path, flag)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == (
        f"{dry}|selective|codex|gpt-5.6-luna|low|agy:gemini-4-neon|"
        "codex:gpt-5.6-luna,codex:gpt-5.6-terra|codex:gpt-5.6-luna"
    )


@pytest.mark.parametrize("flag", ["--workflow-test", "--workflow-live"])
def test_preset_uses_only_listed_low_effort_models(tmp_path, flag):
    catalog = "gpt-8-luna\tlow\ngpt-9-terra\thigh\ngpt-8-terra\tmedium,low\ngpt-5.6-luna\tlow"
    result = _preset(tmp_path, flag, CATALOG=catalog)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("|")[6] == "codex:gpt-5.6-luna,codex:gpt-8-terra"


def test_unavailable_catalog_stops_before_auth(tmp_path):
    result = _preset(tmp_path, "--workflow-live", CATALOG="unavailable")
    assert result.returncode != 0 and result.stdout == ""
    assert "Cannot check Codex models" in result.stderr


def test_preset_keeps_one_finder_without_a_compatible_peer(tmp_path):
    result = _preset(tmp_path, "--workflow-test", CATALOG="gpt-8-luna\tlow\ngpt-8-terra\thigh")
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("|")[6] == "codex:gpt-8-luna"
    assert "one Code Finder" in result.stderr


@pytest.mark.parametrize("catalog", ["", "gpt-8-terra\tlow\ngpt-8-luna\thigh"])
def test_preset_stops_before_auth_without_a_compatible_primary(tmp_path, catalog):
    result = _preset(tmp_path, "--workflow-live", CATALOG=catalog)
    assert result.returncode != 0 and result.stdout == ""
    assert "requires a Codex Luna" in result.stderr


@pytest.mark.parametrize(
    ("harness", "flag", "mode", "expected"),
    [
        ("codex", "", None, "selective"),
        ("agy", "", None, "selective"),
        ("codex", "", "off", ""),
        ("agy", "", "off", ""),
        ("claude", "", None, ""),
        ("codex", "--dry-run", None, ""),
        ("agy", "--dry-run", None, ""),
        ("codex", "--workflow-test", "off", ""),
    ],
)
def test_bounded_mode_follows_live_harness_with_explicit_opt_out(
    tmp_path, harness, flag, mode, expected
):
    settings = {"REVIEW_HARNESS": harness, "REVIEW_MODEL": "test-model"}
    if mode is not None:
        settings["PRA_BOUNDED_REVIEW"] = mode
    result = _preset(tmp_path, flag, poll=not flag, **settings)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("|")[1] == expected
    if harness == "codex":
        assert f"preflight: codex{' --bounded' if expected else ''}\n" in result.stderr


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"CODE_FINDER_COUNCIL_MODELS": "codex:test, claude:sonnet"}, ""),
        ({"INTENT_FINDER_MODEL": "claude:sonnet"}, ""),
        ({"SECURITY_FINDER_MODEL": "claude:sonnet"}, ""),
        ({"CODE_VERIFIER_MODEL": "claude:sonnet"}, ""),
        ({"INTENT_VERIFIER_MODEL": "claude:sonnet"}, ""),
        ({"SECURITY_VERIFIER_MODEL": "claude:sonnet"}, ""),
        ({"RISK_CHECK_MODEL": "claude:haiku"}, ""),
        ({"RISK_CHECK_MODEL": "agy:non-gemini"}, ""),
        ({"RISK_CHECK_MODEL": "agy:gemini-4-neon"}, "selective"),
        ({"CODE_FINDER_COUNCIL_MODELS": "codex:test,agy:gemini-test,claude:sonnet"}, "selective"),
        (
            {"CODE_FINDER_COUNCIL_MODELS": "claude:sonnet", "PRA_BOUNDED_REVIEW": "selective"},
            "selective",
        ),
    ],
)
def test_only_compatible_role_configurations_get_the_bounded_default(tmp_path, settings, expected):
    result = _preset(tmp_path, "", REVIEW_HARNESS="codex", REVIEW_MODEL="test-model", **settings)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("|")[1] == expected
    assert f"preflight: codex{' --bounded' if expected else ''}\n" in result.stderr
    assert ("configured roles are incompatible" in result.stderr) == (not expected)


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"REVIEW_FALLBACK_MODELS": "agy:gemini-4-neon"}, ""),
        ({"REVIEW_FALLBACK_MODELS": "codex:backup"}, "selective"),
        (
            {"REVIEW_FALLBACK_MODELS": "codex:backup", "INTENT_FINDER_MODEL": "agy:gemini-4-neon"},
            "",
        ),
        (
            {"REVIEW_FALLBACK_MODELS": "agy:gemini-4-neon", "PRA_BOUNDED_REVIEW": "selective"},
            "selective",
        ),
    ],
)
def test_live_default_preserves_cross_harness_quota_fallbacks(tmp_path, settings, expected):
    result = _preset(tmp_path, "", REVIEW_HARNESS="codex", REVIEW_MODEL="test-model", **settings)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("|")[1] == expected


@pytest.mark.parametrize(
    ("harness", "settings", "message"),
    [
        ("claude", {"PRA_BOUNDED_REVIEW": "selective"}, "supports only Codex and agy"),
        ("agy", {"SKIP_EDITOR": "1"}, "requires verification enabled"),
        (
            "codex",
            {"PRA_BOUNDED_REVIEW": "off", "PRA_BOUNDED_DIFF": "lookup"},
            "PRA_BOUNDED_DIFF requires",
        ),
    ],
)
def test_invalid_bounded_configuration_fails_before_auth(tmp_path, harness, settings, message):
    result = _preset(tmp_path, "", REVIEW_HARNESS=harness, **settings)
    assert result.returncode == 1
    assert message in result.stderr
    assert result.stdout == ""


def test_live_workflow_is_rejected_from_poll_before_auth_or_agents(tmp_path):
    result = _preset(tmp_path, "--workflow-live", poll=True)
    assert result.returncode != 0
    assert "poll" in result.stderr.lower()
    assert result.stdout == ""


@pytest.mark.parametrize("flag", ["--workflow", "--workflow-live=yes", "--workflow-testx"])
def test_near_miss_flags_stop_before_auth_or_agents(tmp_path, flag):
    result = _preset(tmp_path, flag)
    assert result.returncode != 0
    assert "unknown flag" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    "case",
    [
        "dry",
        "malformed",
        "live",
        "stale",
        "moved",
        "late",
        "default-live",
        "unavailable-peer",
        "default-unavailable-peer",
        "rejected-after-tool",
        "all-unavailable",
        "default-moved",
        "default-late",
        "default-malformed",
        "default-large-patch",
        "default-large-guidance",
        "default-large-restricted",
        "explicit-large-patch",
        "explicit-large-guidance",
        "pinned",
        "frozen",
        "frozen-drift",
        "duplicate-dry",
        "duplicate-live",
        "cap",
    ],
)
def test_full_workflow_renders_only_complete_reviews(tmp_path, case):
    rejected_peer = case.endswith("unavailable-peer")
    case = case.replace("unavailable-peer", "live")
    live_default = case.startswith("default-")
    explicit = case.startswith("explicit-")
    case = case.removeprefix("default-").removeprefix("explicit-")
    oversized = case.startswith("large-")
    malformed = case == "malformed"
    duplicate = case.startswith("duplicate-") or case == "cap"
    publish = case in {"live", "duplicate-live"} or (oversized and not explicit)
    requirement = "Empty rate inputs must produce a defined result."
    historical = case == "pinned" or case.startswith("frozen")
    frozen = case.startswith("frozen")
    daemon = tmp_path / "daemon"
    daemon.mkdir()
    for pattern in ("*.sh", "*.py", "*.sb"):
        for script in DAEMON.glob(pattern):
            shutil.copyfile(script, daemon / script.name)
    sandbox = os.environ.get("PRA_TEST_SERENA_SANDBOX") == "1"
    path = str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]
    if sandbox:
        tools = Path(".local/share/pr-review-agent/serena")
        (tmp_path / tools).parent.mkdir(parents=True)
        (tmp_path / tools).symlink_to(Path.home() / tools)
    clone = tmp_path / "clone"
    clone.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=clone, text=True).strip()

    def commit(message):
        git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            message,
        )

    git("init", "-q")
    git("config", "commit.gpgsign", "false")
    if historical:
        (clone / "REVIEW.md").write_text("HISTORICAL_GUIDANCE\n")
        (clone / "client.py").write_text("import main\nmain.coverage_percent(0, 0)\n")
        git("add", "REVIEW.md", "client.py")
        commit("historical base")
        base = git("rev-parse", "HEAD")
        archived = Path(__file__).with_name("fixtures") / "replay_152_patch.txt"
        buggy = "\n".join(line[1:] for line in archived.read_text().splitlines()[6:]) + "\n"
        (clone / "main.py").write_text(buggy)
        quote = "return reviewed / total * 100"
        line = 9
    else:
        (clone / "main.py").write_text("def rate(n):\n    return 1 / n\n")
        if case == "cap":
            (clone / "main.py").write_text("def rate(n):\n    return 1 / n\n\nrate(-1)\n")
        (clone / "client.py").write_text("import main\nmain.rate(0)\n")
        quote = "return 1 / n"
        line = 2
    git("add", "main.py", "client.py")
    if case in {"large-patch", "large-restricted"}:
        (clone / "main.py").write_text("def rate(n):\n    return 1 / n\n" + "# note\n" * 2500)
        git("add", "main.py")
    if case == "large-guidance":
        (clone / "AGENTS.md").write_text("Convention\n" * 1600)
        git("add", "AGENTS.md")
    if case == "large-restricted":
        (clone / ".env").write_text("SETTING=value\n")
        git("add", "-f", ".env")
    commit("test: coverage-percent helper for resolution dogfood")
    pinned = git("rev-parse", "HEAD")
    patch_paths = ["main.py", ".env"] if case == "large-restricted" else ["main.py"]
    (tmp_path / "patch").write_text(git("show", "--format=", "HEAD", "--", *patch_paths) + "\n")
    if historical:
        assert (tmp_path / "patch").read_text() == archived.read_text()
        guarded = buggy.replace(quote, "return 0.0 if total == 0 else reviewed / total * 100")
        ns = {}
        exec(buggy, ns)
        with pytest.raises(ZeroDivisionError):
            ns["coverage_percent"](0, 0)
        exec(guarded, ns)
        assert ns["coverage_percent"](0, 0) == 0.0
        (clone / "main.py").write_text(guarded)
        (clone / "REVIEW.md").write_text("LIVE_GUIDANCE\n")
        git("add", "main.py", "REVIEW.md")
        commit("FUTURE_FIX: fix: guard empty-PR coverage against ZeroDivisionError")
        live = git("rev-parse", "HEAD")
        git("checkout", "-q", "--detach", pinned)
        (tmp_path / "snapshot.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "repo": "owner/repo",
                    "pr": 1,
                    "head_sha": pinned,
                    "base_sha": base,
                    "source": "synthetic archived requirement",
                    "title": "FROZEN_TITLE: Report review coverage",
                    "body": FROZEN_CLAIM,
                    "linked_issues": [
                        {
                            "repo": "owner/issues",
                            "number": 42,
                            "title": "FROZEN_ISSUE",
                            "body": "Report the percentage.",
                        }
                    ],
                }
            )
        )
    finding = {
        "path": "main.py",
        "line": line,
        "severity": "important",
        "type": "bug",
        "confidence": 100,
        "body": "**Zero input raises.** rate(0) divides by zero.",
        "quote": quote,
        "verification_gap": "Checked the division.",
    }
    findings = [finding, {"line": "bad"}] if malformed else [finding]
    decision = {
        "index": 0,
        "action": "keep",
        "changed_path": {
            "path": "main.py",
            "side": "new",
            "line": line,
            "reason": "Zero reaches the division.",
        },
    }
    payloads = {
        "code": {"comments": findings},
        "empty": {"comments": []},
        "verifier-code": {"decisions": [decision]},
    }
    if duplicate:
        finding["body"] = (
            "**Zero input raises.** `rate(0)` raises `ZeroDivisionError`. Guard `n == 0`."
        )
        payloads.update(
            {
                "intent": {
                    "comments": [
                        {
                            **finding,
                            "type": "intent",
                            "body": (
                                "Empty input violates the requirement: `rate(0)` divides by zero. "
                                "Handle `n == 0`."
                            ),
                        }
                    ]
                },
                "verifier-intent": {
                    "summary": "Zero input violates the rate requirement.",
                    "decisions": [
                        {
                            "index": 2 if case == "cap" else 1,
                            "action": "keep",
                            "missing_requirement": requirement,
                            "description_only": False,
                        }
                    ],
                },
            }
        )
    if case == "cap":
        findings.append(
            {
                **finding,
                "line": 4,
                "severity": "nit",
                "body": "Negative input returns a negative rate. Validate the range.",
                "quote": "rate(-1)",
            }
        )
        payloads["verifier-code"]["decisions"].append(
            {
                **decision,
                "index": 1,
                "changed_path": {**decision["changed_path"], "line": 4},
            }
        )
    if frozen:
        payloads.update(
            {
                "security": {
                    "comments": [{**finding, "body": "**Security candidate.** Check the divisor."}]
                },
                "intent": {
                    "comments": [
                        {
                            **finding,
                            "type": "intent",
                            "body": "**Empty tally.** Check the coverage requirement.",
                        }
                    ]
                },
                "verifier-security": {"decisions": [{"index": 2, "action": "drop"}]},
                "verifier-intent": {"decisions": [{"index": 1, "action": "drop"}]},
            }
        )
    for role, data in payloads.items():
        payload = json.dumps({"summary": "Checked the divisor.", **data})
        (tmp_path / role).write_text("```json\n" + payload + "\n```\n")

    with (daemon / "lib.sh").open("a") as lib:
        lib.write(r"""
require_commands() { :; }
workflow_codex_catalog() { printf 'gpt-5.6-luna\tlow\ngpt-5.6-terra\tlow\n'; }
require_review_harness() { :; }
require_app_key() { :; }
app_auth_init() {
  PRA_APP_ID=1 PRA_INSTALLATION_ID=1 PRA_BOT_LOGIN_GQL=test PRA_BOT_LOGIN_REST=test
}
app_auth_warm() { :; }
session_pause_active() { return 1; }
acquire_pr_lock() { echo "$HOME/lock"; }
release_pr_lock() { :; }
acquire_claude_slot() { echo 1; }
release_claude_slot() { :; }
record_usage_observation() { :; }
record_route_observation() { :; }
discover_sentinel_sha() { :; }
find_status_comment() { :; }
post_status_comment() { echo status >> "$HOME/writes"; echo 12; }
edit_status_comment() {
  echo edit >> "$HOME/writes"
  printf '%s\n' "$4" >"$HOME/status-body"
}
start_check_run() { echo check >> "$HOME/writes"; echo 8; }
complete_check_run() { echo "$4" >> "$HOME/writes"; }
conclude_review_check() {
  echo done >> "$HOME/writes"
  printf '%s\n' "$4" >"$HOME/check-state"
}
fetch_open_review_threads() {
  [[ "$CASE" == duplicate-live && -f "$HOME/posted.json" ]] || return 1
  jq '[.comments[] | {root_author:"test",path,original_line:.line,is_resolved:false}]' \
    "$HOME/posted.json"
}
derive_pr_metadata() {
  local head
  head="$(git -C "$HOME/clone" rev-parse HEAD)"
  if [[ "$CASE" == moved && -f "$HOME/calls" ]]; then head=changed; fi
  if [[ "$CASE" == pinned || "$CASE" == frozen* ]]; then
    echo metadata >>"$HOME/live-evidence-reads"
    local current="$LIVE_HEAD" base="$LIVE_HEAD"
    [[ "$CASE" != frozen-drift ]] || { current="$PINNED_HEAD"; base="$PINNED_BASE"; }
    jq -cn --arg h "$current" --arg b "$base" --arg case "$CASE" '{
      headRefOid:$h,headRepositoryOwner:{login:"owner"},headRepository:{name:"repo"},
      baseRefOid:$b,headRefName:"work",baseRefName:"main",
      body:("CURRENT_BODY: daemon/coverage.py carries a deliberate zero-guard bug " + $case),
      closingIssuesReferences:[{number:42,repository:{owner:{login:"owner"},name:"repo"}}],
      commits:[{
        oid:$h, messageHeadline:"FUTURE_FIX: fix: guard empty-PR coverage against ZeroDivisionError"
      }]}'
    return
  fi
  jq -cn --arg h "$head" --arg body "$REQUIREMENT" \
    '{headRefOid:$h,headRepositoryOwner:{login:"owner"},headRepository:{name:"repo"},
      baseRefOid:$h,headRefName:"work",baseRefName:"main",body:$body}'
}
make_clone_dir() {
  if [[ "$1" == pr-review-agent ]]; then echo "$HOME/clone"
  else mkdir -p "$HOME/risk/clone"; echo "$HOME/risk/clone"; fi
}
checkout_pr_head() { :; }
fetch_pr_ref() { git -C "$1" cat-file -e "$2^{commit}"; }
python3() {
  if [[ ("$CASE" == pinned || "$CASE" == frozen*) &&
        "$1" == */route_diff.py && "$2" == route ]]; then
    tee -a "$HOME/router-inputs" | command python3 "$@"
  else
    command python3 "$@"
  fi
}
run_with_app_token() {
  case "$*" in
    *"gh pr diff "*) cat "$HOME/patch" ;;
    *"gh api repos/owner/repo/compare/"*)
      echo compare >>"$HOME/live-evidence-reads"; cat "$HOME/patch" ;;
    *"gh issue view "*)
      echo issues >>"$HOME/live-evidence-reads"
      jq -cn --arg case "$CASE" '{title:"LIVE_ISSUE",body:("Guard the divisor. " + $case)}' ;;
    *review_guidance.py*)
      if [[ "$CASE" == pinned || "$CASE" == frozen* ]]; then shift 4; "$@"; fi ;;
    *"gh api repos/owner/repo/pulls/1 --jq .head.sha")
      if [[ "$CASE" == late ]]; then echo changed; else git -C "$HOME/clone" rev-parse HEAD; fi ;;
    *"--method POST repos/owner/repo/pulls/1/reviews"*)
      cp "${@: -1}" "$HOME/posted.json"
      echo review >> "$HOME/writes"; echo '{"id":2}' ;;
    *) echo "unexpected GitHub operation" >> "$HOME/error"; return 1 ;;
  esac
}
run_agent_agy() {
  echo "$4 $REVIEW_MODEL $REVIEW_EFFORT" >>"$HOME/calls"
  if [[ "$CASE" == cap ]]; then
    echo '{"risky":false}' >"$3"
  else
    echo '{"risky":true}' >"$3"
  fi
}
run_agent_codex() {
  local step="${PRA_UI_AGENT_NAME:-$4}"
  echo "$step $REVIEW_MODEL $REVIEW_EFFORT" >>"$HOME/calls"
  if [[ "$CASE" == large-* && -z "$BOUNDED_STATE" ]]; then
    echo "$step" >>"$HOME/standard-calls"
  elif [[ -z "$BOUNDED_STATE" ]]; then
    return 1
  fi
  if [[ "$step" == code && -n "$BOUNDED_STATE" ]]; then
    PYTHONPATH="$SCRIPT_DIR" python3 - "$BOUNDED_STATE" "$SCRATCH" \
      "$HEAD_OID" "$DIFF_FILE" <<'PYTHON'
import sys
from pathlib import Path
from review_budget import run
from review_tools import ReviewTools

state, repo, head, diff = sys.argv[1:]
tools = ReviewTools(Path(repo), None, head, diff=Path(diff))
run(Path(state), tools, "code", "file_read", path="client.py", start=1, end=2)
PYTHON
  fi
  if [[ "$CASE" == pinned || "$CASE" == frozen* || "$CASE" == duplicate-* || "$CASE" == cap ||
        ("$CASE" == dry && ("$step" == code* || "$step" == verifier-code)) ]]; then
    cp "$2" "$HOME/prompt-$step"
  fi
  if [[ ("$step" == code-2 && ("$CASE" == unavailable-peer || "$CASE" == rejected-after-tool)) ||
        ("$step" == code* && "$CASE" == all-unavailable) ]]; then
    if [[ "$CASE" == rejected-after-tool ]]; then echo '{"type":"item.started"}' >"$3.events"; fi
    jq -cn --arg msg \
      "The '$REVIEW_MODEL' model is not supported when using Codex with a ChatGPT account." \
      '{type:"turn.failed",error:{message:$msg}}' >>"$3.events"
    return 1
  fi
  echo 5 >"$3.tokens"
  echo '{}' >"$3.usage.json"
  if [[ -f "$HOME/$step" ]]; then cat "$HOME/$step" >"$3"; else cat "$HOME/empty" >"$3"; fi
}
""")
    args = ["--workflow-test"]
    if historical:
        args += ["--at-sha", pinned]
        args += (
            ["--replay-snapshot", tmp_path / "snapshot.json"] if frozen else ["--base-sha", base]
        )
    if publish or case in {"stale", "moved", "late"}:
        args = [
            "--workflow-live",
            HEAD if case == "stale" else git("rev-parse", "HEAD"),
            "--keep-scratch",
        ]
    if live_default or explicit:
        args = ["--keep-scratch"]
    result = subprocess.run(
        ["bash", daemon / "review-pr.sh", *args, "--app-id", "1", PR],
        env={
            "HOME": str(tmp_path),
            "PATH": path,
            "CASE": "unavailable-peer" if rejected_peer else case,
            "REQUIREMENT": requirement if duplicate else "Handle zero.",
            "MAX_FINDINGS": "2" if case == "cap" else "10",
            "LIVE_HEAD": live if historical else "",
            "PINNED_HEAD": pinned,
            "PINNED_BASE": base if historical else "",
            "PRA_CONTEXT_MAP": "serena" if sandbox else "select",
            "PRA_MCP_PYTHON": "/untrusted/override",
            "SEMGREP_CONFIG": str(tmp_path / "absent.yaml"),
            **(
                {
                    "PR_REVIEW_FROM_POLL": "1",
                    "REVIEW_HARNESS": "codex",
                    "REVIEW_MODEL": "gpt-5.6-luna",
                    "REVIEW_EFFORT": "low",
                    "RISK_CHECK_MODEL": "agy:gemini-4-neon",
                    "RISK_CHECK_EFFORT": "low",
                    "CODE_FINDER_COUNCIL_MODELS": "codex:gpt-5.6-luna,codex:gpt-5.6-terra",
                }
                if live_default or explicit
                else {}
            ),
            **({"PRA_BOUNDED_REVIEW": "selective"} if explicit else {}),
        },
        text=True,
        capture_output=True,
        timeout=45,
    )
    assert not (tmp_path / "error").exists(), result.stderr
    writes = tmp_path / "writes"
    if oversized:
        reason = {
            "large-patch": "numbered diff exceeds 16 KiB",
            "large-guidance": "repository conventions exceed the input limit",
            "large-restricted": "secret artifact is not available",
        }[case]
        assert reason in result.stderr
        if explicit or case == "large-restricted":
            assert result.returncode == 1, result.stderr
            assert not (tmp_path / "calls").exists()
            assert writes.read_text().splitlines() == ["status", "check", "neutral", "edit"]
        else:
            assert result.returncode == 0, result.stderr
            assert "standard review:" in result.stderr
            assert "code" in (tmp_path / "standard-calls").read_text().splitlines()
            assert writes.read_text().splitlines() == ["status", "check", "review", "edit", "done"]
        return
    if case in {"stale", "moved", "late"}:
        assert result.returncode == 1 and "differs from the requested SHA" in result.stderr, (
            result.stderr
        )
        if case == "stale":
            assert not writes.exists() and not (tmp_path / "calls").exists()
        else:
            assert writes.read_text().splitlines() == ["status", "check", "neutral", "edit"]
        return
    if not publish and not live_default:
        assert not writes.exists()
    if case in {"rejected-after-tool", "all-unavailable"}:
        assert result.returncode != 0 and "Bounded review incomplete" in result.stderr
        assert not (clone / ".pr-review-payload.json").exists()
        return
    if rejected_peer:
        assert "continuing without code-2" in result.stderr
        assert len((tmp_path / "calls").read_text().splitlines()) == 6
    if malformed:
        assert result.returncode != 0 and "schema-invalid" in result.stderr, result.stderr
        assert not (clone / ".pr-review-payload.json").exists()
        if live_default:
            assert writes.read_text().splitlines() == ["status", "check", "neutral", "edit"]
        return
    assert result.returncode == 0, result.stderr
    if historical:
        router_inputs = (tmp_path / "router-inputs").read_text().splitlines()
        prompts = {path.name: path.read_text() for path in tmp_path.glob("prompt-*")}
        exposed = [
            marker
            for marker in FUTURE_MARKERS
            if marker in "\n".join([*router_inputs, *prompts.values()])
        ]
        assert not exposed, f"pinned replay exposed live evidence: {exposed}"
        assert not (tmp_path / "live-evidence-reads").exists()
        assert len(router_inputs) == 2 and router_inputs[0] == router_inputs[1]
        assert "model_risky=true" in result.stderr
        assert (clone / ".pr-review-diff.txt").read_text() == archived.read_text()
        assert json.loads((clone / ".pr-review-guidance.json").read_text()) == {
            "REVIEW.md": "HISTORICAL_GUIDANCE\n"
        }
        report = json.loads((clone / ".pr-review-replay.json").read_text())
        assert report["base_sha"] == base and report["head_sha"] == pinned
        if frozen:
            assert report["mode"] == "frozen-intent"
            assert report["source"] == "synthetic archived requirement"
            assert report["omitted"] == []
            assert "intent=true" in result.stderr
            assert {"prompt-verifier-code", "prompt-verifier-security"} <= prompts.keys()
            for text in (FROZEN_CLAIM, "FROZEN_TITLE", "FROZEN_ISSUE", "coverage-percent helper"):
                assert {role for role, prompt in prompts.items() if text in prompt} == {
                    "prompt-intent",
                    "prompt-verifier-intent",
                }
        else:
            assert report["mode"] == "code-only"
            assert report["omitted"] == ["title", "body", "commits", "linked_issues"]
            assert "intent=false" in result.stderr
            assert not (tmp_path / "prompt-intent").exists()
        assert "dryrun_count=1" in result.stdout
        return
    expected_calls = {
        "risk-check gemini-4-neon low",
        "code gpt-5.6-luna low",
        "code-2 gpt-5.6-terra low",
        "security gpt-5.6-luna low",
        "intent gpt-5.6-luna low",
        "verifier-code gpt-5.6-luna low",
    }
    if duplicate:
        expected_calls.add("verifier-intent gpt-5.6-luna low")
    if case == "cap":
        expected_calls -= {"code-2 gpt-5.6-terra low", "security gpt-5.6-luna low"}
    assert set((tmp_path / "calls").read_text().splitlines()) == expected_calls
    if duplicate:
        assert "cross-role-consolidate: merged 1 duplicate(s) across 1 group(s)" in result.stderr
        verifier_code = (tmp_path / "prompt-verifier-code").read_text()
        verifier_intent = (tmp_path / "prompt-verifier-intent").read_text()
        assert requirement not in verifier_code
        assert "violates the requirement" not in verifier_code
        assert "Zero input raises" not in verifier_intent
        assert requirement in verifier_intent
        payload = json.loads((clone / ".pr-review-payload.json").read_text())
        assert payload["body"].count("Checked the divisor.") == 1
        assert "Zero input violates the rate requirement." not in payload["body"]
        assert [c["line"] for c in payload["comments"]] == ([2, 4] if case == "cap" else [2])
        assert "ZeroDivisionError" in payload["comments"][0]["body"]
        if publish:
            assert json.loads((tmp_path / "posted.json").read_text()) == payload
            assert (tmp_path / "status-body").read_text().count("`main.py:2` · open") == 1
            assert (tmp_path / "check-state").read_text().strip() == "block"
        else:
            expected_count = 2 if case == "cap" else 1
            assert f"dryrun_count={expected_count}\n" in result.stdout
            diagnostics = json.loads((clone / ".pr-review-consolidation.json").read_text())
            assert len(diagnostics["merges"]) == 1
    if publish:
        assert writes.read_text().splitlines() == ["status", "check", "review", "edit", "done"]
        assert json.loads((clone / ".pr-review-payload.json").read_text())["commit_id"] == git(
            "rev-parse", "HEAD"
        )
        return
    if duplicate:
        return
    assert "dryrun_count=1" in result.stdout
    assert json.loads((clone / ".pr-review-payload.json").read_text())["comments"][0]["line"] == 2
    assert json.loads((clone / ".pr-review-reflection.json").read_text())["verify_indices"] == [0]
    budget = json.loads((clone / ".pr-review-budget.json").read_text())
    assert not budget["incomplete"] and budget["calls"] == 1 and budget["text_bytes"] > 0
    if sandbox:
        assert "context lookup: serena," in result.stderr, result.stderr
        for role in ("code", "code-2", "verifier-code"):
            assert "client.py" in (tmp_path / f"prompt-{role}").read_text()
    assert len(list(clone.glob(".pr-review-*.usage.json"))) == 5


def test_jsts_shadow_vs_selective_verification_comparison(tmp_path):
    """Compare shadow vs selective verification end-to-end on a JS/TS diff without models."""

    def run_mode(mode: str) -> dict:
        run_dir = tmp_path / mode
        run_dir.mkdir()
        daemon = run_dir / "daemon"
        daemon.mkdir()
        for pattern in ("*.sh", "*.py", "*.sb"):
            for script in DAEMON.glob(pattern):
                shutil.copyfile(script, daemon / script.name)

        clone = run_dir / "clone"
        clone.mkdir()

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=clone, text=True).strip()

        def commit(message):
            git(
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                message,
            )

        git("init", "-q")
        git("config", "commit.gpgsign", "false")
        (clone / "src").mkdir()
        (clone / "src" / "settings.ts").write_text(
            "export const app = 'demo';\n"
            "export const mode = 'local';\n"
            "export const retries = 1;\n"
            "const feature_enabled = true;\n"
        )
        git("add", "src/settings.ts")
        commit("base")
        (clone / "src" / "settings.ts").write_text(
            "export const app = 'demo';\n"
            "export const mode = 'local';\n"
            "export const retries = 1;\n"
            "const feature_enabled = false;\n"
        )
        git("add", "src/settings.ts")
        commit("disable feature flag")
        (run_dir / "patch").write_text(
            git("show", "--format=", "HEAD", "--", "src/settings.ts") + "\n"
        )

        contradicted = {
            "path": "src/settings.ts",
            "line": 4,
            "severity": "nit",
            "type": "bug",
            "confidence": 90,
            "body": "**`feature_enabled` is set to `true`.**",
            "quote": "const feature_enabled = false;",
            "verification_gap": "The changed line was verified in the reviewed diff.",
        }
        payloads = {
            "code": {"summary": "Flag looks enabled.", "comments": [contradicted]},
            "verifier-code": {
                "summary": "No real defects.",
                "decisions": [{"index": 0, "action": "drop"}],
            },
            "empty": {"summary": "Clean.", "comments": []},
        }
        for role, data in payloads.items():
            (run_dir / role).write_text("```json\n" + json.dumps(data) + "\n```\n")

        with (daemon / "lib.sh").open("a") as lib:
            lib.write(r"""
require_commands() { :; }
workflow_codex_catalog() { printf 'gpt-5.6-luna\tlow\ngpt-5.6-terra\tlow\n'; }
require_review_harness() { :; }
require_app_key() { :; }
app_auth_init() {
  PRA_APP_ID=1 PRA_INSTALLATION_ID=1 PRA_BOT_LOGIN_GQL=test PRA_BOT_LOGIN_REST=test
}
app_auth_warm() { :; }
session_pause_active() { return 1; }
acquire_pr_lock() { echo "$HOME/lock"; }
release_pr_lock() { :; }
acquire_claude_slot() { echo 1; }
release_claude_slot() { :; }
record_usage_observation() { :; }
record_route_observation() { :; }
discover_sentinel_sha() { :; }
find_status_comment() { :; }
derive_pr_metadata() {
  local head
  head="$(git -C "$HOME/clone" rev-parse HEAD)"
  jq -cn --arg h "$head" '{
    headRefOid:$h,headRepositoryOwner:{login:"owner"},headRepository:{name:"repo"},
    baseRefOid:$h,headRefName:"work",baseRefName:"main",
    body:"## Intent\n\nDoor: two-way | one-way\n\n## Summary\n\nCloses #\n"
  }'
}
make_clone_dir() {
  if [[ "$1" == pr-review-agent ]]; then echo "$HOME/clone"
  else mkdir -p "$HOME/risk/clone"; echo "$HOME/risk/clone"; fi
}
checkout_pr_head() { :; }
run_with_app_token() {
  case "$*" in
    *"gh pr diff "*) cat "$HOME/patch" ;;
    *review_guidance.py*) : ;;
    *) echo "unexpected GitHub operation" >> "$HOME/error"; return 1 ;;
  esac
}
run_agent_agy() {
  echo "$4 $REVIEW_MODEL $REVIEW_EFFORT" >>"$HOME/calls"
  echo '{"risky":false}' >"$3"
}
run_agent_codex() {
  local step="${PRA_UI_AGENT_NAME:-$4}"
  echo "$step" >>"$HOME/calls"
  test -n "$BOUNDED_STATE" || return 1
  if [[ "$step" == verifier-code ]]; then
    echo 18400 >"$3.tokens"
    cat >"$3.usage.json" <<'JSON'
{"role":"verifier-code","harness":"codex","model":"gpt-5.6-luna","elapsed_ms":7800,"usage":[
  {"input_tokens":17900,"output_tokens":500,"cache_read_input_tokens":13500}
]}
JSON
  else
    echo 32000 >"$3.tokens"
    cat >"$3.usage.json" <<'JSON'
{"role":"code","harness":"codex","model":"gpt-5.6-luna","elapsed_ms":10500,"usage":[
  {"input_tokens":31200,"output_tokens":800,"cache_read_input_tokens":24000}
]}
JSON
  fi
  if [[ -f "$HOME/$step" ]]; then cat "$HOME/$step" >"$3"; else cat "$HOME/empty" >"$3"; fi
}
""")
        result = subprocess.run(
            ["bash", daemon / "review-pr.sh", "--workflow-test", "--app-id", "1", PR],
            env={
                "HOME": str(run_dir),
                "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
                "PRA_BOUNDED_REVIEW": mode,
                "PRA_CONTEXT_MAP": "select",
                "SEMGREP_CONFIG": str(run_dir / "absent.yaml"),
            },
            text=True,
            capture_output=True,
            timeout=45,
        )
        assert result.returncode == 0, result.stderr
        assert not (run_dir / "error").exists(), result.stderr
        return {
            "stdout": result.stdout,
            "stderr": result.stderr,
            "calls": (run_dir / "calls").read_text().splitlines(),
            "reflection": json.loads((clone / ".pr-review-reflection.json").read_text()),
            "findings": json.loads((clone / ".pr-review-findings.json").read_text()),
            "attribution": json.loads((clone / ".pr-review-cost-attribution.json").read_text()),
        }

    shadow = run_mode("shadow")
    selective = run_mode("selective")

    # Both modes skip Intent Finder on the unfilled PR template.
    for arm in (shadow, selective):
        assert (
            "intent role skipped: no actionable requirement in description or linked issues"
            in (arm["stderr"])
        )
        assert "intent" not in arm["calls"]
        assert "dryrun_count=0" in arm["stdout"]

    # Shadow runs verifier-code and records contradicted_indices=[0], kept_by_verifier=[].
    assert "verifier-code" in shadow["calls"]
    assert shadow["reflection"]["contradicted_indices"] == [0]
    assert shadow["reflection"]["kept_by_verifier"] == []

    # Selective skips verifier-code completely while keeping identical final findings.
    assert "verifier-code" not in selective["calls"]
    assert selective["reflection"]["verify_indices"] == []
    assert selective["reflection"]["contradicted_indices"] == [0]
    assert selective["findings"]["comments"] == shadow["findings"]["comments"] == []
    assert (
        selective["attribution"]["totals"]["total_tokens"]
        < shadow["attribution"]["totals"]["total_tokens"]
    )
    assert (
        shadow["attribution"]["totals"]["total_tokens"]
        - selective["attribution"]["totals"]["total_tokens"]
        == 18400
    )
