"""Tests for review-pr.sh's --dry-run reporting contract (emit_dryrun_contract, #209 A1a).

emit_dryrun_contract lives in lib.sh, not inline in review-pr.sh, so this test can
source it and assert the emitted fields (ADR 0026). The contract itself (the
dryrun_*= fields and why) is documented at the emitter in lib.sh.

The no-post guards themselves (skipping the status comment, review object, and
resolution when DRY_RUN=1) are exercised by a manual dry-run smoke against a real
PR, not this unit test: driving the full script needs gh/claude and a clone.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "daemon" / "lib.sh"

# Generic scratch path standing in for the run-scoped global the caller sets.
PATHS = {
    "PAYLOAD_FILE": "/scratch/.pr-review-payload.json",
    "FINDINGS_FILE": "/scratch/.pr-review-findings.json",
}


def _emit(count: int) -> subprocess.CompletedProcess:
    """Source lib.sh, set the payload-path globals, run emit_dryrun_contract."""
    setup = "; ".join(f"{k}={v}" for k, v in PATHS.items())
    return subprocess.run(
        ["bash", "-c", f"source {LIB}; {setup}; emit_dryrun_contract {count}"],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"]},
    )


def _parse(stdout: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in stdout.splitlines() if "=" in line)


def test_emits_findings_and_rendered_payload_paths():
    result = _emit(3)
    assert result.returncode == 0, result.stderr
    assert set(_parse(result.stdout)) == {
        "dryrun_findings",
        "dryrun_payload",
        "dryrun_preview",
        "dryrun_count",
    }


def test_payload_is_the_caller_global_verbatim():
    kv = _parse(_emit(3).stdout)
    assert kv["dryrun_payload"] == PATHS["PAYLOAD_FILE"]
    assert kv["dryrun_preview"] == PATHS["PAYLOAD_FILE"]
    assert kv["dryrun_findings"] == PATHS["FINDINGS_FILE"]


def test_count_is_reported_verbatim():
    assert _parse(_emit(7).stdout)["dryrun_count"] == "7"


def test_zero_count_is_a_first_class_result():
    # A dry-run that finds nothing must still report a zero count (a recall miss
    # the harness records), not stay silent and read as an errored run.
    assert _parse(_emit(0).stdout) == {
        "dryrun_count": "0",
        "dryrun_findings": PATHS["FINDINGS_FILE"],
    }


def test_contract_is_stdout_only():
    # The harness parses stdout; the contract must not leak onto stderr.
    result = _emit(2)
    assert "dryrun_" not in result.stderr


@pytest.mark.parametrize("from_poll", [False, True])
@pytest.mark.parametrize("exit_code", [0, 1])
def test_only_manual_dry_runs_keep_the_checkout(tmp_path, from_poll, exit_code):
    checkout = tmp_path / "checkout" / "clone"
    checkout.mkdir(parents=True)
    result = subprocess.run(
        [
            "bash",
            "-c",
            """
set -euo pipefail
SCRIPT_DIR="$1"
checkout="$2"
export PR_REVIEW_FROM_POLL="$3"
exit_code="$4"
source "$SCRIPT_DIR/lib.sh"
require_commands() { :; }
require_review_harness() { :; }
require_app_key() { :; }
set -- --dry-run https://github.com/owner/repo/pull/1
source "$SCRIPT_DIR/review-stage-init.sh"
[[ $DRY_RUN -eq 1 ]]
SCRATCH="$checkout"
trap 'on_exit $?' EXIT
exit "$exit_code"
""",
            "bash",
            LIB.parent,
            checkout,
            str(int(from_poll)),
            str(exit_code),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == exit_code, result.stderr
    assert checkout.parent.exists() is not from_poll


def test_live_result_replaces_same_sha_only_after_all_files_are_saved(tmp_path):
    findings = tmp_path / "findings"
    payload = tmp_path / "payload"
    command = [
        "python3",
        str(LIB.with_name("save_dry_run.py")),
        str(tmp_path / "state with spaces"),
        "owner",
        "repo",
        "9",
        "a" * 40,
        str(findings),
    ]
    findings.write_text('{"comments":[1]}')
    payload.write_text('{"body":"original"}')
    original = subprocess.run([*command, str(payload)], check=True, capture_output=True, text=True)
    latest = Path(original.stdout.strip())
    original_dir = latest.resolve()
    findings.write_text('{"comments":[2]}')
    payload.unlink()
    failing = subprocess.run([*command, str(payload)], capture_output=True, text=True)
    assert failing.returncode == 1
    assert latest.resolve() == original_dir
    assert (latest / ".pr-review-findings.json").read_text() == '{"comments":[1]}'
    assert (latest / ".pr-review-payload.json").read_text() == '{"body":"original"}'
    findings.write_text('{"comments":[]}')
    rerun = subprocess.run(command, check=True, capture_output=True, text=True)
    assert Path(rerun.stdout.strip()) == latest
    assert (latest / ".pr-review-findings.json").read_text() == '{"comments":[]}'
    assert not (latest / ".pr-review-payload.json").exists()
    assert not original_dir.exists()
    assert list(latest.parent.glob(".result-*")) == [latest.resolve()]


@pytest.mark.parametrize("umask,legacy", [(0o000, False), (0o022, True), (0o777, False)])
def test_live_result_paths_are_private(tmp_path, umask, legacy):
    state = tmp_path / "state"
    state.mkdir()
    state.chmod(0o755)
    sha = "a" * 40
    directories = [state / "dry-run-results"]
    for part in ("owner", "repo", "9", sha):
        directories.append(directories[-1] / part)
    if legacy:
        for directory in directories:
            directory.mkdir()
            directory.chmod(0o755)
    source = tmp_path / "artifact.json"
    source.write_text("{}")

    result = subprocess.run(
        [
            "python3",
            str(LIB.with_name("save_dry_run.py")),
            str(state),
            "owner",
            "repo",
            "9",
            sha,
            str(source),
            str(source),
        ],
        umask=umask,
        check=True,
        capture_output=True,
        text=True,
    )
    latest = Path(result.stdout.strip())
    assert latest == directories[-1] / "latest"
    assert state.stat().st_mode & 0o777 == 0o755
    for directory in [*directories, latest.resolve()]:
        assert directory.stat().st_mode & 0o777 == 0o700
    for name in (".pr-review-findings.json", ".pr-review-payload.json"):
        assert (latest / name).stat().st_mode & 0o777 == 0o600


def test_dry_run_skips_missing_empty_or_unsafe_stderr(tmp_path):
    empty = tmp_path / ".pr-review-raw.txt.stderr"
    empty.touch()
    target = tmp_path / "other-file.stderr"
    target.write_text("not a Finder diagnostic")
    link = tmp_path / ".pr-review-raw-intent.txt.stderr"
    link.symlink_to(target)
    missing = tmp_path / ".pr-review-raw-security.txt.stderr"
    result = subprocess.run(
        [
            "python3",
            str(LIB.with_name("save_dry_run.py")),
            str(tmp_path / "state"),
            "owner",
            "repo",
            "9",
            "a" * 40,
            "--failed-run",
            *(
                arg
                for path in (empty, target, link, missing)
                for arg in ("--failed-stderr", str(path))
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert not result.stdout
    assert not list((tmp_path / "state").rglob("latest-failed"))
    assert not list((tmp_path / "state").rglob(".result-*"))
