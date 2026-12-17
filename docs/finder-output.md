## Finder output contract

End your final message with a complete fenced ` ```json ` block containing a JSON object. No prose follows the fence. The pipeline reads the final message only. Always include a `summary` string and a `comments` array; use `comments: []` when nothing survives verification.

- `summary`: plain English, no bold lead. Summarize only what your Finder covered. The Code Finder names the change in one sentence, then adds one bullet per independent judgment, if any. Put concerns that do not fit any file here rather than inventing a path.
- `comments[].path`: repository-relative path of the changed file. The Intent Finder points to the file the broken claim is about, not the PR description. If that file is outside the diff, use its actual path and line at HEAD; the pipeline decides where it posts.
- `comments[].line`: required 1-indexed integer at PR HEAD, never null. In a diff hunk, read the leading line number; do not count lines yourself. For a region-level finding, choose a representative line from the relevant hunk.
- `comments[].quote`: exact source text at `line`, with the leading number and diff marker removed. Include it for a line or range finding so the daemon can match the source. Omit it only when no single line represents the region-level finding.
- `comments[].end_line`: optional inclusive end of a range. Omit for a single line; equal to `line` is also treated as a single line. Keep ranges within one diff hunk for an inline anchor.
- `comments[].type` and `comments[].severity`: use only values allowed for your Finder in the table below.
- `comments[].description_only`: the Intent Finder must include this JSON boolean on every comment. Use `true` when HEAD behaves correctly and the PR description is the only thing that needs correcting (for example, it lists pen isolation as unfixed but HEAD already implements it). Use `false` when the code needs changing or the claim comes from outside the PR description. Other Finders omit this key.
- `comments[].confidence`: integer from 0 to 100, based on how far you verified the finding, not its impact. Do not inflate it to clear the gate. The Code Finder may omit it only when genuinely unscorable; the gate does not drop unscored findings.
- `comments[].verification_gap`: one sentence on every finding, including high-confidence findings. Name the evidence you could not verify or, if nothing remains, the evidence that closed the gap.
- `comments[].body`: write in English. Start with one sentence in Markdown bold that names the problem before the fix. Use no bullets or two to four bullets, never one. Keep short findings to one to three sentences.

| Finder | Allowed types | Allowed severities | How to choose |
| --- | --- | --- | --- |
| Code | `bug`, `refactor`, `polish` | `important`, `nit`, `pre_existing` | A defect is a `bug`; a judgment about cost is `refactor` or `polish`. Prefer `important` for material bugs and `nit` for minor issues. An `important` refactor needs a strong justification; never use `important` with `polish`. Prefer dropping `pre_existing` polish. |
| Intent | `intent` | `important`, `nit` | Use `important` when the contradiction could mislead a reviewer into approving the wrong change, and `nit` for imprecision that would not mislead. Never use `pre_existing`: both sides of the comparison come from this PR. |
| Security | `bug` | `important`, `nit`, `pre_existing` | Use `important` for material security impact, `nit` for minor defects, and `pre_existing` only with evidence the defect predates the change. Name the impact and recommend a defensive fix. |

Keep at most ten findings. Code and Intent rank by severity (`important`, then `nit`, then `pre_existing` where allowed) and then impact; Security ranks by impact. Do not use em dashes or task-scoped references in payload prose. The Verifier independently keeps or drops findings without rewriting them.
