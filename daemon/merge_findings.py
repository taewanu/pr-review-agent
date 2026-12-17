#!/usr/bin/env python3
"""Union parallel Finder review payloads, stamp Finder type, gate, cap
(ADR 0023, #353).

Each independent Finder emits its own payload. This unions them, stamps each
finding with its Finder label so the Verifier can tell Finder types apart, and
runs the ADR 0022 confidence gate and cap once on the union. Deduplication moved
to the Verifier (#353): duplicates within one Finder type collapse there, while
findings from different Finder types are judged separately."""

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

# daemon/ is not a package and this runs by path, so add its own dir before
# importing the sibling parse/gate module (same idiom extract_json uses).
sys.path.insert(0, str(Path(__file__).resolve().parent))
import extract_json  # noqa: E402
from extract_json import ExtractError, ReviewPayload  # noqa: E402

# Its own failure category, separate from all-lenses-failed (#231). The two look
# identical from the outside (no lens produced a parseable payload) but mean
# opposite things: all-lenses-failed says the agents ran and their output would
# not parse, a pipeline defect to go debug; session-limit says the agents never
# ran at all, an external quota with a known reset. Conflating them sends the
# operator to the wrong place and, worse, leaves the daemon retrying every cycle
# against a wall it cannot pass.
SESSION_LIMIT_CATEGORY = "session-limit"

# Matched from `hit your` onward: the sentinel opens with a contraction
# (`You've`), and which apostrophe character it uses is not worth guessing.
# `usage` is accepted alongside `session` because the two are used
# interchangeably for the same quota in Claude's own wording.
_SESSION_LIMIT_RE = re.compile(r"\bhit your (?:session|usage) limit\b", re.IGNORECASE)
# Everything after `resets`, punctuation and spacing between them ignored.
_SESSION_LIMIT_RESET_RE = re.compile(r"\bresets?\b[\s·:,-]*(?P<when>\S.*)\Z", re.IGNORECASE | re.S)
# A limited lens does no work and prints one line. Anything longer is a real
# payload, so this bound is what keeps the phrase quoted inside reviewed code
# from being read as a quota hit.
_SESSION_LIMIT_MAX_CHARS = 200


def session_limit_reset(raw: str) -> str | None:
    """Return the reset time carried by a session-limit sentinel in `raw`, or
    None when `raw` is not one. An empty string when the sentinel is present but
    the reset time cannot be read, which the caller treats as "limited, reset
    unknown" and backs off a fixed interval instead of until a parsed time.

    A lens that hit the subscription limit produces this instead of a payload:

        You've hit your session limit · resets 5pm

    Both halves of the answer are load-bearing. Returning None too readily leaves
    the daemon in the retry storm this exists to end. Returning non-None too
    readily is the worse error: a genuine pipeline defect would be relabelled as
    a quota pause, and polling would stop for hours while the real defect hides.

    Two things guard against that. The phrase match starts after the contraction,
    so the apostrophe (`'` or `'`) never has to be guessed. And the whole output
    must be short: a limited lens prints one line having done no work, while a
    review payload that merely failed to parse runs to thousands of characters,
    so the bound is what stops the phrase quoted inside reviewed code or a
    finding body from reading as a quota hit.
    """
    text = raw.strip()
    if not text or len(text) > _SESSION_LIMIT_MAX_CHARS:
        return None
    if not _SESSION_LIMIT_RE.search(text):
        return None
    reset = _SESSION_LIMIT_RESET_RE.search(text)
    return reset.group("when").strip() if reset else ""


# Local time throughout: the quota message is printed by the same machine the
# daemon runs on. Matches `5pm`, `3:30 a.m.`, and 24-hour `23:15`.
_CLOCK_12H_RE = re.compile(r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?", re.IGNORECASE)
_CLOCK_24H_RE = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)")
# So the first cycle back does not race the reset itself.
_RESET_SLACK_SECONDS = 60


def session_limit_deadline(reset_text: str, now: datetime) -> int | None:
    """Resolve a sentinel's human reset time to an absolute epoch second, or None
    when it carries no readable clock time and the caller should fall back to a
    fixed backoff.

    Resolving here rather than in the shell keeps the parsing beside the sentinel
    matcher that produced the text, under the same tests. `date` differs between
    BSD and GNU on exactly the flags this needs, which is the shell's problem to
    avoid, not to work around."""
    match = _CLOCK_12H_RE.search(reset_text)
    if match:
        # A 12-hour clock has no 13th hour; reading one as 13:00 would invent a
        # deadline out of a string nobody wrote.
        if not 1 <= int(match.group(1)) <= 12:
            return None
        hour = int(match.group(1)) % 12 + (12 if match.group(3).lower() == "p" else 0)
        minute = int(match.group(2) or 0)
    elif match := _CLOCK_24H_RE.search(reset_text):
        hour, minute = int(match.group(1)), int(match.group(2))
    else:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    reset = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    # A reset time that already reads as past belongs to tomorrow: the window rolls.
    if reset <= now:
        reset += timedelta(days=1)
    return int(reset.timestamp()) + _RESET_SLACK_SECONDS


