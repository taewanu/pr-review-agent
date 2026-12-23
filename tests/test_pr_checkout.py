"""Exercise review and reply checkout with local stand-ins for GitHub remotes."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

DAEMON = Path(__file__).resolve().parent.parent / "daemon"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    ).stdout.strip()


@pytest.fixture
def remotes(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "config", "user.name", "Test")
    _git(work, "config", "user.email", "test@example.com")
    commits = {}
    for label in ("base", "previous", "live"):
        (work / "code.txt").write_text(f"{label}\n")
        (work / ".gitattributes").write_text("code.txt filter=private-content\n")
        _git(work, "add", "code.txt", ".gitattributes")
        _git(work, "commit", "-m", label)
        commits[label] = _git(work, "rev-parse", "HEAD")

    for name in ("base", "fork"):
        _git(tmp_path, "init", "--bare", "-b", "main", f"{name}.git")
        _git(work, "push", str(tmp_path / f"{name}.git"), f"{commits['base']}:refs/heads/main")
    _git(
        work,
        "push",
        str(tmp_path / "base.git"),
        "HEAD:refs/pull/42/head",
        f"{commits['previous']}:refs/heads/previous",
    )
    _git(work, "push", str(tmp_path / "fork.git"), "HEAD:refs/heads/feature")
    return commits


@pytest.fixture
def checkout_env(tmp_path):
    daemon = tmp_path / "daemon"
    daemon.mkdir()
    for name in (
        "review-pr.sh",
        "review-stage-init.sh",
        "review-stage-checkout.sh",
        "replay_inputs.py",
        "reply-pr.sh",
        "app_git.py",
        "detect-replies.jq",
    ):
        (daemon / name).symlink_to(DAEMON / name)
    for stage in ("find", "verify", "publish"):
        (daemon / f"review-stage-{stage}.sh").touch()

    (daemon / "lib.sh").write_text(
        f'source "{DAEMON}/lib.sh"\n'
        + r"""
