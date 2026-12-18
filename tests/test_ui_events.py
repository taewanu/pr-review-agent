"""The optional UI feed must never change the daemon's execution contract."""

import importlib.util
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "daemon/ui_events.py"
spec = importlib.util.spec_from_file_location("ui_events", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_concurrent_events_are_complete_json_records(tmp_path):
    feed = tmp_path / "events"
    feed.touch(mode=0o600)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(lambda n: module.emit(str(feed), {"event": "agent-end", "id": n}), range(100))
        )
    events = [json.loads(line) for line in feed.read_text().splitlines()]
    assert sorted(event["id"] for event in events) == list(range(100))
    assert all(event["version"] == 1 for event in events)


def test_metrics_read_only_numeric_regular_sidecars_and_route_includes_model_risk(tmp_path):
    feed = tmp_path / "events"
    feed.touch()
    raw = tmp_path / "raw.txt"
    raw.with_suffix(".txt.tokens").write_text("123")
    raw.with_suffix(".txt.cost").write_text("NaN")
    route = {
        "pr_kind": "behaviour",
        "risky": False,
        "run_security_finder": False,
        "private_detail": "must not leave the backend",
    }
    subprocess.run(
        [
            "python3",
            str(SCRIPT),
            "agent-end",
            "--raw",
            str(raw),
            "--detail",
            json.dumps(route),
            "--risky",
            "true",
            "--security",
            "true",
        ],
        env={**os.environ, "PRA_UI_EVENTS": str(feed)},
        check=True,
    )
    event = json.loads(feed.read_text())
    assert event["tokens"] == 123
    assert "cost" not in event
    assert event["route"] == {"pr_kind": "behaviour", "risky": True, "run_security_finder": True}


def test_missing_feed_does_not_fail_a_review_and_disabled_feed_never_invokes_python(tmp_path):
    source = f'source "{ROOT / "daemon/lib-logging.sh"}"\n'
    missing = subprocess.run(
        ["bash", "-c", source + "set -e; ui_event message --message progress; echo still-running"],
        env={**os.environ, "PRA_UI_EVENTS": str(tmp_path / "missing")},
        capture_output=True,
        text=True,
    )
    assert missing.returncode == 0
    assert missing.stdout.strip() == "still-running"
    disabled = subprocess.run(
        ["bash", "-c", source + "unset PRA_UI_EVENTS; python3() { return 99; }; ui_event message"],
        capture_output=True,
        text=True,
    )
    assert disabled.returncode == 0
    assert not disabled.stderr


@pytest.mark.parametrize(
    ("code", "diagnostic", "expected"),
    [
        (
            1,
            b"\x1b[31mError: model unavailable\x1b[0m\n \nfollowing detail\n",
            "Error: model unavailable",
        ),
        (1, b"Error: api_key=fixture-credential\n", "Error: api_key=[redacted]"),
        (1, b"x" * 250 + b"\n", "x" * 199 + "…"),
        (1, b"\x00 \n", None),
        (1, None, None),
        (0, b"warning from a successful Finder\n", None),
    ],
)
def test_agent_end_reports_only_a_bounded_failure_summary(tmp_path, code, diagnostic, expected):
    feed = tmp_path / "events"
    feed.touch()
    raw = tmp_path / "raw.txt"
    if diagnostic is not None:
        raw.with_suffix(".txt.stderr").write_bytes(diagnostic)
    subprocess.run(
        ["python3", str(SCRIPT), "agent-end", "--raw", str(raw), "--code", str(code)],
        env={**os.environ, "PRA_UI_EVENTS": str(feed)},
        check=True,
    )
    assert json.loads(feed.read_text()).get("error") == expected


def test_failure_summary_does_not_follow_symlinks(tmp_path):
    target = tmp_path / "target"
    target.write_text("Error: private file")
    sidecar = tmp_path / "raw.stderr"
    sidecar.symlink_to(target)
    assert not module.stderr_summary(str(sidecar))


def test_feed_cannot_be_a_symlink(tmp_path):
    target = tmp_path / "untouched"
    target.write_text("original")
    feed = tmp_path / "events"
    feed.symlink_to(target)
    subprocess.run(
        ["python3", str(SCRIPT), "message"],
        env={**os.environ, "PRA_UI_EVENTS": str(feed)},
        check=True,
    )
    assert target.read_text() == "original"


def test_run_identity_works_without_bash4_special_variables():
    stage = (ROOT / "daemon/review-stage-init.sh").read_text()
    assignment = next(line for line in stage.splitlines() if line.startswith("_LOG_UI_RUN="))
    result = subprocess.run(
        ["bash", "-uc", f'unset BASHPID; {assignment}; printf "%s" "$_LOG_UI_RUN"'],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.isdecimal()


@pytest.mark.parametrize("clone_rc,checkout_rc", [(0, 0), (23, 0), (0, 24)])
def test_checkout_progress_wraps_real_commands_and_never_completes_failed_work(
    tmp_path, clone_rc, checkout_rc
):
    feed = tmp_path / "events"
    feed.touch()
    script = f'''set -euo pipefail
source "{ROOT / "daemon/lib-logging.sh"}"
source "{ROOT / "daemon/lib-github-pr.sh"}"
arm_git_stall_timeout() {{ :; }}
git() {{ :; }}
fetch_pr_ref() {{ return "$CLONE_RC"; }}
git_with_app_token() {{ return "$CHECKOUT_RC"; }}
checkout_pr_head "$CLONE_DIR" owner/repo 42 abc
'''
    result = subprocess.run(
        ["bash", "-c", script],
        env={
            **os.environ,
            "PRA_UI_EVENTS": str(feed),
            "CLONE_DIR": str(tmp_path),
            "CLONE_RC": str(clone_rc),
            "CHECKOUT_RC": str(checkout_rc),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == (1 if clone_rc else checkout_rc), result.stderr
    events = [(e["event"], e["name"]) for e in map(json.loads, feed.read_text().splitlines())]
    expected = [("phase-start", "clone")]
    if not clone_rc:
        expected += [("phase-end", "clone"), ("phase-start", "checkout")]
        if not checkout_rc:
            expected += [("phase-end", "checkout")]
    assert events == expected
