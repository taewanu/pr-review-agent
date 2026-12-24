"""Integration harness for daemon/poll.sh dispatch + dedup (#33).

poll.sh's per-PR loop is the wiring that decides, for every open PR, whether to
dispatch a review, whether to reply, and what `--last-sha` to scope to. None of
that was covered: the unit tests exercise `discover_sentinel_sha`, `state_*`,
and the config loader in isolation, but the branch logic gluing them together
(eligibility skips, sentinel-vs-state fallback, the ADR 0006 rc=2 skip, the
same-SHA short-circuit, state written only on success) ran only in production.

This harness runs the real poll.sh over a faithful fake daemon dir: real
poll.sh, lib.sh, and load_config.py, with stub `gh`, `review-pr.sh`, and
`reply-pr.sh`. The stubs record their invocations so each test asserts on what
poll.sh dispatched and with which arguments, plus the state files it wrote.

It also pins the contract #92 (bounded-parallel dispatch) must preserve: same
PRs dispatched, same `--last-sha`, same state writes, same skip logging.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from app_auth_fixture import BOT_LOGIN_GQL, BOT_LOGIN_REST, install_app_stubs

REPO_ROOT = Path(__file__).resolve().parent.parent
DAEMON = REPO_ROOT / "daemon"

OWNER_REPO = "example/example"
SHA_HEAD = "a" * 40
SHA_PRIOR = "b" * 40


def _pr(
    number: int,
    *,
    head: str = SHA_HEAD,
    draft: bool = False,
    author: str = "contributor",
    labels: list[str] | None = None,
) -> dict:
    return {
        "number": number,
        "headRefOid": head,
        "isDraft": draft,
        "author": {"login": author},
        "labels": [{"name": name} for name in (labels or [])],
        "url": f"https://github.com/{OWNER_REPO}/pull/{number}",
    }


def _sentinel_review(sha: str, *, login: str = BOT_LOGIN_REST) -> dict:
    body = f"summary\n\n<!-- pr-review-agent:sha:{sha} -->"
    return {
        "user": {"login": login},
        "body": body,
        "submitted_at": "2026-06-01T10:00:00Z",
        "created_at": "2026-06-01T09:55:00Z",
    }


@dataclass
class PollResult:
    review_calls: list[str]
    reply_calls: list[str]
    state: dict[int, dict]
    stderr: str
    resolved_threads: list[str]
    peak_concurrency: int = 0

    def reviewed(self, pr: int) -> bool:
        return any(f"/pull/{pr}" in call for call in self.review_calls)

    def replied(self, pr: int) -> bool:
        return any(f"/pull/{pr}" in call for call in self.reply_calls)

    def last_sha_for(self, pr: int) -> str | None:
        """The --last-sha review-pr.sh was dispatched with, or None if absent."""
        for call in self.review_calls:
            if f"/pull/{pr}" not in call:
                continue
            parts = call.split()
            if "--last-sha" in parts:
                return parts[parts.index("--last-sha") + 1]
            return ""  # dispatched without --last-sha (first review)
        return None


_STUB_GH = """#!/usr/bin/env bash
data="{data}"
args="$*"
case "$args" in
  "auth status"*) exit 0 ;;
  "repo view"*) echo '{{"viewerPermission":"WRITE"}}'; exit 0 ;;
  "pr list"*) cat "$data/pr_list.json"; exit 0 ;;
  "pr view"*)
    echo '{{"headRepositoryOwner":{{"login":"fork-owner"}},"headRepository":{{"name":"fork"}},
      "headRefName":"topic","headRefOid":"{head_sha}"}}'
    exit 0 ;;
  *"/pulls/"*"/reviews"*)
    [[ "$args" =~ /pulls/([0-9]+)/reviews ]] && n="${{BASH_REMATCH[1]}}"
    [[ -f "$data/reviews_${{n}}.FAIL" ]] && {{ echo "boom" >&2; exit 1; }}
    f="$data/reviews_${{n}}.json"; [[ -f "$f" ]] && cat "$f" || echo '[]'
    exit 0 ;;
  *"/issues/"*"/comments"*)
    echo '[]'; exit 0 ;;
  "api graphql"*resolveReviewThread*)
    thread_id="${{args##*threadId=}}"
    [[ ! -f "$data/resolve-fail-$thread_id" ]] || exit 1
    echo "$thread_id" >> "$data/resolved_threads"
    echo '{{}}'; exit 0 ;;
  "api graphql"*updatePullRequestReviewComment*)
    echo '{{}}'; exit 0 ;;
  "api graphql"*reviewThreads*)
    jq -n --slurpfile nodes "$data/threads.json" \
      '{{data:{{repository:{{pullRequest:{{reviewThreads:{{pageInfo:{{hasNextPage:false}},nodes:$nodes[0]}}}}}}}}}}'
    exit 0 ;;
  *"/pulls/"*"--jq .head.sha")
    [[ "$args" =~ /pulls/([0-9]+) ]] && n="${{BASH_REMATCH[1]}}"
    jq -r --argjson n "$n" '.[] | select(.number == $n).headRefOid' "$data/pr_list.json"
    exit 0 ;;
  *) echo "stub gh: unexpected args: $args" >&2; exit 99 ;;
