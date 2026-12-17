"""Review account failures stop routing before payload parsing."""

from __future__ import annotations

import errno
import json
import os
import pty
import shutil
import subprocess
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parents[1] / "daemon"
CLAUDE_BILLING = (
    "Claude Code can't use your Claude subscription, usually because a payment is past due"
)


@pytest.mark.parametrize(
    ("harness", "suffix", "data", "reason"),
    [
        ("claude", "", CLAUDE_BILLING, "Claude subscription"),
        ("claude", ".stderr", "Invalid API key · Please run /login", "claude auth login"),
        (
            "codex",
            ".events",
            json.dumps(
                {
                    "type": "turn.failed",
                    "error": {"message": "unexpected status 401 Unauthorized"},
                }
            ),
            "codex login",
        ),
        (
            "agy",
            ".events",
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "status": "ERROR",
                        "error": "Request had invalid authentication credentials.",
                    },
                }
            ),
            "agy to sign in",
        ),
        (
            "codex",
            ".events",
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "unexpected status 401 Unauthorized"},
                }
            ),
            "",
        ),
    ],
)
def test_run_agent_classifies_account_failures_not_agent_prose(
    tmp_path, harness, suffix, data, reason
):
    raw = tmp_path / "raw"
    shell = """
set -euo pipefail
source "$1/lib.sh"
REVIEW_CHECK_ACCOUNT=1 REVIEW_HARNESS=$2
fail() { printf '%s\n' "$TEXT" >"$3$SUFFIX"; return 1; }
run_agent_claude() { fail "$@"; }
run_agent_codex() { fail "$@"; }
run_agent_agy() { fail "$@"; }
TEXT=$5 SUFFIX=$4
run_agent read-only 1 prompt "$3" code
"""
    result = subprocess.run(
        ["bash", "-c", shell, "_", str(DAEMON), harness, str(raw), suffix, data],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 1, result.stderr
    account = raw.with_suffix(".account")
    if reason:
        assert reason in account.read_text()
    else:
        assert not account.exists()


def test_fix_check_account_failure_stamps_already_verified_fixes(tmp_path):
    init = (DAEMON / "review-stage-init.sh").read_text()
    resolution = init[init.index("resolution()") :]
    shell = (
        r"""
set -euo pipefail
SCRIPT_DIR=$1 SCRATCH=$2
source "$SCRIPT_DIR/lib.sh"
BASE_OWNER=owner BASE_REPO=repo PR_NUMBER=1 PR_URL=url
PRA_BOT_LOGIN_GQL=bot PRA_APP_ID=1 PRA_INSTALLATION_ID=2
HEAD_REPO_OWNER=owner HEAD_REPO_NAME=repo HEAD_OID=sha
STATUS_DONE=1 diff_scoped=0 DIFF_FILE=diff
fetch_open_review_threads() { echo '[]'; }
acquire_claude_slot() { :; }
release_claude_slot() { :; }
run_with_app_token() { shift 2; "$@"; }
run_agent() {
  case "$4" in
    *-0.txt) echo verdict >"$4" ;;
    *-1.txt) echo 'Codex CLI could not authenticate.' >"$4.account"; return 1 ;;
    *) touch "$SCRATCH/unexpected-fix-check"; return 1 ;;
  esac
}
python3() {
  case "$2" in
    select-retry) echo '[]' ;;
    select) echo '[{"thread_id":"first"},{"thread_id":"second"},{"thread_id":"third"}]' ;;
    parse-verdict) echo '{"fixed":true,"rationale":"Verified"}' ;;
    act) cp "$4" "$SCRATCH/published.json" ;;
  esac
}
"""
        + resolution
        + "\nresolution\n"
    )
    result = subprocess.run(
        ["bash", "-c", shell, "_", str(DAEMON), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert "Codex CLI could not authenticate." in result.stderr
    published = json.loads((tmp_path / "published.json").read_text())
    assert [finding["thread_id"] for finding in published] == ["first"]
    assert not (tmp_path / "unexpected-fix-check").exists()


@pytest.mark.parametrize(
    ("phase", "terminal", "poll"),
    [
        ("risk", False, False),
        ("finder", False, False),
        ("risk", True, True),
        ("risk", True, False),
    ],
)
def test_review_account_failure_routes_to_manual_setup_only_on_terminal(
    tmp_path, phase, terminal, poll
):
    daemon = tmp_path / "daemon"
    daemon.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    entry = daemon / "review-pr.sh"
    shutil.copyfile(DAEMON / entry.name, entry)
    (daemon / "lib.sh").write_text(f'source "{DAEMON}/lib.sh"\n')
    init = (DAEMON / "review-stage-init.sh").read_text()
    cleanup = init[init.index("on_exit()") : init.index("# Parse the")]
    (daemon / "review-stage-init.sh").write_text(
        cleanup
        + """
conclude_check_incomplete() { :; }
flip_status_failed() { :; }
cleanup() { echo cleaned; }
"""
    )
    (daemon / "review-stage-checkout.sh").write_text(
        """
trap 'on_exit $?' EXIT
if [[ -f "$SCRIPT_DIR/../configured" ]]; then
  printf 'review with new settings: %s\n' "$*"
  exit 0
fi
"""
    )
    find = (DAEMON / "review-stage-find.sh").read_text()
    risk = find[find.index("model_risky=skipped") : find.index('log_info "pre-review router')]
    roles = find[find.index("review_rc=0") : find.index("# Preserve only accounting sidecars")]
    (daemon / "review-stage-find.sh").write_text(
        """
REVIEW_HARNESS=claude REVIEW_MODEL=model
SCRATCH=$SCRIPT_DIR CODE_DIR=$SCRIPT_DIR
NUMBERED_FILE=$0 DIFF_FILE=$0
REVIEW_AGENT_TIMEOUT=1
run_agent_claude() { printf '%s\n' "$TEST_BILLING" >"$3"; return 1; }
run_risk_check() {
  run_agent read-only 1 prompt "$2/.pr-review-raw-risk-check.txt" risk-check
}
run_role_agents() { run_agent read-only 1 prompt "$SCRIPT_DIR/finder.txt" code; }
role_args=(code)
LENS_RAW_FILES=("$SCRIPT_DIR/finder.txt")
PR_KIND=mixed PR_RISKY=false
if [[ "$TEST_PHASE" == risk ]]; then
"""
        + risk
        + "\nelse\n"
        + roles
        + "\nfi\n"
    )
    (daemon / "review-stage-verify.sh").write_text("echo 'unexpected merge_findings'\n")
    (bin_dir / "setup-model.sh").write_text(
        'echo "setup wizard"; echo configured >"$(dirname "$0")/../configured"\n'
    )
    env = {
        **os.environ,
        "PR_REVIEW_FROM_POLL": "1" if poll else "0",
        "PR_REVIEW_MODEL_RETRY": "0",
        "TEST_BILLING": CLAUDE_BILLING,
        "TEST_PHASE": phase,
    }
    command = ["bash", str(entry), "--dry-run", "https://github.com/owner/repo/pull/1"]
    if terminal:
        master, slave = pty.openpty()
        try:
            os.write(master, b"y\n")
            result = subprocess.run(
                command, stdin=slave, stdout=slave, stderr=slave, env=env, timeout=5
            )
            os.close(slave)
            slave = -1
            chunks = []
            while True:
                try:
                    chunk = os.read(master, 4096)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    break
                if not chunk:
                    break
                chunks.append(chunk)
            output = b"".join(chunks).decode()
        finally:
            os.close(master)
            if slave >= 0:
                os.close(slave)
    else:
        result = subprocess.run(
            command, input="y\n", capture_output=True, text=True, env=env, timeout=5
        )
        output = result.stderr + result.stdout
    assert output.count("Claude Code cannot use your Claude subscription") == 1, output
    assert "bash bin/setup-model.sh" in output
    assert "unexpected merge_findings" not in output
    assert "continuing without its signal" not in output
    if terminal and not poll:
        assert result.returncode == 0, output
        assert output.index("cleaned") < output.index("setup wizard")
        assert "review with new settings: --dry-run https://github.com/owner/repo/pull/1" in output
    else:
        assert result.returncode == 1, output
        assert "Pick another review model" not in output
        assert not (tmp_path / "configured").exists()
