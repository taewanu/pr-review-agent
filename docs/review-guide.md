# Default review guide

The daemon adds the matching section to each Finder's prompt. The Security Finder runs when the path list, Semgrep, or the diff-only risk check flags the change.

Risk Check receives the full numbered diff up to 64 KiB. Above that limit, changes eligible for Risk Check go directly to the Security Finder. Size alone does not add a second Code Finder.

For one file with both raw and numbered diffs at most 2 KiB, Finders receive the numbered diff inline if Risk Check reports no risk and the Security Finder is off. In that case Codex limits each tool result in Finder and Verifier history to 1,024 tokens. The original files remain available for focused reads. This limit applies per result and does not cap total review usage.

Other reviews point Finders to the numbered diff file. Prompts list file locations only when the complete list fits in 1 KiB. These positions count rows in the diff file. Use the source line numbers printed beside the code for findings.

## Code

Look for both defects you can trace and costs the code imposes on its maintainers. Label the latter as judgment calls, with type `refactor` or `polish`, never `bug`.

### Defects

- Check that the code compiles, parses, and returns the right result for inputs it actually receives.
- Trace state across component boundaries and through every relevant caller, not just the changed hunk. Check that callers uphold the contract, that values assumed to change together stay consistent, and that state can still be trusted after an await, callback, or effect.
- Check basic security: trace untrusted input to sensitive operations, check access at the point of use, and check that secrets and sensitive data do not reach logs or outputs.
- Quote any documented repository convention the diff breaks. Flag temporary plan references in committed prose; stable ADR and standards references are fine.
- Use severity `pre_existing` when the diff exposes a defect it did not introduce.

### Engineering & Quality Rules

For each finding from these rules, name the changed code it depends on and trace a concrete failure or maintenance cost. Use the diff, surrounding code, tests, and documented repository rules as evidence. Do not flag prose, style, or an API name alone.

1. **Fix root causes, not symptoms.** Flag a changed workaround that hides an ownership, ordering, or state mismatch without fixing it. For example, show when `setTimeout`, `requestAnimationFrame`, or `requestIdleCallback` leaves the original problem reachable.
2. **Respect architectural boundaries.** Name the import or dependency the diff adds and the established boundary it breaks, such as between main and renderer or server and client. Point to the allowed interface.
3. **Use approved framework abstractions.** When changed product code bypasses an established abstraction, name the guarantee it loses. For example, flag raw `useEffect` when it bypasses the repository's state or lifecycle API, not when a core framework API explicitly needs it.
4. **Keep comments minimal.** Prefer code that states the contract through names, types, tests, or lint rules. If a comment justifies a workaround, a skipped case, or a “do not touch” constraint, flag the underlying changed code only if it has a concrete failure or cost; do not ask to reword or delete the comment as a finding.
5. **Do not copy tech debt.** Flag the changed code that repeats a known workaround or deprecated pattern and show the cost it carries forward. When proposing a fix, include nearby occurrences only if cleaning them up is safe and part of the same fix.
6. **Make recurring fixes deterministic.** When changed code leaves a known, repeatable mistake possible, point to the affected path and suggest a lint rule with an actionable root-cause message, a type constraint, or an automated regression test instead of more prose.
7. **Verify behavior at runtime.** Authors should run the application and exercise the changed behavior from the user's perspective before finishing, using available CLIs or debugging tools. In review, name a runtime assumption made by the changed code and a concrete scenario where it can fail; do not infer whether the author ran it.
8. **Provide verification artifacts.** Authors should show concrete evidence alongside the diff, such as test output, screenshots, recordings, or state-transition diagrams. In review, flag only a concrete gap visible in the code or tests: name the changed behavior and what existing assertions or checks fail to demonstrate. Do not look for PR descriptions or external artifacts, or flag their absence.
9. **Check system invariants.** For changed complex flows or UI state, name the invariant and the reachable edge case or transition that existing tests miss. Suggest an automated check suited to it, such as a property-based test or a model/state test, rather than another happy-path test.

### Judgment calls

Name the concrete maintenance cost of each finding. Identify these patterns in the diff, not from history:

