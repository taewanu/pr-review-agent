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

Select and log a plan after selecting the actual review diff (full PR diff or
old-HEAD to new-HEAD increment), before fetching linked issues or starting
reviewers. The plan contains counts, scope, stage choices and fixed reasons,
not paths, source lines, claim text, or author-controlled instructions.

| Stage | Evidence | Selection |
| --- | --- | --- |
| Review roles | Nonempty description after removing HTML comments, or a closing issue reference | Use parallel specialist lanes: code judges what the diff does; intent compares the claims to it. Without either signal, run only code. Title and commit messages do not trigger intent on their own, but intent reads them when selected. |
| Code depth | No classified files, not all file blocks classifiable, 10 or more changed files, or 400 or more added plus deleted lines | Deep: map the full selected diff and trace cross-file interactions, callers, and state transitions. |
| Code depth | Below both limits, every path is prose per `route_diff.py` | Prose: emphasize whether docs match code, commands, and contracts. |
| Code depth | Other diffs below both limits | Standard: use the full code checklist and follow affected callers and tests. |
| Filter and edit | Findings survive the deterministic gate | Builder/verifier: use a fresh editor to verify the draft. With zero findings there is nothing to edit. Existing measurement and editor-error behavior stands. |
| Replies | Eligible replies after deduplication and deferral | One batch judge verifies replies against HEAD. No eligible replies means no model call. |
| Later commits | Prior review and usable increment | Targeted fix checks use old-side ranges to prioritize touched findings; the bounded untouched sample remains. |
| Later commits | Prior review but no usable increment | All-open fix checks: do not apply old-side coordinates from a diff against the wrong base. First review or dry-run selects no fix checks. |
| Status | Thread state after posting or resolution | Deterministic verdict; no model vote. Keep the existing check conclusions, refresh rules and degraded fallback. |

Every depth reads the complete selected diff. The thresholds are starting
heuristics for attention, not estimates of defect probability; no coverage,
confidence threshold, posting policy, or merge gate changes by tier. The code
task only receives the numbered diff path and fixed guidance selected by depth.
Only the intent task refers to the claim input. On an increment, it checks HEAD
before reporting a contradiction introduced or exposed by the increment.
The editor still runs in a fresh context with the draft and the evidence.
Both harnesses use the same task renderer; neither changes its dispatch or
slot-accounting mechanism.

Editor and reply decisions describe conditional policies, because the PR-level
plan is computed before findings exist and the poller processes replies before
review deduplication. Their existing gates, later-commit handling, and the status
projection remain in charge of applying those policies.

## Tradeoffs

- **No Best of N.** Confidence and anchoring are filters, not a deterministic
  correctness score for competing reviews. More runs cost slots and may add
  noise without a reliable way to pick a winner.
- **No council.** There is no blind multi-model grading contract to justify
  multiple proposals or a new judgment stage.
- **No file sharding or additional same-input specialists.** A broad diff can
  be tightly coupled. Keeping the code review together retains caller and
  cross-component context and satisfies ADR 0038's separation rule.
- **No prose bypass.** Docs can contradict real behaviour, and unfamiliar or
  partly unclassifiable changes should get more attention, not disappear.

Unit and stubbed-harness tests cover thresholds, dispatch and claim isolation.
Changes to precision, recall, cost, or latency need repeated runs of the
existing [eval harness](../../eval/README.md); they are not inferred from the
thresholds.