esac
"""

# Logs argv, then exits 1 only when a per-PR fail marker exists, so a test can
# drive the "review failed, state untouched" branch for one specific PR.
_STUB_CHILD = """#!/usr/bin/env bash
echo "$*" >> "{log}"
url="${{@: -1}}"
[[ "$url" =~ /pull/([0-9]+) ]] && n="${{BASH_REMATCH[1]}}"
[[ -f "{faildir}/fail_${{n}}" ]] && exit 1
exit 0
"""

# Review stub: like _STUB_CHILD, but also brackets its run with start/end events
# and an optional sleep. Replaying the append-ordered events gives the true peak
# concurrency without relying on wall-clock timestamps; the sleep keeps a review
# alive long enough for the next dispatch to overlap it when the cap allows.
_STUB_REVIEW = """#!/usr/bin/env bash
echo "$*" >> "{log}"
url="${{@: -1}}"
[[ "$url" =~ /pull/([0-9]+) ]] && n="${{BASH_REMATCH[1]}}"
echo "start $n" >> "{events}"
sleep {sleep}
echo "end $n" >> "{events}"
if [[ -f "{faildir}/pause_$n" ]]; then
  source "$(dirname "$0")/lib.sh"
  session_pause_write "$(($(date +%s) + 600))" >/dev/null
  exit 1
fi
[[ -f "{faildir}/fail_${{n}}" ]] && exit 1
if [[ " $* " == *" --dry-run "* ]]; then
  repo="${{url#https://github.com/}}"
  repo="${{repo%/pull/*}}"
  sha="$(jq -r --argjson n "$n" '.[] | select(.number == $n).headRefOid' "{data}/pr_list.json")"
  exec python3 "$(dirname "$0")/save_dry_run.py" "$PR_REVIEW_STATE_DIR" \\
    "${{repo%%/*}}" "${{repo##*/}}" "$n" "$sha" "{data}/findings.json"
