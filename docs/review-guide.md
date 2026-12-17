# Default review guide

The daemon adds the matching section to each Finder's prompt. The Security section is a checklist for the planned Security Finder.

## Code

Look for both defects you can trace and costs the code imposes on its maintainers. Label the latter as judgment calls, with type `refactor` or `polish`, never `bug`.

### Defects

- Check that the code compiles, parses, and returns the right result for inputs it actually receives.
- Trace state across component boundaries and through every relevant caller, not just the changed hunk. Check that callers uphold the contract, that values assumed to change together stay consistent, and that state can still be trusted after an await, callback, or effect.
- Check basic security: trace untrusted input to sensitive operations, check access at the point of use, and check that secrets and sensitive data do not reach logs or outputs.
- Quote any documented repository convention the diff breaks. Flag temporary plan references in committed prose; stable ADR and standards references are fine.
- Use severity `pre_existing` when the diff exposes a defect it did not introduce.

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

Use the [OWASP Secure Code Review Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html) for these checks:

| Cheat sheet section | What to check |
| --- | --- |
| [Input Validation](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#input-validation) | Trace external input across trust boundaries. Check that it is validated where it enters and encoded for its output context. |
| [Injection Vulnerabilities](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#injection-vulnerabilities) | Check that untrusted values stay separate from commands, queries, and other interpreted code. |
| [Authentication & Session Management](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#authentication-session-management) | Check credential handling, session rotation and expiration, and whether sensitive operations require authentication. |
| [Authorization](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#authorization) | Check server-side permissions, resource ownership, tenant isolation, and denial by default. |
| [Cryptography](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#cryptography) | Check approved algorithms and libraries, randomness, key storage and rotation, and encryption in transit and at rest. |
| [Business Logic](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#business-logic) | Check that workflow transitions, limits, and invariants hold under repeated or concurrent requests. |
| [Configuration & Deployment](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#configuration-deployment) | Check safe defaults, secret handling, error disclosure, and production configuration. |
| [Security Monitoring](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#security-monitoring) | Check that security-relevant events are logged without credentials or sensitive data. |
| [Deserialization Vulnerabilities](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#deserialization-vulnerabilities) | Check whether untrusted structured data can create unexpected objects or bypass validation. |
| [Advanced Techniques](https://cheatsheetseries.owasp.org/cheatsheets/Secure_Code_Review_Cheat_Sheet.html#advanced-techniques) | Review concurrency, memory safety, and changes to security architecture when those surfaces are present. |