- **Mysterious name**: A new or renamed function, variable, or type has a name that does not say what it does or holds. → Give it a name that describes its role; split it if it has more than one job.
- **Duplicated code**: More than one changed hunk or file repeats the same logic. → Extract the shared logic and call it from each site.
- **Feature envy**: A changed method reads or changes another object's fields more than its own. → Move the operation to the object that owns the data.
- **Data clumps**: The same group of fields or parameters appears together in multiple changed types or signatures. → Bundle the group into one type and pass it as a unit.
- **Primitive obsession**: Changed code passes a primitive value around and repeats checks for the same domain rule at multiple sites. → Give the value a type that enforces the rule at construction.
- **Repeated switches**: Changed code branches on the same set of values in multiple places. → Centralize the dispatch or let each variant handle its own behavior.
- **Shotgun surgery**: One behavior or rule changes, and the diff has to update it in many files. → Put the shared rule in one place and have those files use it.
- **Divergent change**: Unrelated behavior changes touch the same file or module. → Move those responsibilities into separate modules so each can change independently.
- **Speculative generality**: The diff adds a parameter, hook, or abstraction whose flexibility no current caller needs. → Remove the unused flexibility and keep the implementation the callers use.
- **Message chains**: A changed caller navigates through several objects to reach one value or operation and depends on each link staying in place. → Expose the needed value or operation on the object the caller already has.
- **Middle man**: A new or changed layer mostly forwards calls without adding behavior or enforcing a boundary. → Remove the layer and call the component that does the work.
- **Refused bequest**: A changed subtype ignores or disables much of the behavior its parent promises. → Replace the inheritance with composition that exposes only the behavior the subtype supports.
- **Mixed structural and behavior changes**: Renames, moves, or extractions are interleaved with behavior changes in the same files or commits, so a reviewer cannot tell which lines change behavior. → Split structural and behavior changes into separate commits or PRs.
- Weigh coupling, runtime cost, and any increase in attack surface against what the change buys. Judge the tradeoff from the code and repository conventions, not the author's rationale.
- Check whether tests pin observable behavior rather than a neighbor's implementation, and whether changed behavior has coverage where it can reasonably be tested.

Sources: Martin Fowler, *Refactoring*, chapter 3; Kent Beck, *Tidy First?*. The smell checklist follows Matt Pocock's [code-review skill](../.claude/skills/code-review/SKILL.md) ([MIT license](../.claude/skills/CREDITS.md)).

## Intent

Use the PR's stated intent as the spec. Ask three questions:

1. **Which requirements are missing or only partly met?** Check concrete promises and constraints in the PR description and linked issue.
2. **Which material behavior changes are outside the stated scope?** Flag an undisclosed change only when it would affect what a reviewer weighs.
3. **Which requirements look implemented but are implemented incorrectly?** Check whether the diff matches claims about what changed and why. Verify that the implementation has the mechanism the author cites. Check that any commit claiming to be a refactor preserves observable behavior, and cite the commit claim and the behavior delta if it does not.

Treat the title as a summary and flag only an outright contradiction. Keep wording and tone, accurately described code defects, and work nobody promised out of this review. For a closing reference, check only what the issue concretely asked for; do not turn later scope changes into findings.

## Security

Apply the checks below to the diff. The [OWASP Secure Code Review Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html) links are sources, not inputs to fetch.

| OWASP source section | What to look for and how to fix it |
| --- | --- |
| [Input Validation](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#input-validation) | A changed path accepts data from outside the system without checking its type, size, or allowed values, or writes it into a format without the right encoding. → Validate data where it enters and encode it for the destination format. |
| [Injection Vulnerabilities](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#injection-vulnerabilities) | Changed code builds a command, query, or other executable text from untrusted values. → Use an API that passes those values as data, separate from the instructions. |
| [Authentication & Session Management](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#authentication-session-management) | A changed path lets unauthenticated callers perform a sensitive action, exposes credentials, or keeps a session valid beyond a sign-in, privilege change, or expiry that should replace or end it. → Require authentication before the action, protect credentials, and rotate or expire sessions at the right boundary. |
| [Authorization](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#authorization) | A changed server path reads or writes a resource without verifying the caller's permission for that resource or account. → Check permission and ownership on the server before access, and deny access unless the checks pass. |
| [Cryptography](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#cryptography) | Changed code leaves protected data unencrypted in storage or transit, implements its own cryptography, uses predictable randomness for secrets, or stores keys where they cannot be protected or rotated. → Encrypt protected data in storage and transit with approved libraries, use secure randomness, and keep keys in managed storage with rotation. |
| [Business Logic](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#business-logic) | A changed workflow allows a step out of order, or repeated or concurrent requests can exceed a limit or break a rule. → Check the step and its limits together with the update so another request cannot invalidate the check. |
| [Configuration & Deployment](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#configuration-deployment) | A changed deployment or config file exposes a service by default, contains a secret, or enables detailed errors in production. → Restrict access by default, load secrets from protected storage, and return only safe errors to callers. |
| [Security Monitoring](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#security-monitoring) | A changed security decision leaves no record for operators, or its log contains credentials or sensitive data. → Log the decision and enough context to investigate it, without recording secrets or sensitive values. |
| [Deserialization Vulnerabilities](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#deserialization-vulnerabilities) | A changed parser lets untrusted data select which objects to create or accepts data without checking its expected shape. → Parse into plain data, validate the expected fields and types, and construct only allowed objects. |
| [Advanced Techniques](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#advanced-techniques) | Changed code lets shared state change between a security check and its use, accesses memory past a buffer's bounds or lifetime, or adds a path around a security boundary. → Protect the check and use as one operation, use bounds-checked memory access with clear ownership, or route the new path through the boundary. |
