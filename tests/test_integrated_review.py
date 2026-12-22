"""Exercise the opt-in integrated workflow without provider or GitHub access."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

DAEMON = Path(__file__).parents[1] / "daemon"
PR = "https://github.com/owner/repo/pull/1"
HEAD = "a" * 40


def _preset(tmp_path: Path, flag: str, *, poll: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "bash",
            "-c",
            r"""
set -euo pipefail
SCRIPT_DIR="$1"
source "$SCRIPT_DIR/lib.sh"
require_commands() { :; }
require_review_harness() { :; }
resolve_review_harness() { printf '%s' "${REVIEW_HARNESS:-missing}"; }
resolve_review_model() { printf '%s' "${REVIEW_MODEL:-missing}"; }
resolve_review_fallbacks() { :; }
require_app_key() {
  printf '%s|%s|%s|%s|%s|%s|%s|%s\n' "$DRY_RUN" "$PRA_BOUNDED_REVIEW" "$REVIEW_HARNESS" \
    "$REVIEW_MODEL" "$REVIEW_EFFORT" "$RISK_CHECK_MODEL" "$CODE_FINDER_COUNCIL_MODELS" \
    "$SECURITY_FINDER_MODEL"
  exit 0
}
if [[ "$2" == --workflow-live ]]; then
  set -- "$2" "$4" "$3"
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


