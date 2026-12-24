#!/usr/bin/env python3
"""Commit-driven thread resolution: select, judge, then stamp the Finding and resolve.

Originated as note-and-resolve (#125, ADR 0017); the resolution model is now an
in-place stamp on the Finding's own comment (ADR 0019, #159).

The review path runs this on each new HEAD SHA to find prior Findings a commit
may have fixed without any Operator reply, stamp the Finding's comment resolved,
and resolve the thread. Safe-biased throughout: any uncertainty leaves the thread
open, since a wrongly-closed live Finding is the dangerous failure and a
wrongly-left-open fixed one is recoverable by a hand click (ADR 0017).

Pure selection/format entry points (unit-tested without gh):

  select_candidates: open, daemon-owned threads, not yet carrying a resolution
    stamp, that a commit may have fixed. A thread whose Finding line this increment's
    diff touched is always judged; up to `untouched_cap` threads whose line it did
    not touch are judged too, since a fix can land away from the flagged line (#172,
    e.g. a missing test added in a new file). The line tested is the thread's
    `originalLine` (its coordinate in the commit the Finding was posted against),
    matched against the OLD side of `git diff LAST_SHA..HEAD`. GitHub's GraphQL
    `line` is null exactly when a thread goes outdated, which is precisely when its
    code changed (the case we must catch), so `line` is unusable here and
    `originalLine` is the only surviving coordinate. An open, un-stamped Finding's
    code is untouched since it was posted (a prior increment would have judged it
    otherwise), so `originalLine` stays a valid old-side coordinate across ticks.

  select_retry_threads: open, daemon-owned threads with a stamp from the reviewed
    head. Older and unversioned stamps require a fresh judgment.

  parse_verdict: the Fix-check agent's {fixed, rationale}. Parse or schema
    failures are marked invalid and leave the thread and its comment unchanged.

  degrade_rationale: the rationale a stamp will carry, voice-cleaned. A positive fix
    verdict resolves regardless of wording (#168), so an off-voice rationale is degraded
    to a clean stand-in, never dropped; the resolve is gated on the judgment alone.

The `act` subcommand stamps each resolved Finding's comment in place via
resolution.update_review_comment and resolves both the freshly-stamped and the
retry threads. The stamp is a silent edit (no notification): the trace is kept, the
notification dropped as redundant with the Operator's own pre-merge review (ADR 0019).
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path

# daemon/ is not a package and this script is run by path, so add its own dir to
# the import path before importing the shared resolution toolkit, the blob-link
# helper, and the voice rules.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import resolution  # noqa: E402
import voice  # noqa: E402
from diff_paths import parse_diff_path  # noqa: E402
from json_fence import last_json_fence_body  # noqa: E402
from links import build_blob_link  # noqa: E402
from resolution import RESOLUTION_SENTINEL, build_stamp  # noqa: E402

# Old-side range of a hunk: `@@ -<start>,<count> +... @@`. Count defaults to 1
# when omitted; a count of 0 is a pure insertion with no old-side lines.
HUNK_OLD_RE = re.compile(r"^@@ -(?P<start>\d+)(?:,(?P<count>\d+))? \+\d+(?:,\d+)? @@")


@dataclass
class IncrementDiff:
    """Old-side hunk ranges of an increment diff, keyed by file path.

    Distinct from anchor_findings.Diff, which parses the NEW side to anchor fresh
    Findings; here a Finding from a prior review is matched against the OLD side
    to ask whether this increment touched the line it was posted on.
    """

    ranges: dict[str, list[tuple[int, int]]] = field(default_factory=dict)

    @classmethod
    def parse(cls, text: str) -> "IncrementDiff":
        d = cls()
        old_path: str | None = None
        paths: list[str] = []
        seen_hunk = False
        for line in text.splitlines():
            if line.startswith("diff --git "):
                old_path = None
                paths = []
                seen_hunk = False
                continue
            # Use the unambiguous single-path headers and guard against in-hunk lines
            # that resemble them.
            if not seen_hunk and line.startswith("--- "):
                old_path = parse_diff_path(line, "a/")
                continue
            if not seen_hunk and line.startswith("+++ "):
                new_path = parse_diff_path(line, "b/")
                # Register under both names so a thread anchored to either (a
                # rename) still matches; they coincide otherwise.
                paths = list(dict.fromkeys(p for p in (old_path, new_path) if p is not None))
                for p in paths:
                    d.ranges.setdefault(p, [])
                continue
            if not paths:
                continue
            m = HUNK_OLD_RE.match(line)
            if m:
                seen_hunk = True
                start = int(m.group("start"))
                count = int(m.group("count")) if m.group("count") else 1
                if count == 0:
                    continue
                for p in paths:
                    d.ranges[p].append((start, start + count - 1))
        return d

    def touched(self, path: str, line: int, start_line: int | None = None) -> bool:
        """Whether [start_line or line .. line] overlaps an old-side hunk for path."""
        if path not in self.ranges or line <= 0:
            return False
        lo = start_line if (start_line and start_line > 0) else line
        hi = line
        if lo > hi:
            lo, hi = hi, lo
        return any(s <= hi and lo <= e for s, e in self.ranges[path])


STAMP_HEAD_PREFIX = "<!-- pr-review-agent:resolution-head:"
LEGACY_STAMP_HEAD = re.compile(
    r" in_ \[`[0-9a-f]{7}:L\d+(?:-L\d+)?`\]"
    r"\(https://github\.com/[^/\s]+/[^/\s]+/blob/([0-9a-f]{40})/"
)


def _split_resolution_stamp(body: str) -> tuple[str, str | None, str]:
    front, sentinel, tail = body.rpartition(f"\n\n{RESOLUTION_SENTINEL}")
    finding, sep, stamp = front.rpartition("\n\n✅ _Resolved")
    if not (sentinel and sep and stamp.startswith(("_: ", " in_ "))):
        return body, None, ""

    head_marker = stamp.rsplit("\n\n", 1)[-1]
    if head_marker.startswith(STAMP_HEAD_PREFIX):
        match = re.fullmatch(rf"{re.escape(STAMP_HEAD_PREFIX)}([0-9a-f]{{40}}) -->", head_marker)
    else:
        match = LEGACY_STAMP_HEAD.match(stamp)
    return finding, match[1] if match else None, tail


def select_candidates(
    threads: list[dict],
    diff: IncrementDiff,
    operator: str,
    all_open: bool = False,
    untouched_cap: int = 0,
    touched_cap: int = 10,
    *,
    head_sha: str = "",
) -> list[dict]:
    """Open, daemon-owned threads of prior Findings the new HEAD might have fixed.

    Every candidate is open (not resolved on GitHub), bot-owned (root comment
    authored by the bot's own login, so a human's manual comment never qualifies,
    ADR 0036), and not already stamped for the reviewed head.

    Among those, a Finding is `touched` when its `original_line` (creation-side
    coordinate) falls inside an old-side hunk of this increment's diff. A file-level
    Finding has no line to test and is therefore never touched. Touched
    threads are judged first — the increment changed the exact line the Finding
    sits on, the strongest "maybe fixed" signal — up to `touched_cap` of them
    (#197): each candidate is one serial judge-fix `claude -p` call, so an
    uncapped touched list let a re-review of a large backlog blow through the
    per-PR time budget that never sized it in.

    `untouched` threads are the #172 broadening: a fix can land away from the
    flagged line (a missing test added in a new file, a guard added elsewhere), so
    the touched test alone misses a whole class. We judge up to `untouched_cap` of
    them, the cost guard bounding the extra fix-check calls per tick.

    `all_open` lifts both caps and judges every open thread. The review path sets
    it on a force-push or rebase, where the increment diff can't be computed and
    the touched/untouched split is meaningless (ADR 0017 §1's "full PR diff"
    scope).
    """
    touched: list[dict] = []
    untouched: list[dict] = []
    for t in threads:
        if t.get("is_resolved"):
            continue
        if t.get("root_author") != operator:
            continue
        comment_body = t.get("root_body") or ""
        body, stamp_head, tail = _split_resolution_stamp(comment_body)
        if stamp_head and stamp_head == head_sha:
            continue
        path = t.get("path") or ""
        line = t.get("original_line")
        if not isinstance(line, int):
            line = None
        start_line = t.get("original_start_line")
        if not isinstance(start_line, int):
            start_line = None
        entry = {
            "thread_id": t["thread_id"],
            "comment_id": t.get("root_comment_id"),
            "path": path,
            "line": line,
            # HEAD-remapped coordinate for the stamp's blob link, kept distinct from
            # `line` (the creation-side coordinate the touched test above uses). Null
            # when the thread is outdated, which head_link_range turns into no anchor.
            "head_line": t.get("head_line"),
            "head_start_line": t.get("head_start_line"),
            "finding_body": body + tail,
        }
        if body != comment_body:
            entry["comment_body"] = comment_body
        if line is not None and diff.touched(path, line, start_line):
            touched.append(entry)
        else:
            untouched.append(entry)

    effective_touched_cap = len(touched) if all_open else touched_cap
    chosen_touched = touched[:effective_touched_cap]

    effective_cap = len(untouched) if all_open else untouched_cap
    # Judge file-touched threads first: a fix landing elsewhere in the Finding's
    # own file is likelier than one in a file this increment never opened. Then
    # truncate to the cost budget.
    chosen_untouched: list[dict] = sorted(untouched, key=lambda e: e["path"] not in diff.ranges)[
        :effective_cap
    ]

    dropped_touched = len(touched) - len(chosen_touched)
    dropped = len(untouched) - len(chosen_untouched)
    if dropped_touched > 0 or dropped > 0:
        print(
            f"resolution candidates: {len(chosen_touched)} touched + "
            f"{len(chosen_untouched)} untouched judged, "
            f"{dropped_touched} touched capped (touched_cap={touched_cap}), "
            f"{dropped} untouched capped (untouched_cap={untouched_cap})",
            file=sys.stderr,
        )
    return chosen_touched + chosen_untouched


def select_retry_threads(
    threads: list[dict], operator: str, head_sha: str, pending: set[str]
) -> list[dict]:
    """Retry failed attempts only while the owned thread is open and its stamp is current."""
    retry: list[dict] = []
    for t in threads:
        if t.get("is_resolved") or t["thread_id"] not in pending:
            continue
        if t.get("root_author") != operator:
            continue
        _, stamp_head, _ = _split_resolution_stamp(t.get("root_body") or "")
        if not stamp_head or stamp_head != head_sha:
            continue
        retry.append({"thread_id": t["thread_id"]})
    return retry


def _read_pending(path: Path, head_sha: str) -> set[str]:
    try:
        state = json.loads(path.read_text())
    except FileNotFoundError:
        return set()
    if state["head_sha"] != head_sha:
        return set()
    return set(state["thread_ids"])


def _write_pending(path: Path, head_sha: str, thread_ids: set[str]) -> None:
    if not thread_ids:
        path.unlink(missing_ok=True)
        return
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as stream:
            tmp = Path(stream.name)
            json.dump({"head_sha": head_sha, "thread_ids": sorted(thread_ids)}, stream)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def parse_verdict(raw: str) -> dict:
    """Parse a Fix-check verdict, flagging malformed output as invalid.

    Same last-```json-fence convention as the review and reply agents. Safe-biased
    (ADR 0017): any parse failure or missing/invalid field returns fixed=False, so
    a malformed judgment leaves the thread open rather than resolving it.
    """
    body = last_json_fence_body(raw)
    if body is None:
        return {"fixed": False, "invalid": True, "rationale": "no json fence in fix-check output"}
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        return {"fixed": False, "invalid": True, "rationale": f"verdict parse failed: {exc}"}
    fixed = data.get("fixed") if isinstance(data, dict) else None
    rationale = data.get("rationale") if isinstance(data, dict) else None
    if not isinstance(fixed, bool) or not isinstance(rationale, str) or not rationale.strip():
        return {
            "fixed": False,
            "invalid": True,
            "rationale": "verdict missing 'fixed' bool or 'rationale' text",
        }
    return {"fixed": fixed, "rationale": rationale.strip()}


FALLBACK_RATIONALE = "fix verified against the updated code"


def _rationale_violations(rationale: str) -> list[str]:
    """Voice violations of a one-line fix rationale: the same gate the stamp's visible
    text must pass (forbidden opener, em dash, task ref, bullet count). Empty after
    the caller's strip counts as a violation, since an empty rationale leaves the stamp
    lead with a dangling colon."""
    if not rationale:
        return ["empty rationale"]
    return voice.check_artifact(voice.RESOLUTION_STAMP, rationale, label="resolution stamp")


def degrade_rationale(rationale: str) -> tuple[str, str | None]:
    """Return a voice-clean rationale for the stamp, plus a notice of what changed.

    A positive fix verdict must resolve regardless of the stamp's wording (#168), so a
    rationale that trips the voice gate is rewritten rather than dropped. Returns
    (rationale_to_use, notice): `notice` is None when the input was already clean (the
    agent's words are kept verbatim), else a one-line description of the rewrite for the
    foreground trace. `_rationale_violations` is the gate; FALLBACK_RATIONALE the clean
    stand-in."""
    rationale = rationale.strip()
    violations = _rationale_violations(rationale)
    if not violations:
        return rationale, None
    return FALLBACK_RATIONALE, f"rationale rewritten to fallback ({'; '.join(violations)})"


def head_link_range(
    head_line: int | None, head_start_line: int | None
) -> tuple[int | None, int | None]:
    """The (line, end_line) to feed build_blob_link for a resolution stamp's HEAD blob
    link, from a thread's HEAD-remapped coordinate.

    `head_line`/`head_start_line` are GitHub's `line`/`startLine` at HEAD (lib.sh):
    where the Finding's anchored code now lives after the increment. The stamp link
    must use this, not the creation-side `original_line`, or it anchors a HEAD blob on
    a coordinate a fix has since shifted and lands on unrelated code (the bug this
    fixes: `original_line` 413 was a flagged line at creation but a bare `}` once the
    fix inserted lines above it). GitHub nulls `head_line` exactly when a thread is
    outdated and it can no longer map the Finding to HEAD; there is then no honest HEAD
    line to point at, so the link must drop its anchor: a None line makes
    build_blob_link return None, and build_stamp then renders "✅ _Resolved_" with no link.

    Return (line, end_line) for build_blob_link(..., line, end_line): a (start, end)
    range when the Finding spans multiple lines, a single line otherwise, and
    (None, None) when there is no HEAD coordinate. build_blob_link already collapses
    end == start to a single `#L`, so an equal pair needs no special case."""
    if head_line is None:
        return None, None
    if head_start_line is not None and head_start_line != head_line:
        return head_start_line, head_line
    return head_line, None


