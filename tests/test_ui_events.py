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
    stage = (ROOT / "daemon/review-stage-checkout.sh").read_text()
    commands = stage.split("ui_event phase-start --name clone", 1)[1]
    commands = (
        "ui_event phase-start --name clone"
        + commands.split("ui_event phase-start --name diff", 1)[0]
    )
    script = f'''set -euo pipefail
source "{ROOT / "daemon/lib-logging.sh"}"
make_clone_dir() {{ printf '%s' "$CLONE_DIR"; }}
log_info() {{ :; }}
arm_git_stall_timeout() {{ :; }}
clear_reserved_names() {{ :; }}
run_with_app_token() {{ return "$CLONE_RC"; }}
git() {{ if [[ "$1" == checkout ]]; then return "$CHECKOUT_RC"; fi; }}
KEEP_SCRATCH=1
PRA_APP_ID=app
PRA_INSTALLATION_ID=installation
HEAD_REPO=owner/repo
PR_NUMBER=42
AT_SHA=""
HEAD_OID=abc
{commands}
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
    assert result.returncode == (clone_rc or checkout_rc), result.stderr
    events = [(e["event"], e["name"]) for e in map(json.loads, feed.read_text().splitlines())]
    expected = [("phase-start", "clone")]
    if not clone_rc:
        expected += [("phase-end", "clone"), ("phase-start", "checkout")]
        if not checkout_rc:
            expected += [("phase-end", "checkout")]
    assert events == expected