@pytest.mark.parametrize("case", ["dry", "malformed", "live", "stale", "moved", "late"])
def test_full_workflow_renders_only_complete_reviews(tmp_path, case):
    malformed = case == "malformed"
    daemon = tmp_path / "daemon"
    daemon.mkdir()
    for pattern in ("*.sh", "*.py", "*.sb"):
        for script in DAEMON.glob(pattern):
            shutil.copyfile(script, daemon / script.name)
    sandbox = os.environ.get("PRA_TEST_SERENA_SANDBOX") == "1"
    path = os.environ["PATH"]
    if sandbox:
        tools = Path(".local/share/pr-review-agent/serena")
        path = str(Path.home() / tools / "venv/bin") + os.pathsep + path
        (tmp_path / tools).parent.mkdir(parents=True)
        (tmp_path / tools).symlink_to(Path.home() / tools)
    else:
        # The ordinary CI job has no MCP SDK. Only replace the import probe.
        (daemon / "review_mcp.py").write_text("import sys\nassert sys.argv[1:] == ['--help']\n")
    clone = tmp_path / "clone"
    clone.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=clone, text=True).strip()

    git("init", "-q")
    git("config", "commit.gpgsign", "false")
    (clone / "main.py").write_text("def rate(n):\n    return 1 / n\n")
    (clone / "client.py").write_text("import main\nmain.rate(0)\n")
    git("add", "main.py", "client.py")
    git(
        "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "add rate"
    )
    (tmp_path / "patch").write_text(git("show", "--format=", "HEAD", "--", "main.py") + "\n")
    finding = {
        "path": "main.py",
        "line": 2,
        "severity": "important",
        "type": "bug",
        "confidence": 100,
        "body": "**Zero input raises.** rate(0) divides by zero.",
        "quote": "return 1 / n",
        "verification_gap": "Checked the division.",
    }
    findings = [finding, {"line": "bad"}] if malformed else [finding]
    decision = {
        "index": 0,
        "action": "keep",
        "changed_path": {
            "path": "main.py",
            "side": "new",
            "line": 2,
            "reason": "Zero reaches the division.",
        },
    }
    for role, data in {
        "code": {"comments": findings},
        "empty": {"comments": []},
        "verifier-code": {"decisions": [decision]},
    }.items():
        payload = json.dumps(dict(summary="Checked the divisor.", **data))
        (tmp_path / role).write_text("```json\n" + payload + "\n```\n")

    with (daemon / "lib.sh").open("a") as lib:
        lib.write(r"""
require_commands() { :; }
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
edit_status_comment() { echo edit >> "$HOME/writes"; }
start_check_run() { echo check >> "$HOME/writes"; echo 8; }
complete_check_run() { echo "$4" >> "$HOME/writes"; }
conclude_review_check() { echo done >> "$HOME/writes"; }
fetch_open_review_threads() { return 1; }
derive_pr_metadata() {
  local head
  head="$(git -C "$HOME/clone" rev-parse HEAD)"
  if [[ "$CASE" == moved && -f "$HOME/calls" ]]; then head=changed; fi
  jq -cn --arg h "$head" \
    '{headRefOid:$h,headRepositoryOwner:{login:"owner"},headRepository:{name:"repo"},
      baseRefOid:$h,headRefName:"work",baseRefName:"main",body:"Handle zero."}'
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
    *"gh api repos/owner/repo/pulls/1 --jq .head.sha")
      if [[ "$CASE" == late ]]; then echo changed; else git -C "$HOME/clone" rev-parse HEAD; fi ;;
    *"--method POST repos/owner/repo/pulls/1/reviews"*)
      echo review >> "$HOME/writes"; echo '{"id":2}' ;;
    *) echo "unexpected GitHub operation" >> "$HOME/error"; return 1 ;;
  esac
}
run_agent_agy() {
  echo "$4 $REVIEW_MODEL $REVIEW_EFFORT" >>"$HOME/calls"
  echo '{"risky":true}' >"$3"
}
run_agent_codex() {
  local step="${PRA_UI_AGENT_NAME:-$4}"
  echo "$step $REVIEW_MODEL $REVIEW_EFFORT" >>"$HOME/calls"
  test -n "$BOUNDED_STATE" || return 1
  if [[ "$step" == code ]]; then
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
  if [[ "$CASE" == dry && ("$step" == code* || "$step" == verifier-code) ]]; then
    cp "$2" "$HOME/prompt-$step"
  fi
  echo 5 >"$3.tokens"
  echo '{}' >"$3.usage.json"
  case "$step" in
    code|verifier-code) cat "$HOME/$step" >"$3" ;;
    *) cat "$HOME/empty" >"$3" ;;
  esac
}
""")
    args = ["--workflow-test"]
    if case in {"live", "stale", "moved", "late"}:
        args = [
            "--workflow-live",
            HEAD if case == "stale" else git("rev-parse", "HEAD"),
            "--keep-scratch",
        ]
    result = subprocess.run(
        ["bash", daemon / "review-pr.sh", *args, "--app-id", "1", PR],
        env={
            "HOME": str(tmp_path),
            "PATH": path,
            "CASE": case,
            "PRA_CONTEXT_MAP": "serena" if sandbox else "select",
            "PRA_MCP_PYTHON": "/untrusted/override",
            "SEMGREP_CONFIG": str(tmp_path / "absent.yaml"),
        },
        text=True,
        capture_output=True,
        timeout=45,
    )
    assert not (tmp_path / "error").exists(), result.stderr
    writes = tmp_path / "writes"
    if case in {"stale", "moved", "late"}:
        assert result.returncode == 1 and "differs from the requested SHA" in result.stderr, (
            result.stderr
        )
        if case == "stale":
            assert not writes.exists() and not (tmp_path / "calls").exists()
        else:
            assert writes.read_text().splitlines() == ["status", "check", "neutral", "edit"]
        return
    if case != "live":
        assert not writes.exists()
    if malformed:
        assert result.returncode != 0 and "schema-invalid" in result.stderr, result.stderr
        assert not (clone / ".pr-review-payload.json").exists()
        return
    assert result.returncode == 0, result.stderr
    assert set((tmp_path / "calls").read_text().splitlines()) == {
        "risk-check gemini-4-neon low",
        "code gpt-5.6-luna low",
        "code-2 gpt-5.6-terra low",
        "security gpt-5.6-luna low",
        "intent gpt-5.6-luna low",
        "verifier-code gpt-5.6-luna low",
    }
    if case == "live":
        assert writes.read_text().splitlines() == ["status", "check", "review", "edit", "done"]
        assert json.loads((clone / ".pr-review-payload.json").read_text())["commit_id"] == git(
            "rev-parse", "HEAD"
        )
        return
    assert "dryrun_count=1" in result.stdout
    assert json.loads((clone / ".pr-review-payload.json").read_text())["comments"][0]["line"] == 2
    assert json.loads((clone / ".pr-review-reflection.json").read_text())["verify_indices"] == [0]
    budget = json.loads((clone / ".pr-review-budget.json").read_text())
    assert not budget["incomplete"] and budget["calls"] == 1 and budget["text_bytes"] > 0
    if sandbox:
        assert "context lookup: serena," in result.stderr, result.stderr
        for role in ("code", "code-2"):
            assert "client.py" in (tmp_path / f"prompt-{role}").read_text()
    assert "client.py" not in (tmp_path / "prompt-verifier-code").read_text()
    assert len(list(clone.glob(".pr-review-*.usage.json"))) == 5