def _vet_notes(
    notes: list[dict], head_owner: str, head_repo: str, head_sha: str
) -> tuple[list[dict], list[str]]:
    """Prepare resolution stamp edits, returning (postable, degraded).

    A still-open verdict only clears a stale stamp. A positive fix verdict must resolve,
    so the stamp's wording can never block it. A rationale that trips the voice gate is
    degraded (degrade_rationale) to a clean stand-in rather than dropped. `postable`
    carries the edit target per note (`thread_id`, `comment_id` the Finding's root
    comment node id, `body` its current body to append below, and the built `stamp`);
    `degraded` is a log line per note whose rationale was rewritten. The gate runs on the
    agent's rationale (not the whole stamp), so the fixed lead and the sentinel never
    trip it."""
    postable: list[dict] = []
    degraded: list[str] = []
    for n in notes:
        tid = n["thread_id"]
        body = n.get("comment_body") or n.get("finding_body") or ""
        if n.get("fixed") is False:
            finding, stamp_head, _ = _split_resolution_stamp(body)
            if finding != body and stamp_head != head_sha:
                postable.append(
                    {
                        "thread_id": tid,
                        "comment_id": n.get("comment_id"),
                        "body": body,
                        "stamp": None,
                    }
                )
            continue
        rationale, notice = degrade_rationale(n.get("rationale") or "")
        if notice:
            degraded.append(f"resolution stamp {tid}: {notice}")
        link_line, link_end = head_link_range(n.get("head_line"), n.get("head_start_line"))
        link = build_blob_link(head_owner, head_repo, head_sha, n.get("path"), link_line, link_end)
        stamp = build_stamp(rationale, link)
        if re.fullmatch(r"[0-9a-f]{40}", head_sha):
            stamp = stamp.removesuffix(RESOLUTION_SENTINEL) + (
                f"{STAMP_HEAD_PREFIX}{head_sha} -->\n\n{RESOLUTION_SENTINEL}"
            )
        postable.append(
            {
                "thread_id": tid,
                "comment_id": n.get("comment_id"),
                "body": body,
                "stamp": stamp,
            }
        )
    return postable, degraded


