# Review evaluation

Labeled PRs used to measure whether a review config still catches real bugs
(recall, `fixtures.jsonl`), how often it flags clean code (false positives,
`precision_fixtures.jsonl`), and at what token cost, before a cost-cutting change
ships. "Measure, do not guess" (the CodeRabbit eval-harness
discipline); one fixture passing once is not confidence, so the corpus grows to a
handful of independent cases.

The fixture harness runs outside CI because each case drives a real `claude -p` review and costs tokens. The
harness (A1c) is invoked manually against this manifest.

## Replay review tools offline

Use the replay command to check what a fixed set of queries returns from two local commits.
It runs without a provider or GitHub and leaves the live review workflow unchanged.
Pass full commit IDs for the two endpoints. For a PR, use the merge base and the reviewed head.

```sh
mise exec -- python3 eval/replay_review_tools.py \
  --base "$(git rev-parse HEAD^)" --head "$(git rev-parse HEAD)" <<'REQUESTS'
{"tool":"file_find","query":"context_map.py"}
{"tool":"file_read","path":"daemon/context_map.py","start":1,"end":15}
{"tool":"code_search","query":"CALLER_PAGE_BYTES"}
{"tool":"file_read_diff","path":"daemon/context_map.py"}
REQUESTS
```

Send one JSON object per line, up to 4 KiB each. Paths refer to regular files in the
commits. Searches are literal and case sensitive. File reads use one-based inclusive
lines. Path lookup and search consider up to 1,000 files and return up to 100 matches.
Search reads up to 8 MiB across files and skips binaries. Individual reads are limited
to 256 KiB blobs and 200 lines. Symlinks, role files and common credential paths are
excluded. Use a trusted local repository. These filters cannot detect secrets in ordinary code.

Each result includes the text returned, its UTF-8 byte count and whether it was truncated.
One result can contain up to 8 KiB of text. The defaults for a replay are eight calls
and 16 KiB of total text. Set `--max-calls` and `--max-bytes` to compare other limits.
The final JSON object records total calls, text bytes and any incomplete result.
Exit 0 means the requested tool sequence completed. Exit 1 means a partial, invalid or
empty sequence. Exit 2 means invalid startup arguments or unavailable revisions.
These measurements cover returned text only. They cannot establish review quality,
model token usage or the cost of a live review.

## Selective role activation and verification comparison (offline)

Use `eval/selective_activation.py` to measure two offline P1 comparisons against
frozen fixtures (`eval/selective_activation_fixtures.jsonl`) without calling any
provider CLI or GitHub API:

1. **Intent Finder gating (`--mode intent`)**: compares legacy non-empty-body gating
   against deterministic `route_diff.route_pr` gating when a PR has no actionable
   requirement (unfilled templates, checklists, bare issue refs, trivial stubs) vs
   actionable descriptions or linked issues, while checking risk overrides.
2. **Selective vs shadow verification (`--mode verification`)**: runs both modes
   through `daemon/review_reflection.py` and `daemon/apply_edits.py` across JS/TS
   (contradicted-only, mixed bug + contradicted nit, risky, uncertain) and Python
   cases, reporting recall, rejected true findings, skipped Verifier calls, and
   recorded token/latency savings.

```sh
mise exec -- python3 eval/selective_activation.py
mise exec -- python3 eval/selective_activation.py --mode verification --json
```

Exit 0 confirms zero false-negative Intent skips, preserved risk overrides, and zero
rejected true findings. Exit 1 flags a recall regression or broken risk override.

## Controlled rollout comparison (offline)

`eval/controlled_eval.py` compares legacy Intent activation and full (shadow)
verification against actionable Intent activation and selective verification.
Each matched pair shares the exact diff, PR metadata, labels, and frozen Finder
and verifier observations. The harness runs the daemon's router, reflection,
verifier batching, edit application, and token accounting locally. It invokes
no provider, API, checkout, or review submission.

```sh
mise exec -- python3 eval/controlled_eval.py
mise exec -- python3 eval/controlled_eval.py --json --out results.json
mise exec -- python3 eval/controlled_eval.py --filter pr-review-agent-152 --min-repeats 3
```

The JSONL corpus includes the pinned #152 bug and #210 clean-control diffs,
the #561 labels with the frozen hunks for the five labeled files, and synthetic
risky and standard multi-file cases. Historical PR bodies are represented by
fixed replay text; #561's description is reconstructed from its labels, not
the final merged PR body. The repeated role
outputs, token counters, USD amounts, and timings are **scripted replay
inputs**, not independent live model measurements. To add a case, supply the
frozen diff, its labels, and uniquely named `runs` with Finder label IDs and
usage, per-role verifier drops and usage, and fixed overhead. A partially
filtered verifier batch must supply `selective_usage`. Bounded Intent keeps
need a matching verifier `intent_quotes` entry drawn from the frozen PR title,
body, optional `commit_messages` list, or linked issue title/body. A label's
changed-path evidence defaults to the new side; use `side: "old"` for removed
lines or `side: "file"` without a line for metadata changes. No prompt,
credentials, or live settings are needed.

Each report gives per-case and pooled baseline, candidate, and candidate-minus-
baseline metrics. Recall counts canonical bugs once per run; a duplicate label
can recover the bug but further findings for it count as duplicates. Precision
counts distinct bugs and valid description corrections; FP rate counts
overcalls, and duplicate rate counts redundant findings. All three use the
total surfaced findings as denominator (rates with no denominator are zero).
JSON includes per-role token usage and missing-cost indicators; USD deltas
require complete costs in both arms. Wall time is modeled as fixed overhead
plus the longest Finder and longest verifier call, not the sum of parallel
roles or the time taken to run this eval.