fi
exit 0
"""


def _executable(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def _run_poll(
    tmp_path: Path,
    prs: list[dict],
    *,
    reviews: dict[int, list[dict]] | None = None,
    reviews_fail: set[int] | None = None,
    threads: tuple[dict, ...] = (),
    initial_resolution: dict[str, bool] | None = None,
    state_seed: dict[int, str] | None = None,
    review_fail: set[int] | None = None,
    review_pause: int | None = None,
    opt_out_label: str = "no-ai-review",
    max_parallel: int = 1,
    review_sleep: float = 0,
    dry_run: bool = False,
    state_dir: Path | None = None,
    ui_feed: Path | None = None,
) -> PollResult:
    root = tmp_path / "root"
    daemon = root / "daemon"
    data = tmp_path / "ghdata"
    bindir = tmp_path / "bin"
    state_dir = state_dir or (tmp_path / "state")
    state_dir.mkdir(parents=True, exist_ok=True)
    for d in (daemon, data, bindir):
        d.mkdir(parents=True)

    # Real scripts under test; everything else around them is a stub.
    for script in (
        DAEMON / "poll.sh",
        DAEMON / "run.sh",
        DAEMON / "lib.sh",
        DAEMON / "load_config.py",
        DAEMON / "session_pause.py",
        *DAEMON.glob("lib-*.sh"),
    ):
        shutil.copy(script, daemon / script.name)
    # Resolve imports next to the real entry points as their dependencies change.
    for name in ("save_dry_run.py", "ui_events.py", "resolve_threads.py"):
        (daemon / name).symlink_to(DAEMON / name)

    (root / ".env").write_text(
        f"REPOS={OWNER_REPO}\n"
        "GITHUB_APP_ID=4361858\n"
        f"OPT_OUT_LABEL={opt_out_label}\n"
        f"MAX_PARALLEL={max_parallel}\n"
    )

    (data / "pr_list.json").write_text(json.dumps(prs))
    (data / "threads.json").write_text(json.dumps(threads))
    (data / "findings.json").write_text("[]")
    for number, payload in (reviews or {}).items():
        (data / f"reviews_{number}.json").write_text(json.dumps(payload))
    for number in reviews_fail or set():
        (data / f"reviews_{number}.FAIL").write_text("")

    for number, sha in (state_seed or {}).items():
        owner, repo = OWNER_REPO.split("/")
        body = {"last_reviewed_sha": sha, "review_id": 0, "ts_iso": "2026-06-01T00:00:00Z"}
        (state_dir / f"{owner}-{repo}-{number}.json").write_text(json.dumps(body))

    review_log = tmp_path / "review.log"
    reply_log = tmp_path / "reply.log"
    events = tmp_path / "review_events.log"
    faildir = tmp_path / "faildir"
    faildir.mkdir()
    for number in review_fail or set():
        (faildir / f"fail_{number}").write_text("")
    if review_pause is not None:
        (faildir / f"pause_{review_pause}").touch()

    _executable(bindir / "gh", _STUB_GH.format(data=data, head_sha=SHA_HEAD))
    _executable(
        daemon / "review-pr.sh",
        _STUB_REVIEW.format(
            log=review_log, events=events, sleep=review_sleep, faildir=faildir, data=data
        ),
    )
    _executable(daemon / "reply-pr.sh", _STUB_CHILD.format(log=reply_log, faildir=faildir))
    app_env = install_app_stubs(bindir)

    env = os.environ.copy()
    env["PATH"] = f"{bindir}:{env['PATH']}"
    env.update(app_env)
    env["PR_REVIEW_STATE_DIR"] = str(state_dir)
    if initial_resolution:
        notes = data / "notes.json"
        notes.write_text(
            json.dumps(
                [
                    {
                        "thread_id": thread_id,
                        "comment_id": f"comment-{thread_id}",
                        "finding_body": "Finding.",
                        "rationale": "now fixed",
                    }
                    for thread_id in initial_resolution
                ]
            )
        )
        for thread_id, success in initial_resolution.items():
            if not success:
                (data / f"resolve-fail-{thread_id}").touch()
        owner, repo = OWNER_REPO.split("/")
        initial = subprocess.run(
            [
                "python3",
                str(DAEMON / "resolve_threads.py"),
                "act",
                "--notes",
                str(notes),
                "--base-owner",
                owner,
                "--base-repo",
                repo,
                "--pr-number",
                "1",
                "--head-sha",
                prs[0]["headRefOid"],
                "--pending",
                str(state_dir / f"{owner}-{repo}-1.resolution-pending.json"),
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
        assert initial.returncode == 0, initial.stderr
        assert int(initial.stdout) == sum(initial_resolution.values())
        for marker in data.glob("resolve-fail-*"):
            marker.unlink()
        (data / "resolved_threads").unlink(missing_ok=True)
    if ui_feed is not None:
        ui_feed.touch()
        env["PRA_UI_EVENTS"] = str(ui_feed)
    command = ["bash", str(daemon / "poll.sh")]
    if dry_run:
        env["POLL_INTERVAL_SECONDS"] = "293"
        _executable(
            bindir / "sleep",
            '#!/usr/bin/env bash\n[[ "$1" != 293 ]] || exit 78\nexec /bin/sleep "$@"\n',
        )
        command = ["bash", str(daemon / "run.sh"), "--dry-run"]
    proc = subprocess.run(
        command,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == (78 if dry_run else 0), f"polling failed:\n{proc.stderr}"

    state: dict[int, dict] = {}
    owner, repo = OWNER_REPO.split("/")
    for number in (pr["number"] for pr in prs):
        path = state_dir / f"{owner}-{repo}-{number}.json"
        if path.exists():
            state[number] = json.loads(path.read_text())

    # Peak concurrency by replaying start/end in append order: a start that
    # lands before a prior end means those reviews overlapped. Order-based, so
    # no dependence on wall-clock granularity.
    peak = current = 0
    if events.exists():
        for line in events.read_text().splitlines():
            if line.startswith("start"):
                current += 1
                peak = max(peak, current)
            elif line.startswith("end"):
                current -= 1

    return PollResult(
        review_calls=review_log.read_text().splitlines() if review_log.exists() else [],
        reply_calls=reply_log.read_text().splitlines() if reply_log.exists() else [],
        state=state,
        stderr=proc.stderr,
        resolved_threads=(
            (data / "resolved_threads").read_text().splitlines()
            if (data / "resolved_threads").exists()
            else []
        ),
        peak_concurrency=peak,
    )


# --- eligibility skips -------------------------------------------------------


def test_draft_pr_is_skipped_entirely(tmp_path):
    res = _run_poll(tmp_path, [_pr(1, draft=True)])
    assert not res.reviewed(1)
    assert not res.replied(1)
    assert "skipped (draft)" in res.stderr


def test_opt_out_label_skips_the_pr(tmp_path):
    res = _run_poll(tmp_path, [_pr(1, labels=["no-ai-review"])])
    assert not res.reviewed(1)
    assert "opt-out label" in res.stderr


# --- first review / dedup ----------------------------------------------------


def test_first_review_dispatches_without_last_sha(tmp_path):
    # No sentinel, no state: a first review reads the full PR diff.
    res = _run_poll(tmp_path, [_pr(1)], reviews={1: []})
    assert res.reviewed(1)
    assert res.last_sha_for(1) == ""  # dispatched, no --last-sha
    assert res.state[1]["last_reviewed_sha"] == SHA_HEAD


def test_same_sha_sentinel_skips_review_but_still_replies(tmp_path):
    # The sentinel reports HEAD as already reviewed: no re-review, but the reply
    # path runs every cycle independent of dedup.
    res = _run_poll(tmp_path, [_pr(1, head=SHA_HEAD)], reviews={1: [_sentinel_review(SHA_HEAD)]})
    assert not res.reviewed(1)
    assert res.replied(1)
    assert "same SHA" in res.stderr


def test_advanced_sentinel_rereviews_scoped_to_prior_sha(tmp_path):
    # Sentinel reports an older SHA than HEAD: re-review, scoped to that SHA.
    res = _run_poll(tmp_path, [_pr(1, head=SHA_HEAD)], reviews={1: [_sentinel_review(SHA_PRIOR)]})
    assert res.reviewed(1)
    assert res.last_sha_for(1) == SHA_PRIOR


def test_state_fallback_same_sha_skips(tmp_path):
    # APIs return no sentinel, but the state file records HEAD as reviewed.
    res = _run_poll(tmp_path, [_pr(1, head=SHA_HEAD)], reviews={1: []}, state_seed={1: SHA_HEAD})
    assert not res.reviewed(1)
    assert "same SHA" in res.stderr


# --- discovery API failure (ADR 0006 rc=2) -----------------------------------


def test_discovery_failure_with_no_state_skips_the_pr(tmp_path):
    # rc=2 + empty state must skip, not collapse to a first review. The reply
    # path still runs (it precedes dedup).
    res = _run_poll(tmp_path, [_pr(1)], reviews_fail={1})
    assert not res.reviewed(1)
    assert res.replied(1)
    assert "discovery API down" in res.stderr
    assert 1 not in res.state


@pytest.mark.parametrize(
    ("stamp_sha", "dry_run", "expected"),
    [
        (SHA_HEAD, False, ["thread-1"]),
        (SHA_PRIOR, False, []),
        (SHA_HEAD, True, []),
    ],
)
def test_same_sha_poll_retries_current_stamps_without_review(
    tmp_path, stamp_sha, dry_run, expected
):
    body = (
        "Finding.\n\n✅ _Resolved_: now fixed\n\n"
        f"<!-- pr-review-agent:resolution-head:{stamp_sha} -->\n\n"
        "<!-- pr-review-agent:resolved -->"
    )
    thread = {
        "id": "thread-1",
        "isResolved": False,
        "comments": {"nodes": [{"body": body, "author": {"login": BOT_LOGIN_GQL}}]},
    }
    res = _run_poll(
        tmp_path,
        [_pr(1)],
        state_seed={1: SHA_HEAD},
        threads=(thread,),
        dry_run=dry_run,
        initial_resolution={"thread-1": False},
    )
    assert res.resolved_threads == expected, res.stderr
    assert not res.reviewed(1)
    assert res.state[1]["last_reviewed_sha"] == SHA_HEAD
    assert "resolution retry failed" not in res.stderr


def test_retry_failed_resolution_without_reclosing_manual_reopen(tmp_path):
    body = (
        "Finding.\n\n✅ _Resolved_: now fixed\n\n"
        f"<!-- pr-review-agent:resolution-head:{SHA_HEAD} -->\n\n"
        "<!-- pr-review-agent:resolved -->"
    )
    threads = tuple(
        {
            "id": thread_id,
            "isResolved": False,
            "comments": {"nodes": [{"body": body, "author": {"login": BOT_LOGIN_GQL}}]},
        }
        for thread_id in ("failed", "reopened")
    )
    state_dir = tmp_path / "state"
    res = _run_poll(
        tmp_path / "retry",
        [_pr(1)],
        state_dir=state_dir,
        state_seed={1: SHA_HEAD},
        threads=threads,
        initial_resolution={"failed": False, "reopened": True},
    )
    assert res.resolved_threads == ["failed"]
    assert not res.reviewed(1)
    assert list(state_dir.glob("*.resolution-pending.json")) == []
    res = _run_poll(tmp_path / "reopen", [_pr(1)], state_dir=state_dir, threads=threads)
    assert res.resolved_threads == []
    assert not res.reviewed(1)


def test_poll_discards_failed_attempts_after_head_changes(tmp_path):
    state_dir = tmp_path / "state"
    first = _run_poll(
        tmp_path / "first",
        [_pr(1)],
        state_dir=state_dir,
        state_seed={1: SHA_HEAD},
        dry_run=True,
        initial_resolution={"failed": False},
    )
    assert first.resolved_threads == []
    assert len(list(state_dir.glob("*.resolution-pending.json"))) == 1
    next_tick = _run_poll(tmp_path / "next", [_pr(1, head=SHA_PRIOR)], state_dir=state_dir)
    assert next_tick.resolved_threads == []
    assert next_tick.reviewed(1)
    assert list(state_dir.glob("*.resolution-pending.json")) == []


def test_mixed_case_pr_identity_shares_pending_state_and_lock(tmp_path):
    shell = """