class _HeadStatus(Enum):
    CURRENT = auto()
    CHANGED = auto()
    UNREADABLE = auto()


def _check_head(base_pr: str, expected_sha: str) -> _HeadStatus:
    try:
        proc = subprocess.run(
            ["gh", "api", base_pr, "--jq", ".head.sha"],
            input="",
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        print("resolution stopped: could not read PR head", file=sys.stderr)
        return _HeadStatus.UNREADABLE

    head = proc.stdout.strip()
    if proc.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", head):
        print("resolution stopped: could not read PR head", file=sys.stderr)
        return _HeadStatus.UNREADABLE
    if head != expected_sha:
        print("resolution stopped: PR head changed", file=sys.stderr)
        return _HeadStatus.CHANGED
    return _HeadStatus.CURRENT


def post_and_resolve(
    notes: list[dict],
    retry: list[dict],
    *,
    base_pr: str,
    head_owner: str,
    head_repo: str,
    head_sha: str,
    pending_path: Path | None = None,
) -> dict:
    """Stamp each resolved Finding's comment in place, then resolve its thread plus
    every retry thread (#159, ADR 0019).

    Stamp-then-resolve order and best-effort throughout (ADR 0017 §4): the stamp is
    the audit trace and must land first, so a thread is only resolved after its
    comment edit succeeds. A current stamp skips the edit; a stale one is replaced.
    An update failure leaves the thread open for a later tick. Resolve is idempotent, so
    a retry thread re-resolves harmlessly. No batched review here, unlike the reply
    path: the stamp is a silent in-place edit, not a notifying comment (ADR 0019)."""
    postable, degraded = _vet_notes(notes, head_owner, head_repo, head_sha)
    for line in degraded:
        print(f"resolution-stamp degraded: {line}", file=sys.stderr)

    stamped_threads = []
    cleared_threads = []
    resolved_threads = []
    retried_threads = []
    pending = _read_pending(pending_path, head_sha) if pending_path is not None else set()

    def remember_pending(tid: str) -> None:
        if pending_path is not None and tid not in pending:
            pending.add(tid)
            _write_pending(pending_path, head_sha, pending)

    def check_head() -> _HeadStatus:
        status = _check_head(base_pr, head_sha)
        if status is _HeadStatus.CHANGED and pending_path is not None and pending:
            pending.clear()
            _write_pending(pending_path, head_sha, pending)
        return status

    def resolve_if_current(tid: str) -> bool:
        status = check_head()
        if status is _HeadStatus.UNREADABLE:
            remember_pending(tid)
        if status is not _HeadStatus.CURRENT:
            return False
        # A successful retry must not survive a crash as permission to close a reopened thread.
        if pending_path is not None and tid in pending:
            pending.remove(tid)
            _write_pending(pending_path, head_sha, pending)
        rrc, rerr = resolution.resolve_thread(tid)
        if rrc == 0:
            resolved_threads.append(tid)
        else:
            remember_pending(tid)
            print(f"resolveReviewThread failed for thread {tid}: {rerr.strip()}", file=sys.stderr)
        return True

    for note in postable:
        tid = note["thread_id"]
        if not note["comment_id"]:
            # No edit target (a degraded fetch returned no root comment id): leave
            # open rather than fire a doomed null-id mutation, same as a missing tid.
            print(f"no comment id for thread {tid}; skipping stamp", file=sys.stderr)
            continue
        finding, stamp_head, tail = _split_resolution_stamp(note["body"])
        if stamp_head != head_sha:
            stamp = note["stamp"]
            new_body = finding + tail if stamp is None else f"{finding}\n\n{stamp}{tail}"
            if check_head() is not _HeadStatus.CURRENT:
                break
            urc, uerr = resolution.update_review_comment(note["comment_id"], new_body)
            if urc != 0:
                print(
                    f"comment stamp update failed for thread {tid}: {uerr.strip()}", file=sys.stderr
                )
                continue
        if note["stamp"] is None:
            cleared_threads.append(tid)
            continue
        stamped_threads.append(tid)
        if not resolve_if_current(tid):
            break
    else:
        for item in retry:
            tid = item["thread_id"]
            if not resolve_if_current(tid):
                break
            retried_threads.append(tid)

    return {
        "stamped": stamped_threads,
        "cleared": cleared_threads,
        "resolved": resolved_threads,
        "retried": retried_threads,
        "degraded": len(degraded),
    }


def _cmd_select(args: argparse.Namespace) -> int:
    threads = json.loads(args.threads.read_text())
    diff = IncrementDiff.parse(args.diff.read_text())
    candidates = select_candidates(
        threads,
        diff,
        args.operator,
        head_sha=args.head_sha,
        all_open=args.all_open,
        untouched_cap=args.untouched_cap,
        touched_cap=args.touched_cap,
    )
    print(json.dumps(candidates, ensure_ascii=False))
    return 0


def _cmd_select_retry(args: argparse.Namespace) -> int:
    threads = json.loads(args.threads.read_text())
    pending = _read_pending(args.pending, args.head_sha)
    retry = select_retry_threads(threads, args.operator, args.head_sha, pending)
    remaining = {item["thread_id"] for item in retry}
    if remaining != pending:
        _write_pending(args.pending, args.head_sha, remaining)
    print(json.dumps(retry, ensure_ascii=False))
    return 0


def _cmd_act(args: argparse.Namespace) -> int:
    notes = json.loads(args.notes.read_text()) if args.notes else []
    retry = json.loads(args.retry.read_text()) if args.retry else []

    if args.dry_run:
        postable, degraded = _vet_notes(notes, args.head_owner, args.head_repo, args.head_sha)
        stamped = [p for p in postable if p["stamp"] is not None]
        plan = {
            "would_stamp": [{"thread_id": p["thread_id"], "stamp": p["stamp"]} for p in stamped],
            "would_resolve": [p["thread_id"] for p in stamped] + [r["thread_id"] for r in retry],
            "degraded": degraded,
        }
        cleared = [p["thread_id"] for p in postable if p["stamp"] is None]
        if cleared:
            plan["would_clear"] = cleared
        print(json.dumps(plan, ensure_ascii=False))
        return 0

    result = post_and_resolve(
        notes,
        retry,
        base_pr=f"repos/{args.base_owner}/{args.base_repo}/pulls/{args.pr_number}",
        head_owner=args.head_owner,
        head_repo=args.head_repo,
        head_sha=args.head_sha,
        pending_path=args.pending,
    )
    print(
        f"resolution: {len(result['stamped'])} stamped, {len(result['resolved'])} resolved "
        f"({len(result['retried'])} retried), {len(result['cleared'])} cleared, "
        f"{result['degraded']} degraded",
        file=sys.stderr,
    )
    print(len(result["resolved"]))
    return 0


def _cmd_parse_verdict(args: argparse.Namespace) -> int:
    verdict = parse_verdict(args.raw.read_text())
    print(json.dumps(verdict, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_select = sub.add_parser("select", help="emit candidate threads as JSON")
    p_select.add_argument("--threads", type=Path, required=True, help="open-threads JSON array")
    p_select.add_argument(
        "--diff", type=Path, required=True, help="increment diff (LAST_SHA..HEAD)"
    )
    p_select.add_argument("--operator", required=True, help="daemon's gh login")
    p_select.add_argument("--head-sha", required=True, help="reviewed PR head SHA")
    p_select.add_argument(
        "--all-open",
        action="store_true",
        help="take every open daemon thread, skipping the diff filter (force-push/rebase)",
    )
    p_select.add_argument(
        "--untouched-cap",
        type=int,
        default=0,
        help="max untouched threads to also judge per tick (#172 broadening; 0 = touched only)",
    )
    p_select.add_argument(
        "--touched-cap",
        type=int,
        default=10,
        help="max touched threads to judge per tick (#197; each is one serial judge-fix call)",
    )
    p_select.set_defaults(func=_cmd_select)

    p_retry = sub.add_parser("select-retry", help="emit open threads stamped for the reviewed head")
    p_retry.add_argument("--threads", type=Path, required=True, help="open-threads JSON array")
    p_retry.add_argument("--operator", required=True, help="daemon's gh login")
    p_retry.add_argument("--head-sha", required=True, help="reviewed PR head SHA")
    p_retry.add_argument(
        "--pending", type=Path, required=True, help="PR's pending resolution state"
    )
    p_retry.set_defaults(func=_cmd_select_retry)

    p_act = sub.add_parser("act", help="update resolution stamps and resolve fixed threads")
    p_act.add_argument(
        "--notes",
        type=Path,
        help="JSON array of {thread_id, comment_id, finding_body, path, line, "
        "head_line, head_start_line, rationale}; optional comment_body preserves "
        "an existing stamp, and fixed=false clears a stale stamp without resolving the thread",
    )
    p_act.add_argument("--retry", type=Path, help="JSON array of {thread_id} to resolve only")
    p_act.add_argument("--pending", type=Path, help="PR's pending resolution state")
    p_act.add_argument("--head-owner", default="", help="head repo owner for the blob link")
    p_act.add_argument("--head-repo", default="", help="head repo name for the blob link")
    p_act.add_argument("--head-sha", default="", help="expected PR head SHA and stamp link target")
    p_act.add_argument("--base-owner", help="base PR repository owner")
    p_act.add_argument("--base-repo", help="base PR repository name")
    p_act.add_argument("--pr-number", type=int, help="PR number in the base repository")
    p_act.add_argument(
        "--dry-run", action="store_true", help="print the stamps and resolves, call no gh"
    )
    p_act.set_defaults(func=_cmd_act)

    p_verdict = sub.add_parser("parse-verdict", help="emit {fixed, rationale} from agent output")
    p_verdict.add_argument("raw", type=Path, help="Fix-check agent stdout capture")
    p_verdict.set_defaults(func=_cmd_parse_verdict)

    args = parser.parse_args()
    if args.func is _cmd_act and not args.dry_run:
        if not (args.base_owner and args.base_repo and args.pr_number and args.pr_number > 0):
            p_act.error(
                "live resolution requires --base-owner, --base-repo, and a positive --pr-number"
            )
        if not re.fullmatch(r"[0-9a-f]{40}", args.head_sha):
            p_act.error("live resolution requires a full --head-sha")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
