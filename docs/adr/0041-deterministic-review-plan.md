# ADR 0041: Select a deterministic review plan for the reviewed diff

Status: Accepted

## Context

The daemon already runs differently when a PR makes claims, when a later push
can be reviewed incrementally, or when a reply is eligible. It also classifies
diffs as prose or behaviour for the routing ledger, but that classification did
not guide the reviewer. The [Antigravity orchestration codelab](https://codelabs.developers.google.com/agent-orchestration-patterns-antigravity)
treats its patterns as choices, not steps every job needs. Make those choices
explicit while preserving the isolation in [ADR 0038](0038-review-roles-from-contamination-isolation.md).

## Decision

Select the plan on the exact full or incremental diff, before fetching linked
issues or starting agents. Log counts, scope, choices, parameters and fixed
reasons, never paths, source lines or claim text. Path lists are private
dispatch inputs for component lanes. A claim is present if the PR has a
description after HTML comments are removed, or a closing issue reference.
Title and commit messages don't trigger intent alone; intent reads them when
selected.

| Stage | Evidence | Selection |
| --- | --- | --- |
| Specialist review | Claims or risk signals | Intent compares claims to the diff. A separate, claim-isolated specialist traces security and durable contracts only on risk-bearing diffs. |
| Parallel lanes | At least 10 files or 400 changed lines, with several conservatively separate components and no shared risk signal | Assign code lanes to disjoint path sets. Otherwise code reviews the whole diff. |
| Best of N | High-risk or hard-to-reverse changes: security, workflows, state, status/marker contracts, App permissions, or agent definitions | Run independent whole-diff code attempts. Union findings and use fresh editor verification and valid anchors, not majority voting. |
| Council | ADR or agent-definition change, or claims spanning top-level areas | Generate code and, when eligible, intent proposals independently. Add another code proposal when needed for a claimless design. A fresh editor judges the unlabeled union. |
| Code depth | No classified files, not all file blocks classifiable, 10 or more changed files, or 400 or more added plus deleted lines | Deep: map the full selected diff and trace cross-file interactions, callers, and state transitions. |
| Code depth | Below both limits, every path is prose per `route_diff.py` | Prose: emphasize whether docs match code, commands, and contracts. |
| Code depth | Other diffs below both limits | Standard: use the full code checklist and follow affected callers and tests. |
| Filter and edit | Findings survive the deterministic gate | Builder/verifier: fresh editor verifies the draft; zero findings or explicit measurement bypass skip the editor. |
| Replies | Eligible replies after deduplication and deferral | One batch judge at HEAD. A proposed withdrawal of a disputed blocking finding needs an independent second judgment. |
| Later commits | Prior review and usable increment | Targeted fix checks use old-side ranges to prioritize touched findings; the bounded untouched sample remains. |
| Later commits | Prior review but no usable increment | All-open fix checks: do not apply old-side coordinates from a diff against the wrong base. First review or dry-run selects no fix checks. |
| Status | Thread state after posting or resolution | Deterministic verdict; no model vote. Keep the existing check conclusions, refresh rules and degraded fallback. |

### Coupling and risk

Count changed files and additions plus deletions. Classify prose using
`route_diff.py`; prose still gets reviewed. Group by top-level directory and
join groups when renames, imports or other visible references name the other
directory or its changed files. Root-level files, unparsed blocks and opaque
diffs cannot be split safely. This is a conservative heuristic from the selected
diff, not a complete dependency graph. Every lane can read the entire numbered
diff and investigate callers at HEAD; merge enforces its path allowlist.

Risk scans both old and new paths (auth, secrets, credentials, permissions,
workflows, state, status, App setup, ADRs and agent definitions) and changed
lines for known state, status, permissions and `pr-review-agent:` markers.
An ADR alone triggers contract and design review, not Best of N. The contract
specialist checks trust boundaries, persisted data and review verdict behavior;
unlike the retired always-on security lens it runs only on explicit risk
signals within the same budget.

### Verification and fallback

Merge deduplicates the union and applies the existing confidence and findings
caps. Best-of-N code candidates need a valid diff placement (verified inline
anchor or file-level diff anchor) and fresh editor verification before posting.
Corroboration counts distinct code runs in a deduplication cluster, is logged,
and breaks otherwise equal cap ranks; it never raises confidence or proves
correctness. In council, proposal summaries are replaced with neutral prose,
and only the normalized draft, diff and claim evidence reach the editor.
The editor can drop or rewrite, not invent findings or change their identity.

Under ADR 0040 every open bot finding thread blocks, regardless of severity.
If the first judge would withdraw a questioned finding, a fresh judge sees
the original evidence, not the first output. Only the same withdrawal verdict
for the same finding and reply permits the existing close path. Missing or
disagreeing judgments leave it open; confirmed fixes and acknowledgments retain
their original behavior.

`REVIEW_GENERATOR_CAP` (2–20, default 6) counts generator jobs and reserves
budget for one full baseline attempt. `REVIEW_BEST_OF_N` is 2 by default and
accepts 2 or 3. `REVIEW_BASELINE=1` forces whole-diff code, claim-conditional
intent, the existing editor and ordinary reply judging. `SKIP_EDITOR=1`
also disables advanced generation so unverified Best-of-N candidates cannot
post. Use the shared slot pool for both harnesses: Claude reserves its jobs
together; Codex processes each take a slot. A plan that cannot fit the cap or
Claude pool, or an advanced dispatch, merge or editor failure, falls back to
baseline, except that a known Claude quota pause still stops generation. Dry-run
and eval run the same plan; eval records the overrides alongside its other knobs.

### Amendment to ADR 0038 and ADR 0023

The fixed one-code-generator rule and the rejection of always-on same-input
lenses are amended: separate, bounded runs may examine the same input when
diff risk or architecture warrants it. The independence boundaries remain
hard: code and contract do not see PR claims, intent examines claims against
the diff, and the fresh editor verifies findings without generator self-grading.

## Tradeoffs

- Independent contexts do not imply different models or independent errors.
  Extra reviews cost slots and may add noise. Agreement is not an oracle.
- Coupling can be absent from diff context, or a harmless reference can join
  unrelated components. The full diff remains available in every lane, and
  ambiguous or shared-risk changes stay whole.
- Counting fallback capacity in advance means some PRs get a baseline review
  even though their first advanced attempt alone would fit.
- **No prose bypass.** Docs can contradict real behaviour, and unfamiliar or
  partly unclassifiable changes should get more attention, not disappear.

Unit and stubbed-harness tests cover thresholds, dispatch and claim isolation.
Changes to precision, recall, cost, or latency need repeated runs of the
existing [eval harness](../../eval/README.md); they are not inferred from the
thresholds.