require_commands() { :; }
require_review_harness() { :; }
require_claude_version() { :; }
check_claude_sandbox() { :; }
make_temp_dir() { mktemp -d "$TMPDIR/$1.XXXXXX"; }
require_app_key() { :; }
app_auth_init() { PRA_APP_ID=1 PRA_INSTALLATION_ID=2 PRA_BOT_LOGIN_REST='test[bot]'; }
app_auth_warm() { :; }
_gh_token() { _GH_TOKEN_VALUE=test-token; }
gh() {
  [[ "$GH_TOKEN" == test-token ]] || return 1
  case "$1 $2" in
    'pr view') printf '%s\n' "$TEST_PR_META" ;;
    'pr diff') : ;;
    'api --paginate')
      printf '%s\n' '[{"id":1,"path":"code.txt","line":1,"user":{"login":"test[bot]"}},
        {"id":2,"in_reply_to_id":1,"body":"Thanks","user":{"login":"operator"}}]'
      ;;
    'api graphql')
      printf '%s\n' '{"data":{"repository":{"pullRequest":{"reviewThreads":{"nodes":[]}}}}}'
      ;;
    'api repos/base/repo/compare/main...'*) : ;;
    'api repos/fork/repo/compare/'*) printf '%s\n' ahead ;;
    'repo clone') git clone --depth=1 "https://github.com/$3.git" "$4" ;;
    *) return 1 ;;
  esac
}
run_agent() { printf '[]\n' >"$4"; }
python3() {
  [[ "$1" != */create_reply.py ]] || return 0
  command python3 "$@"
}
refresh_review_verdict() { :; }
"""
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    git_config = tmp_path / "gitconfig"
    for name in ("base", "fork"):
        _git(
            tmp_path,
            "config",
            "--file",
            str(git_config),
            f"url.file://{tmp_path}/{name}.git.insteadOf",
            f"https://github.com/{name}/repo.git",
        )
    return (
        daemon,
        scratch,
        {
            **os.environ,
            "GH_TOKEN": "",
            "GIT_CONFIG_GLOBAL": str(git_config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "PR_REVIEW_STATE_DIR": str(tmp_path / "state"),
            "REVIEW_HARNESS": "claude",
            "TMPDIR": str(scratch),
        },
    )


@pytest.mark.parametrize(
    ("entry", "owner", "mode"),
    [
        ("review", "fork", "live"),
        ("reply", "fork", "live"),
        ("review", "fork", "smudge"),
        ("reply", "fork", "smudge"),
        ("review", "base", "live"),
        ("reply", "base", "live"),
        ("review", "base", "pinned"),
        ("review", "base", "pinned-custom-diff"),
        ("review", "fork", "incremental"),
        ("review", "fork", "stale"),
        ("reply", "fork", "stale"),
    ],
)
def test_pr_checkout(checkout_env, remotes, entry, owner, mode):
    daemon, scratch, env = checkout_env
    feed = scratch / "ui-events"
    feed.touch(mode=0o600)
    if entry == "review":
        env = {**env, "PRA_UI_EVENTS": str(feed)}
    if mode == "smudge":
        git_config = env["GIT_CONFIG_GLOBAL"]
        _git(scratch, "config", "--file", git_config, "filter.private-content.required", "true")
        _git(
            scratch,
            "config",
            "--file",
            git_config,
            "filter.private-content.smudge",
            r"printf 'protocol=https\nhost=github.com\n\n' | "
            "GIT_TERMINAL_PROMPT=0 git credential fill | grep -qx password=test-token && cat",
        )
    meta = {
        "headRepositoryOwner": {"login": owner},
        "headRepository": {"name": "repo"},
        "headRefName": "feature",
        "headRefOid": remotes["previous" if mode == "stale" else "live"],
        "baseRefName": "main",
    }
    args = ["--keep-scratch", "--app-id", "1"]
    if mode == "pinned-custom-diff":
        git_config = env["GIT_CONFIG_GLOBAL"]
        _git(scratch, "config", "--file", git_config, "diff.noprefix", "true")
        _git(scratch, "config", "--file", git_config, "color.diff", "always")
    if mode.startswith("pinned"):
        args += ["--at-sha", remotes["previous"], "--base-sha", remotes["base"]]
    elif entry == "review":
        args += ["--dry-run"]
        if mode == "incremental":
            args += ["--last-sha", remotes["previous"]]
    result = subprocess.run(
        ["bash", str(daemon / f"{entry}-pr.sh"), *args, "https://github.com/base/repo/pull/42"],
        capture_output=True,
        text=True,
        env={**env, "TEST_PR_META": json.dumps(meta)},
        timeout=15,
    )
    clones = list(scratch.glob("*/clone"))
    assert len(clones) == 1, result.stderr
    (clone,) = clones
    if mode == "stale":
        assert result.returncode != 0
        assert _git(clone, "rev-parse", "FETCH_HEAD") == remotes["live"]
        assert not (clone / "code.txt").exists()
        if entry == "review":
            phases = [json.loads(line) for line in feed.read_text().splitlines()]
            assert any(e["event"] == "phase-start" and e.get("name") == "checkout" for e in phases)
            assert not any(
                e["event"] == "phase-end" and e.get("name") == "checkout" for e in phases
            )
        return

    assert result.returncode == 0, result.stderr
    if entry == "review":
        phases = [
            (e["event"], e.get("name")) for e in map(json.loads, feed.read_text().splitlines())
        ]
        assert [(event, name) for event, name in phases if name in {"clone", "checkout"}] == [
            ("phase-start", "clone"),
            ("phase-end", "clone"),
            ("phase-start", "checkout"),
            ("phase-end", "checkout"),
        ]
    expected = "previous" if mode.startswith("pinned") else "live"
    assert _git(clone, "rev-parse", "HEAD") == remotes[expected]
    assert _git(clone, "rev-parse", "--is-shallow-repository") == "true"
    assert (clone / "code.txt").read_text() == f"{expected}\n"
    if mode.startswith("pinned"):
        diff = (clone / ".pr-review-diff.txt").read_text()
        assert "-base\n+previous\n" in diff
        assert diff.startswith("diff --git a/code.txt b/code.txt\n")
        assert "\n--- a/code.txt\n+++ b/code.txt\n" in diff
        result = subprocess.run(
            ["git", "-C", clone, "cat-file", "-e", remotes["live"]], capture_output=True
        )
        assert result.returncode != 0
    if mode == "incremental":
        diff = (clone / ".pr-review-diff.txt").read_text()
        assert "-previous\n+live\n" in diff


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("valid", None),
        ("missing", "Historical replay incomplete:"),
        ("wrong-repo", "snapshot repository, PR or head does not match"),
        ("wrong-pr", "snapshot repository, PR or head does not match"),
        ("wrong-head", "snapshot repository, PR or head does not match"),
        ("bad-source", "snapshot source must identify the archived evidence"),
        ("missing-head", "pinned head unavailable"),
        ("missing-base", "cannot diff the pinned commits"),
        ("descendant-base", "cannot diff the pinned commits"),
    ],
)
def test_frozen_replay_fails_closed_on_incompatible_inputs(checkout_env, remotes, case, error):
    daemon, scratch, env = checkout_env
    unknown_commit = "f" * 40
    snapshot = scratch / "snapshot.json"
    head = unknown_commit if case == "missing-head" else remotes["previous"]
    base = unknown_commit if case == "missing-base" else remotes["base"]
    if case == "descendant-base":
        base = remotes["live"]
    if case != "missing":
        snapshot.write_text(
            json.dumps(
                {
                    "version": 1,
                    "repo": "other/repo" if case == "wrong-repo" else "base/repo",
                    "pr": 7 if case == "wrong-pr" else 42,
                    "head_sha": remotes["live"] if case == "wrong-head" else head,
                    "base_sha": base,
                    "source": "" if case == "bad-source" else "operator archive",
                    "title": "Historical title",
                    "body": "Historical requirement.",
                    "linked_issues": [],
                }
            )
        )
    result = subprocess.run(
        [
            "bash",
            daemon / "review-pr.sh",
            "--app-id",
            "1",
            "--at-sha",
            head,
            "--replay-snapshot",
            snapshot,
            "https://github.com/base/repo/pull/42",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    if error:
        assert result.returncode != 0 and error in result.stderr, result.stderr
        assert "dryrun_findings=" not in result.stdout
    else:
        assert result.returncode == 0, result.stderr
        (clone,) = scratch.glob("*/clone")
        assert _git(clone, "rev-parse", "--is-shallow-repository") == "false"
        assert "-base\n+previous\n" in (clone / ".pr-review-diff.txt").read_text()
        result = subprocess.run(
            ["git", "-C", clone, "cat-file", "-e", remotes["live"]], capture_output=True
        )
        assert result.returncode != 0