def _merge_summaries(summaries: list[str]) -> str:
    """Provisional merged summary: the first Finder's, since the Verifier
    reconciles the summary to the surviving findings downstream (ADR 0016). It
    only reaches the operator verbatim on a zero-finding review, where every
    Finder's summary is an equivalent "nothing to flag" and the choice does not
    matter."""
    return next((s for s in summaries if s.strip()), summaries[0] if summaries else "")


_SEVERITY_RANK = {"important": 0, "nit": 1, "pre_existing": 2}


def _truncate_to_cap(payload: ReviewPayload) -> int:
    """Keep the top max_findings() findings when the merged set exceeds
    the cap, instead of hard-failing the way extract_json.enforce_cap does for
    a single payload. The cap was sized for one generator; a union of up
    to 5 independently-capped lenses can legitimately exceed it even when every
    lens behaved correctly, so hard-failing here would discard every already-
    completed lens's output over a byproduct of merging, not a real defect.

    Ranks by severity (important > nit > pre_existing, the same order
    review-agent-code.md's own single-payload truncation convention uses) then
    by confidence descending. An unscored (None) finding ranks after every
    scored finding at the same severity: a demonstrated high score is a
    stronger signal for a forced truncation choice than an absent one, though
    None is still never *gated* elsewhere in the pipeline."""
    cap = extract_json.max_findings()
    if len(payload.comments) <= cap:
        return 0
    dropped = len(payload.comments) - cap
    payload.comments.sort(
        key=lambda f: (
            _SEVERITY_RANK[f.severity],
            -(f.confidence if f.confidence is not None else -1),
        )
    )
    payload.comments = payload.comments[:cap]
    print(
        f"merge-cap: truncated {dropped} finding(s) beyond {cap} post-merge",
        file=sys.stderr,
    )
    # Machine-parseable line (mirrors ExtractError's `category=` convention):
    # review-pr.sh greps this out of merge_findings.py's captured stderr and
    # passes it to apply_edits.py, which appends a count to the posted summary
    # (Anthropic's own code-review plugin does the same for its nit cap: report
    # at most N, mention the rest as a count in the summary) rather than the
    # drop happening silently past the operator's own view of the review.
    print(f"truncated_count={dropped}", file=sys.stderr)
    return dropped


def gate_candidates(payload: ReviewPayload) -> int:
    extract_json._drop_low_confidence(payload)
    return _truncate_to_cap(payload)


