"""Tests for daemon/create-review.sh: the --dry-run payload, and the file-level
comment leg that posts outside it (ADR 0040).

Fixture is `tests/fixtures/create_review_snapshot/` and holds:
- anchored.json: 2 findings (single-line `important+bug`, range `nit+refactor`)
- file_level.json: 1 finding (`important+intent`) posted as its own file-level comment,
  and folded into the body under --dry-run, which posts nothing
- unanchored.json: 1 finding (`pre_existing+polish`) routed to ## Findings outside the diff
- summary.txt: review summary
- expected_payload.json: payload when no findings were dropped (default path)
- expected_payload_dropped_2.json: payload when 2 forbidden-combo findings were dropped

The footer is now deterministic from --app-slug (ADR 0036): the tests pass a fixed
slug, so the snapshot stores the literal body with no live-derived values to
normalize. The canonical `youshallnotmerge` slug draws a themed pool line keyed to
the fixture SHA; regenerating after a pool edit is expected.

Regenerate snapshots:

    python tests/test_create_review.py
    python tests/test_create_review.py --dropped-combo 2
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "create_review_snapshot"
DAEMON = REPO_ROOT / "daemon"


FIXTURE_HEAD_SHA = "0123456789abcdef0123456789abcdef01234567"
FIXTURE_HEAD_REPO_URL = "https://github.com/example/example"
# The canonical App slug drives the themed footer pool; snapshots pin its output.
CANONICAL_SLUG = "youshallnotmerge"


def _run_create_review(
    *extra_args: str,
    head_sha: str | None = FIXTURE_HEAD_SHA,
    head_repo_url: str | None = FIXTURE_HEAD_REPO_URL,
    app_slug: str | None = CANONICAL_SLUG,
) -> dict:
    """Returns the --dry-run review payload (the object POSTed to the reviews
    API: body + comments, plus commit_id/event when set)."""
    args = [
        "bash",
        str(DAEMON / "create-review.sh"),
        "--owner",
        "example",
        "--repo",
        "example",
        "--number",
        "999",
        "--summary-file",
        str(FIXTURE / "summary.txt"),
        "--anchored",
        str(FIXTURE / "anchored.json"),
        "--file-level",
        str(FIXTURE / "file_level.json"),
        "--unanchored",
        str(FIXTURE / "unanchored.json"),
    ]
    if head_sha is not None:
        args += ["--head-sha", head_sha]
    if head_repo_url is not None:
        args += ["--head-repo-url", head_repo_url]
    if app_slug is not None:
        args += ["--app-slug", app_slug]
    args += ["--dry-run", *extra_args]
    result = subprocess.run(args, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def test_stale_description_findings_share_one_note_instead_of_threads(tmp_path):
    findings = json.loads((FIXTURE / "anchored.json").read_text())
    for line, body in [(10, "**Hold only arms on landing.**"), (11, "**Pointer owners differ.**")]:
        findings.append(
            {
                "finder": "intent",
                "type": "intent",
                "severity": "nit",
                "description_only": True,
                "path": "changed.py",
                "line": line,
                "body": body,
            }
        )
    findings.append(
        {**findings[-1], "description_only": False, "body": "**Code violates intent.**"}
    )
    diff = tmp_path / "diff"
    diff.write_text("--- a/changed.py\n+++ b/changed.py\n@@ -10,2 +10,2 @@\n-old\n+new\n same\n")
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps({"comments": findings}))
    anchored, file_level, unanchored = [
        str(tmp_path / name) for name in ("inline.json", "file.json", "body.json")
    ]
    split = ["--anchored", anchored, "--file-level", file_level, "--unanchored", unanchored]
    subprocess.run(
        ["python3", str(DAEMON / "anchor_findings.py"), "split", str(payload), str(diff), *split],
        check=True,
        capture_output=True,
    )
    review = _run_create_review(*split)
    assert review["body"].count("## PR description corrections") == 1
    for finding in findings[-3:-1]:
        assert review["body"].count(finding["body"]) == 1
        assert all(finding["body"] not in comment["body"] for comment in review["comments"])
    assert any("Code violates intent." in comment["body"] for comment in review["comments"])


def test_dry_run_payload_matches_snapshot():
    actual = _run_create_review()
    expected = json.loads((FIXTURE / "expected_payload.json").read_text())
    assert actual == expected, (
        "create-review.sh --dry-run payload drifted from snapshot. "
        "Regenerate per the docstring if the change was intentional."
    )


def test_dry_run_payload_with_dropped_combo_matches_snapshot():
    # Locks in the ADR 0005 per-finding-failure rendering: an italic note sits
    # between the summary and `## Findings outside the diff` so the operator sees the
    # redaction in the body itself, not just in stderr.
    actual = _run_create_review("--dropped-combo", "2")
    expected = json.loads((FIXTURE / "expected_payload_dropped_2.json").read_text())
    assert actual == expected, (
        "create-review.sh --dry-run --dropped-combo 2 payload drifted from snapshot. "
        "Regenerate per the docstring if the change was intentional."
    )


def test_sentinel_present_and_matches_adr_0006_format():
    # ADR 0006 fixes the sentinel format so the dedup migration parser in
    # `daemon/poll.sh` can grep it byte-exactly. Locks the regex separately
    # from the full-payload snapshot so a format regression points at this
    # test, not at a scrolling JSON diff.
    body = _run_create_review()["body"]
    match = re.search(r"<!-- pr-review-agent:sha:([0-9a-f]{40}) -->", body)
    assert match, "ADR 0006 sentinel missing from review body"
    assert match.group(1) == FIXTURE_HEAD_SHA
    # Sentinel sits below the footer so it parses out cleanly without
    # mid-body false positives.
    footer_idx = body.index("github.com/apps/")
    assert match.start() > footer_idx


def test_sentinel_omitted_when_head_sha_unset():
    # Dry-run / debug invocations may omit --head-sha. The script should emit
    # no sentinel rather than a malformed `pr-review-agent:sha:` with an empty
    # value the parser would never accept.
    body = _run_create_review(head_sha=None)["body"]
    assert "pr-review-agent:sha:" not in body


def test_additional_finding_location_links_to_head_blob():
    # A relocated finding is unanchored to the diff, so its location code span is
    # the only pointer back to the source. It links to the file at the head
    # commit (fork-correct via --head-repo-url), matching the reply blob link.
    # The visible label stays the `path:line` code span; only the wrap is added.
    body = _run_create_review()["body"]
    # Badge-first, then the linked location after a colon (ADR 0010 §2, #132).
    expected = (
        f"- _✨ polish_ | _🟣 pre_existing_: [`src/api/auth.py:5`]"
        f"({FIXTURE_HEAD_REPO_URL}/blob/{FIXTURE_HEAD_SHA}/src/api/auth.py#L5)"
    )
    assert expected in body


def test_additional_finding_location_bare_when_head_unset():
    # Dry-run / debug invocations may omit --head-sha or --head-repo-url. The
    # location degrades to the bare code span rather than emitting a link with a
    # missing sha or repo, mirroring the sentinel's omit-when-unset rule.
    for kwargs in ({"head_sha": None}, {"head_repo_url": None}):
        body = _run_create_review(**kwargs)["body"]
        # Badge-first, bare code span (no link) after the colon (#132).
        assert "_✨ polish_ | _🟣 pre_existing_: `src/api/auth.py:5`" in body
        assert "/blob/" not in body


def test_dry_run_renders_file_level_findings_in_the_body_it_prints():
    # A dry-run posts nothing, so the payload it prints is the only surface a
    # finding has. Hiding one behind a call that never happened would make the
    # preview under-report the review (ADR 0040).
    body = _run_create_review()["body"]
    assert "src/api/session.py" in body


def test_review_submits_comment_immediately():
    # ADR 0036 decision 6: every review submits as a COMMENT in the create POST
    # itself, via the `event` field. There is no pending path and no own-vs-others
    # fork, so the event is always present.
    assert _run_create_review().get("event") == "COMMENT"


def test_canonical_slug_footer_is_a_themed_pool_line():
    # The canonical App draws a 🧙 pool line linking its profile (ADR 0036 4a).
    body = _run_create_review()["body"]
    assert f"](https://github.com/apps/{CANONICAL_SLUG})" in body
    assert "🧙 _" in body
    # No preview banner survives (deleted with the git-remote identity).
    assert "preview release" not in body


def test_other_slug_footer_is_the_plain_line():
    # A fork with any other slug gets one plain safety line, since the flavor is
    # tied to the canonical name.
    body = _run_create_review(app_slug="my-fork-app")["body"]
    assert "🤖 _Automated review by [my-fork-app](https://github.com/apps/my-fork-app)._" in body
    assert "🧙" not in body


# --- file-level comments (ADR 0040) -----------------------------------------

# The installation-token cache lib.sh reads before it tries to mint one. Seeding it
# is how a test drives a wrapped `gh` call without an App key or network; the far
# expiry keeps it fresh past any refresh margin.
TOKEN_CACHE_ENV = {"_GH_TOKEN_CACHE_2": "test-token 9999999999"}


def test_head_change_stops_before_the_first_file_comment():
    result, calls, bodies = _run_posting(extra_args=("--require-current-head",))
    assert result.returncode == 1 and "differs from the requested SHA" in result.stderr
    assert len(calls) == 1 and "--jq .head.sha" in calls[0]
    assert not bodies


def _run_posting(
    gh_fail_match: str = "",
    *,
    extra_args: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess, list[str], list[str]]:
    """Run create-review.sh for real against a stubbed `gh`, returning the process,
    one recorded argv line per gh call, and the request body of each.

    `gh_fail_match` makes every call whose argv contains it exit non-zero, which is
    how the file-level POST is failed without touching the review POST."""
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "gh_calls.log"
        bodies = Path(tmp) / "bodies"
        bodies.mkdir()
        stub = Path(tmp) / "gh"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            f'printf "%s\\n" "$*" >> "{log}"\n'
            "prev=''\n"
            'for a in "$@"; do\n'
            f'  n=$(ls "{bodies}" | wc -l)\n'
            f'  [[ "$prev" == "--input" ]] && cp "$a" "{bodies}/$(printf %03d "$n").json"\n'
            '  prev="$a"\n'
            "done\n"
            f'if [[ -n "{gh_fail_match}" && "$*" == *"{gh_fail_match}"* ]]; then\n'
            '  printf \'{"message":"Validation Failed"}\'\n'
            "  exit 1\n"
            "fi\n"
            'printf \'{"id": 7, "html_url": "https://example.test/r"}\'\n'
        )
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
        env = os.environ.copy()
        env["PATH"] = f"{tmp}:{env['PATH']}"
        env.update(TOKEN_CACHE_ENV)
        args = [
            "bash",
            str(DAEMON / "create-review.sh"),
            "--owner",
            "example",
            "--repo",
            "example",
            "--number",
            "999",
            "--summary-file",
            str(FIXTURE / "summary.txt"),
            "--anchored",
            str(FIXTURE / "anchored.json"),
            "--file-level",
            str(FIXTURE / "file_level.json"),
            "--unanchored",
            str(FIXTURE / "unanchored.json"),
            "--head-sha",
            FIXTURE_HEAD_SHA,
            "--head-repo-url",
            FIXTURE_HEAD_REPO_URL,
            "--app-slug",
            CANONICAL_SLUG,
            "--app-id",
            "1",
            "--installation-id",
            "2",
            *extra_args,
        ]
        result = subprocess.run(args, capture_output=True, text=True, env=env)
        calls = log.read_text().splitlines() if log.exists() else []
        payloads = [p.read_text() for p in sorted(bodies.iterdir())]
        return result, calls, payloads


def test_file_level_finding_posts_its_own_comment_with_subject_type_file():
    # The batched reviews endpoint takes no subject_type, so a file-level finding
    # rides its own POST /pulls/{n}/comments with commit_id and no line at all.
    result, calls, payloads = _run_posting()
    assert result.returncode == 0, result.stderr
    assert any("pulls/999/comments" in c for c in calls)
    comment = json.loads(payloads[0])
    assert comment["subject_type"] == "file"
    assert comment["path"] == "src/api/session.py"
    assert comment["commit_id"] == FIXTURE_HEAD_SHA
    assert "line" not in comment
    assert comment["body"].startswith("_🔀 intent_ | _🔴 important_")


def test_file_level_comment_posts_before_the_review():
    # The review body is rendered after the file-level leg so a failed comment can
    # fall back into it, which only works if the comment goes first.
    _, calls, _ = _run_posting()
    assert "pulls/999/comments" in calls[0]
    assert "pulls/999/reviews" in calls[1]


def test_file_level_finding_stays_out_of_the_review_body_when_its_comment_lands():
    # One source per fact: a finding that got its own thread is not also narrated
    # in the body.
    _, _, payloads = _run_posting()
    review = json.loads(payloads[-1])
    assert "src/api/session.py" not in review["body"]


def test_token_usage_posts_only_in_the_review_footer():
    usage = "Token usage: 1,200 tokens (code: 1,000 · intent: 200)"
    result, _, payloads = _run_posting(extra_args=("--token-usage", usage))
    assert result.returncode == 0, result.stderr
    file_comment, review = map(json.loads, payloads)
    assert usage not in file_comment["body"]
    assert all(usage not in comment["body"] for comment in review["comments"])
    body = review["body"]
    assert body.index("github.com/apps/") < body.index(usage)
    assert body.endswith(f"\n\n_{usage}_\n<!-- pr-review-agent:sha:{FIXTURE_HEAD_SHA} -->")


def test_token_usage_sums_verifier_batches_and_ignores_unusable_sidecars(tmp_path):
    for filename, value in {
        ".pr-review-raw-intent.txt.tokens": "125\n",
        ".pr-review-raw-risk-check.txt.tokens": "50",
        ".pr-review-edit-raw-0.txt.tokens": "150",
        ".pr-review-edit-raw-1.txt.tokens": "100",
        ".pr-review-edit-raw-2.txt.tokens": "",
        ".pr-review-raw-security.txt.tokens": "garbage",
        ".pr-review-raw.txt.tokens": "-1",
        ".pr-review-judge-0.txt.tokens": "1000",
    }.items():
        (tmp_path / filename).write_text(value)
    (tmp_path / ".pr-review-edit-raw-3.txt.tokens").symlink_to(
        tmp_path / ".pr-review-judge-0.txt.tokens"
    )

    result = subprocess.run(
        ["python3", str(DAEMON / "review_tokens.py"), str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == (
        "Token usage: 425 tokens (intent: 125 · risk-check: 50 · verifier: 250)"
    )


def test_failed_file_level_comment_falls_back_into_the_review_body():
    # A finding must never vanish because one extra request failed: it lands in the
    # body section it would have used before file-level comments existed.
    result, _, payloads = _run_posting(gh_fail_match="pulls/999/comments")
    assert result.returncode == 0, result.stderr
    review = json.loads(payloads[-1])
    assert "## Findings outside the diff" in review["body"]
    assert "src/api/session.py" in review["body"]
    assert "file_level_failed=1" in result.stderr


def test_file_level_failure_count_is_reported_for_a_clean_run():
    # review-pr.sh parses this line on every run to split the tick's findings into
    # the threaded and advisory buckets, so it must be there when nothing failed.
    result, _, _ = _run_posting()
    assert "file_level_failed=0" in result.stderr


if __name__ == "__main__":
    import sys

    extra = sys.argv[1:]
    payload = _run_create_review(*extra)
    suffix = "_dropped_2" if "--dropped-combo" in extra else ""
    out = FIXTURE / f"expected_payload{suffix}.json"
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    print(f"regenerated {out.name}")