set -euo pipefail
source "$1"
export PR_REVIEW_STATE_DIR="$2"
printf '%s\n' "$(resolution_pending_path owner Repo 1)" "$(resolution_pending_path Owner repo 1)"
lock="$(acquire_pr_lock Owner repo 1)"
if acquire_pr_lock owner Repo 1; then exit 1; fi
release_pr_lock "$lock"
"""
    result = subprocess.run(
        ["bash", "-c", shell, "_", str(DAEMON / "lib-state.sh"), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert (
        result.stdout.splitlines() == [str(tmp_path / "owner-repo-1.resolution-pending.json")] * 2
    )


def test_discovery_failure_falls_back_to_state(tmp_path):
    # rc=2 but a state file exists: re-review scoped to the stored SHA rather
    # than skipping.
    res = _run_poll(tmp_path, [_pr(1, head=SHA_HEAD)], reviews_fail={1}, state_seed={1: SHA_PRIOR})
    assert res.reviewed(1)
    assert res.last_sha_for(1) == SHA_PRIOR


# --- state write semantics ---------------------------------------------------


def test_failed_review_leaves_state_untouched(tmp_path):
    # A review that exits non-zero must not advance state, so the next cycle
    # retries instead of treating the PR as reviewed.
    res = _run_poll(
        tmp_path,
        [_pr(1, head=SHA_HEAD)],
        reviews={1: [_sentinel_review(SHA_PRIOR)]},
        state_seed={1: SHA_PRIOR},
        review_fail={1},
    )
    assert res.reviewed(1)  # dispatched
    assert res.state[1]["last_reviewed_sha"] == SHA_PRIOR  # but state unchanged
    assert "review failed" in res.stderr


# --- multiple PRs in one cycle -----------------------------------------------


def test_each_pr_dispatched_independently(tmp_path):
    # One cycle, three PRs in different states: first-review, same-SHA skip, and
    # an advanced-sentinel re-review. Each resolves on its own.
    res = _run_poll(
        tmp_path,
        [_pr(1, head=SHA_HEAD), _pr(2, head=SHA_HEAD), _pr(3, head=SHA_HEAD)],
        reviews={
            1: [],
            2: [_sentinel_review(SHA_HEAD)],
            3: [_sentinel_review(SHA_PRIOR)],
        },
    )
    assert res.last_sha_for(1) == ""
    assert not res.reviewed(2)
    assert res.last_sha_for(3) == SHA_PRIOR


# --- bounded-parallel dispatch (#92) -----------------------------------------


def test_default_dispatch_is_serial(tmp_path):
    # MAX_PARALLEL=1 (the default) reviews one PR at a time: no two overlap.
    res = _run_poll(
        tmp_path,
        [_pr(n) for n in (1, 2, 3)],
        reviews={1: [], 2: [], 3: []},
        review_sleep=0.4,
        max_parallel=1,
    )
    assert res.peak_concurrency == 1
    assert all(res.reviewed(n) for n in (1, 2, 3))


def test_parallel_dispatch_runs_up_to_the_cap(tmp_path):
    # MAX_PARALLEL=2 with four PRs: reviews overlap, but never more than two at
    # once. peak == 2 proves both that it parallelises and that it stays bounded.
    res = _run_poll(
        tmp_path,
        [_pr(n) for n in (1, 2, 3, 4)],
        reviews={n: [] for n in (1, 2, 3, 4)},
        review_sleep=0.4,
        max_parallel=2,
    )
    assert res.peak_concurrency == 2
    assert all(res.reviewed(n) for n in (1, 2, 3, 4))
    # Every PR's review still lands and advances its own state.
    assert all(res.state[n]["last_reviewed_sha"] == SHA_HEAD for n in (1, 2, 3, 4))


def test_poll_stops_dispatching_when_an_active_review_sets_a_pause(tmp_path):
    result = _run_poll(tmp_path, [_pr(1), _pr(2)], reviews={1: [], 2: []}, review_pause=1)
    assert result.reviewed(1)
    assert not result.reviewed(2)
    assert not result.state
    assert "session limit pause active" in result.stderr


def test_parallel_dispatch_preserves_per_pr_scoping(tmp_path):
    # The contract #33 pinned must survive parallelism: each PR keeps its own
    # --last-sha (first-review vs advanced-sentinel re-review) when dispatched
    # concurrently.
    res = _run_poll(
        tmp_path,
        [_pr(1, head=SHA_HEAD), _pr(2, head=SHA_HEAD)],
        reviews={1: [], 2: [_sentinel_review(SHA_PRIOR)]},
        review_sleep=0.3,
        max_parallel=2,
    )
    assert res.last_sha_for(1) == ""
    assert res.last_sha_for(2) == SHA_PRIOR


@pytest.mark.parametrize("review_fail", [set(), {3}])
def test_dry_run_dispatches_read_only_without_advancing_review_state(tmp_path, review_fail):
    res = _run_poll(
        tmp_path,
        [_pr(1), _pr(2), _pr(3), _pr(4, draft=True), _pr(5, labels=["no-ai-review"]), _pr(6)],
        reviews={6: [_sentinel_review(SHA_HEAD)]},
        state_seed={2: SHA_PRIOR},
        review_fail=review_fail,
        max_parallel=3,
        review_sleep=1,
        dry_run=True,
    )
    assert res.peak_concurrency == 3
    assert len(res.review_calls) == 3
    assert all("--dry-run" in call.split() for call in res.review_calls)
    assert res.last_sha_for(1) == ""
    assert res.last_sha_for(2) == SHA_PRIOR
    assert res.last_sha_for(3) == ""
    assert not res.reply_calls
    assert res.state == {
        2: {"last_reviewed_sha": SHA_PRIOR, "review_id": 0, "ts_iso": "2026-06-01T00:00:00Z"},
    }
    assert "3 reviewed" in res.stderr
    assert ("1 failed" in res.stderr) == bool(review_fail)


def test_exhausted_role_defers_only_the_failed_head_and_mode(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / f"session-pause-review-1-example+example-1-{SHA_HEAD}.epoch").write_text(
        "4102444800\n"
    )
    prs = [_pr(1), _pr(2)]
    dry = _run_poll(tmp_path / "dry", prs, state_dir=state, dry_run=True)
    assert not dry.reviewed(1) and dry.reviewed(2)
    new = _run_poll(tmp_path / "new", [_pr(1, head=SHA_PRIOR)], state_dir=state, dry_run=True)
    assert new.reviewed(1)
    live = _run_poll(tmp_path / "live", prs, state_dir=state)
    assert live.reviewed(1)


def test_live_dry_run_skips_only_published_results_for_the_same_pr_and_head(tmp_path):
    state_dir = tmp_path / "state"
    prs = [_pr(1), _pr(2)]
    prs[0]["url"] = "https://github.com/Example/Example/pull/1"
    first = _run_poll(tmp_path / "first", prs, dry_run=True, state_dir=state_dir, review_fail={2})
    assert first.reviewed(1) and first.reviewed(2)
    assert "1 failed" in first.stderr
    assert first.state == {}

    partial = state_dir / "dry-run-results" / OWNER_REPO / "2" / SHA_HEAD / ".result-partial"
    partial.mkdir(parents=True)
    (partial / ".pr-review-findings.json").write_text("[]")

    feed = tmp_path / "restarted-ui.jsonl"
    second = _run_poll(
        tmp_path / "second", prs[:1], dry_run=True, state_dir=state_dir, ui_feed=feed
    )
    assert not second.review_calls
    assert f"skipped (dry run already reviewed {SHA_HEAD[:12]}): {prs[0]['url']}" in second.stderr
    assert second.state == {}
    events = [json.loads(line) for line in feed.read_text().splitlines()]
    review_events = [event for event in events if event["review"] != "daemon"]
    assert [(e["event"], e.get("name"), e["review"], e["message"]) for e in review_events] == [
        (
            "dry-run-results",
            "skipped",
            "Example/Example#1",
            str(state_dir / "dry-run-results" / "Example/Example" / "1" / SHA_HEAD / "latest"),
        )
    ]

    prs[0]["headRefOid"] = SHA_PRIOR
    third = _run_poll(tmp_path / "third", [*prs, _pr(3)], dry_run=True, state_dir=state_dir)
    assert third.reviewed(1)
    assert third.reviewed(2) and third.reviewed(3)
    assert third.state == {}