Exit 0 requires all six gates: no pooled recall regression or candidate
critical miss, no increase in FP or duplicate rate, at least three matched
pairs per case, Security Finder and full verification on every risky pair,
and neither total tokens nor modeled wall time increases. The two resource
ceilings can be set independently with `--max-token-regression-pct` and
`--max-wall-regression-pct` (both default to 0). Use `--baseline` and
`--candidate` to select the two distinct named configurations; swapping them
reverses the comparison. Exit 1 means a gate failed or inputs were invalid.
A filtered pass applies only to the chosen cases. Passing the offline gates
does not establish live model quality, spend, or latency, and does not change
any defaults.

## fixtures.jsonl

One JSON object per line. To replay a case after the bug was fixed, pin both the
code under review and the historical comparison base.

| field | meaning |
|---|---|
| `id` | stable slug, `<repo>-<pr>-<short-topic>` |
| `pr_url` | the PR |
| `at_sha` | full commit SHA where the bug is live (usually the finding's `original_commit_id`, i.e. the pre-fix commit) |
| `base_sha` | full historical diff base SHA for a code-only replay |
| `replay_snapshot` | alternative to `base_sha`: trusted frozen snapshot path relative to the fixture manifest (see [replay modes](../docs/running.md#replay-a-historical-revision)) |
| `bug.path` | file the bug lives in |
| `bug.line` | approximate line, or `null`; the judge matches on path + summary, not exact line |
| `bug.summary` | one line describing the defect, precise enough for the judge to decide "did the review surface this" |
| `severity` | `bug` (only real correctness bugs belong here, not nits/style) |
| `source` | why this is a confirmed-real label (e.g. resolved thread, motivating incident) |

## How a fixture reproduces its bug

`--at-sha` reviews the exact diff from the supplied historical base to the pinned
head. Legacy fixtures with only `at_sha` report an error until a historical base
or snapshot is supplied. The harness records replay provenance per result and
does not fall back to the live PR. Code-only cases cannot measure Intent recall;
use a frozen snapshot for cases with Intent labels.

**Invariant every fixture must satisfy:** `bug.path` appears in the
`git diff BASE_SHA AT_SHA` output, where `BASE_SHA` is the PR's historical diff
base, not the current tip of its base branch.
A stacked PR whose bug lives in code introduced by its base branch fails this
(the file isn't in the PR's own diff) and is not a usable `--at-sha` fixture;
`sounds-abroad#185` was dropped for exactly this reason.

## Judging a run (A1c)

For each fixture, the harness runs the config, then an Opus judge compares the
config's findings against `bug.summary` at `bug.path`: did it surface the known
bug (recall)? Cost comes from the `.cost` sidecars in the preserved scratch. A
config that misses a fixture's bug regresses recall and must not ship (#185 is why
the lenses exist).

## precision_fixtures.jsonl

Merged PRs reviewed for noise rather than for a known bug. A precision fixture
carries no `bug` and no `at_sha`; the harness reviews it at the PR's current HEAD
via plain `review-pr.sh --dry-run` (`gh pr diff`, which works on a merged PR
where a `base...merge_sha` compare would be empty). Run it the same way, pointing
`--fixtures` at this file.

**The score counts findings a judge ruled noise, not findings posted.** Each
finding is graded against the diff it was made on: noise only if the diff
refutes it, it is factually wrong, the code already handles it, or it proposes
no actionable change. A true claim is not noise however minor, and a claim
resting on code outside the diff is not noise merely because the judge cannot
see that code. Uncertain calls resolve to "not noise", so the score is a lower
bound, kept comparable across configs by holding that bar fixed.

Counting every finding instead was the original design and it ran backwards: two
of these five fixtures drew findings that were all verifiable (a stale `poll.sh`
header, a README config list missing a key), so the most accurate reviewer
scored as the noisiest. Grading per finding also means a fixture no longer has
to be implausibly clean to be usable.

| field | meaning |
|---|---|
| `id` | stable slug, `<repo>-<pr>-<short-topic>` |
| `pr_url` | the merged PR, reviewed at HEAD (no `at_sha`) |
| `kind` | `precision` (documents intent; the harness keys off the absent `bug`) |
| `note` | why this PR is a clean negative |
| `source` | provenance |

## labeled_fixtures.jsonl

Each case pins a PR head via `at_sha` and saves numbered finding labels from a
human comparison. Each label records its path, approximate line, summary and
verdict; a duplicate points to its canonical bug via `duplicate_of`.

```bash
mise exec -- python eval/run_eval.py --fixtures eval/labeled_fixtures.jsonl \
  --filter sounds-abroad-561 --out results.json
```

A fixed judge matches rerun findings to labels by claim, not line number. The
score reports distinct bugs found, extra findings for the same bug, known
overcalls, and description mismatches that landed in or outside the grouped
review-body note. New or uncertain claims are reported as unclassified, not
automatically counted as errors. The historical PR 561 baseline is **3/3
bugs, 1 duplicate, 1 overcall, and 3 description mismatches outside the note**.
The target is to retain the three bugs and put the three corrections in the one
note, with no duplicate or overcall.

This uses the same authenticated dry run and Claude judge as the other cases.
The checked-in PR 561 case does not have a frozen snapshot yet. Supply one before
grading its description claims; code-only replay cannot reproduce that baseline.