def merge(
    raws: list[str],
    *,
    validate_style: bool = False,
    labels: list[str] | None = None,
    session_limit_probe: str | None = None,
    require_all: bool = False,
    defer_gates: bool = False,
) -> ReviewPayload:
    """Parse each Finder payload, stamp its Finder label, union, gate, truncate.

    Deduplication is handled downstream by the Verifier (#353), which keeps one
    per duplicate within a Finder type and judges different Finder types
    separately. Each finding carries its Finder label so that boundary is
    explicit.

    Each payload is parsed independently; a Finder that fails to parse is logged
    to stderr with its label and category. At least one valid payload is
    required, or all of them when require_all is set.

    Style is off by default: the daemon runs Finders with --no-style (the voice
    gate lives behind the Verifier, ADR 0016), and the merged draft is handed to
    the Verifier, not posted directly."""
    if not raws:
        raise ExtractError("empty-stdout", "no lens payloads to merge")
    labels = labels if labels is not None else [f"lens {i}" for i in range(len(raws))]
    payloads = []
    for label, raw in zip(labels, raws, strict=True):
        try:
            payload = extract_json.parse_payload(raw, validate_style=validate_style)
        except ExtractError as exc:
            print(f"merge-skip: {label} payload failed ({exc.category}): {exc}", file=sys.stderr)
            continue
        payload.comments = [c.model_copy(update={"finder": label}) for c in payload.comments]
        payloads.append(payload)
    if not payloads:
        # Every lens limited is a quota pause, not a pipeline defect (#231). The
        # test is the sentinel on every raw, never the count of failed lenses: a
        # real defect that broke all five would otherwise be misread as a quota
        # hit and stop polling for hours. A lens that timed out writes an empty
        # raw, which is not a sentinel, so a mixed run stays all-lenses-failed.
        resets = [session_limit_reset(raw) for raw in raws]
        if all(reset is not None for reset in resets):
            raise ExtractError(
                SESSION_LIMIT_CATEGORY,
                f"all {len(raws)} lenses hit the session limit, resets {resets[0] or 'unknown'}",
            )
        # Orchestrator dispatch (#299): the roles write only their payload
        # files, so a quota hit leaves those empty and the sentinel lands in
        # the orchestrator's own transcript instead. The probe is that
        # transcript, consulted only when NO payload parsed.
        if session_limit_probe is not None:
            probe_reset = session_limit_reset(session_limit_probe)
            if probe_reset is not None:
                raise ExtractError(
                    SESSION_LIMIT_CATEGORY,
                    f"generation hit the session limit, resets {probe_reset or 'unknown'}",
                )
        raise ExtractError(
            "all-lenses-failed", f"every one of {len(raws)} lens payload(s) failed to parse"
        )
    if require_all and len(payloads) != len(raws):
        raise ExtractError(
            "partial-lenses-failed",
            f"{len(raws) - len(payloads)} of {len(raws)} lens payload(s) failed to parse",
        )
    merged = ReviewPayload(
        summary=_merge_summaries([p.summary for p in payloads]),
        comments=[c for p in payloads for c in p.comments],
    )
    if not defer_gates:
        gate_candidates(merged)
    return merged


def _label_from_path(path: str) -> str:
    """Derive the Finder type from its raw-output filename, not its council slot."""
    name = Path(path).name
    prefix, suffix = ".pr-review-raw", ".txt"
    if name.startswith(prefix) and name.endswith(suffix):
        middle = name[len(prefix) : -len(suffix)]
        label = middle.lstrip("-") or "code"
        return "code" if re.fullmatch(r"code-[0-9]+", label) else label
    return name


def main() -> int:
    """Merge the lens payload files named in argv, emit the merged JSON.

    Mirrors extract_json.main's contract: each argv entry is a file holding one
    lens's raw ```json-fenced output; the first stderr line is the parseable
    failure category for review-pr.sh's log_failure routing (ADR 0005)."""
    argv = sys.argv[1:]
    require_all = "--require-all" in argv
    defer_gates = "--defer-gates" in argv
    argv = [arg for arg in argv if arg not in ("--require-all", "--defer-gates")]
    probe_text = None
    # Consume every occurrence (last wins), mirroring parse_no_style_flag's
    # strip-all behaviour: a duplicated flag must never leak its second copy
    # into the positional payload paths.
    while "--session-limit-probe" in argv:
        i = argv.index("--session-limit-probe")
        if i + 1 >= len(argv):
            print("category=unknown", file=sys.stderr)
            print("merge_findings: --session-limit-probe requires a path", file=sys.stderr)
            return 1
        try:
            probe_text = Path(argv[i + 1]).read_text()
        except OSError:
            # A missing transcript degrades to no probe: classification falls
            # back to all-lenses-failed, never aborts the merge itself.
            probe_text = None
        argv = argv[:i] + argv[i + 2 :]
    validate_style, paths = extract_json.parse_no_style_flag(argv)
    raws = [Path(p).read_text() for p in paths]
    labels = [_label_from_path(p) for p in paths]
    try:
        merged = merge(
            raws,
            validate_style=validate_style,
            labels=labels,
            session_limit_probe=probe_text,
            require_all=require_all,
            defer_gates=defer_gates,
        )
    except ExtractError as exc:
        print(f"category={exc.category}", file=sys.stderr)
        if exc.category == SESSION_LIMIT_CATEGORY:
            # Second machine-readable line, so review-pr.sh pauses by comparing
            # two integers. Empty value means the sentinel was there but its time
            # was not readable; the caller falls back to a fixed interval.
            # The reset time lives wherever the sentinel was found: the raws
            # under per-role dispatch, the orchestrator transcript under #299.
            reset = session_limit_reset(raws[0]) if raws else None
            if reset is None and probe_text is not None:
                reset = session_limit_reset(probe_text)
            deadline = session_limit_deadline(reset or "", datetime.now())
            print(
                f"session_limit_deadline={deadline if deadline is not None else ''}",
                file=sys.stderr,
            )
        print(f"merge_findings: {exc}", file=sys.stderr)
        return 1
    print(merged.model_dump_json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
