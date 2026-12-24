# pr-review-agent

Review GitHub pull requests from your machine and post verified findings through your own GitHub App.

[![Platform: macOS](https://img.shields.io/badge/platform-macOS-57606a)](docs/running.md#requirements)
[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-3776ab)](docs/running.md#requirements)
[![License: MIT](https://img.shields.io/badge/license-MIT-2da44e)](LICENSE)
[![Claude Code](https://img.shields.io/badge/CLI-Claude_Code-8250df)](docs/running.md#requirements)
[![Codex](https://img.shields.io/badge/CLI-Codex-8250df)](docs/running.md#codex)
[![Antigravity CLI](https://img.shields.io/badge/CLI-Antigravity_CLI-8250df)](docs/running.md#antigravity-cli)

[Workflow](#how-a-review-runs) · [Quick start](#quick-start) · [TUI guide](#tui-guide) · [Security](#security) · [Documentation](#documentation)

## What it does

- **Runs locally** using your Claude Code, Codex, or Antigravity CLI sign-in. No hosted review service.
- **Posts verified feedback.** Findings that match a line in the diff appear inline. Otherwise, they appear in a comment on the changed file or in the review body. Corrections to an outdated PR description are grouped in one note in the review body.
- **Follows up on fixes.** It checks claimed fixes in replies against the current commit and confirms them or names the mismatch. It resolves its own threads when a later commit fixes the finding, and leaves them open if in doubt.
- **Tracks review status.** It keeps one status comment per PR and sets a `review` check on each reviewed commit. The check fails while an agent finding thread is open.

**Real finding from [PR #310](https://github.com/taewanu/pr-review-agent/pull/310).** The Intent Finder caught a test plan that promised more than the test checked. The author fixed it and the review agent confirmed:

> _🔀 intent_ | _🔴 important_
>
> **`test_callers_reach_pr_metadata_through_the_seam` doesn't guard what the test plan promises: a caller re-adding its own `gh pr view`.**
>
> - The test plan pins "that neither caller carries its own `gh pr view` again," but at HEAD the test asserts only `derive_pr_metadata in text` per caller.
> - A caller that keeps `derive_pr_metadata` and re-adds its own `gh pr view` passes, so the re-fetch regression the plan claims is caught goes unnoticed.
>
> ✅ _Resolved_: confirmed fixed by the author

## Why this architecture

**Fixed rules × Finder and verifier.** The daemon decides what work
to run and where findings belong. Agents investigate the changes and check
whether the evidence supports each finding.

The router first checks changed paths and Semgrep rules. If they flag no risk
and the diff qualifies, a diff-only Risk Check model can flag risk before
Finders are selected.

| Fixed rules | Finder and verifier |
| --- | --- |
| Number the diff and use path and Semgrep rules to choose which Finders to run. | Run the selected Finders independently and in parallel. Only the Intent Finder and its Verifier see what the PR says it will do. |
| Read `REVIEW.md` from the base branch at the commit being reviewed against. When enabled, add a map of code symbols and apply a shared file-read limit. | Look for draft findings about the code, the PR's goals, or security. Run only the Finders needed for each PR. |
| Filter draft findings before verification, match findings to diff lines, post on GitHub, and resolve threads. | Run a separate Verifier for each Finder type with draft findings. It drops findings the evidence doesn't support and merges duplicates within that group. |

<a name="pr-review-workflow"></a>

## How a review runs

![How a review runs](docs/images/review-workflow.svg)

**Where we save tokens**

- **Local routing first.** Path rules and Semgrep don't call a model. Use the
  Risk Check model only when the diff qualifies, and run only the Finders
  needed for the PR.
- **[Context Map (Tree-sitter + Serena)](docs/running.md#optional-code-locations).**
  When enabled, a local Tree-sitter index points to possible callers, tests,
  and callees. The optional sandboxed Serena lookup (SolidLSP) adds Python and
  TypeScript call sites. If Serena can't run, the review uses local analysis.
- **Bounded Exploration.** A shared file-read limit covers Finders and
  Verifiers, including source text returned by searches and other tools.
- **Selective Verification.** A quick pre-check filters certain draft
  findings before the Verifier runs. The separate 60/100 minimum score applies
  by default. If no draft findings survive, skip the Verifier call entirely.

| Rule | What it saves |
| --- | --- |
| **64 KiB Risk Check limit** | If an eligible numbered diff exceeds the limit, skip Risk Check and run the Security Finder directly. |
| **Optional second Code Finder** | A risky PR gets a second Code Finder only if one is configured; size alone doesn't trigger it. One Verifier checks the draft findings from both Code Finders. |
| **Minimum score: 60/100 by default** | Drop draft findings below the minimum. Skip verification if no draft findings remain. |
| **Shared file-read limit and quick pre-check filter** | Compatible live Codex and Antigravity CLI reviews use both by default. Ordinary dry runs use neither by default and save results locally without posting. |

The quick pre-check filter only drops a low-severity Code finding when it
contradicts a uniquely quoted, newly added JavaScript or TypeScript Boolean
constant and explicitly says that line settles the claim. The filter doesn't
apply to risky PRs or when the Security Finder runs. See
[Bounded Exploration and Selective Verification](docs/running.md#bounded-exploration-and-selective-verification)
for setup and details.

### Detailed architecture

![Detailed review architecture](docs/images/review-architecture.svg)

## Know before you start

- **Keep the daemon running.** macOS is the tested platform. Reviews start on the next poll (every 5 minutes by default) and take several minutes.
- **Check your account usage.** The first poll reviews every open non-draft PR, up to `MAX_PARALLEL` at a time. Each review uses your model account.
- **Install the prerequisites.** You need Python 3.13+, a signed-in review CLI, and tools including `gh` and `jq`. See the [full requirements](docs/running.md#requirements).
- **Know what the agent reads.** It reads files written by PR authors. See [Security](#security) before enabling it on a repository.
- **Expect changes during preview.** This is a `0.x` release. Review wording, how findings match diff lines, and when the tool skips repeat reviews can change.

## Quick start

1. **Register a GitHub App** with [these five permissions](docs/github-app.md#steps) and the webhook off. Install it on each watched repository, copy the App ID, and save its key to `~/.pr-review-agent/app.pem` (mode 0600).

2. **Clone, install dependencies, create `.env`.**

   ```bash
   git clone https://github.com/taewanu/pr-review-agent.git
   cd pr-review-agent
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e .
   cp templates/.env.example .env
   ```

   `pip install -e .` installs Semgrep in `.venv`; no separate Homebrew install is needed.

3. **Set the two required keys in `.env`.** `REPOS` takes space-separated `owner/repo` pairs.

   ```bash
   REPOS=<owner>/<repo>
   GITHUB_APP_ID=<your-app-id>
   ```

4. **Start the daemon.** Then open a non-draft PR on a watched repository.

   ```bash
   source .venv/bin/activate
   bash daemon/run.sh
   ```

   On first interactive startup with the template settings, [setup prompts](docs/running.md#choosing-the-agent-cli-and-model) let you choose a CLI and model. Press `n` to keep Claude Code and its default model, or run `bash bin/setup-model.sh` to change settings later.

## TUI guide

With Node.js 22.13+, run these commands from the repository root in an
interactive terminal:

```bash
npm ci
npm start -- --demo
```

The demo replays three concurrent PRs without GitHub or model calls. For real
reviews, activate the Python virtual environment from Quick start and run
`npm start`. Use ↑/↓ and Enter on the home screen:

- **Start live reviews**: choose dry run or posting, then poll the repositories
  in `.env`.
- **Review one pull request**: enter its GitHub PR URL, then choose dry run
  (the default) or posting.
- **Workflow and models**: choose the CLI, models, reasoning effort, and
  whether to use a second Code Finder (the Code Finder council setting).
  You can also open this screen with `npm start -- setup`.
  Select a step and press Enter to pick a model or `e` to set its effort.
  Press `s` to review changes, then choose whether to send test calls before
  saving to `.env`.

Dry runs and posted reviews both use your model account. The TUI runs the same
daemon; Node.js is optional when you use the bash commands.

**Dashboard controls:** Enter opens the focused PR's workflow and shows step
status and usage when the CLI reports it. Use ↑/↓ to scroll and ←/→ to move
between past review runs (which may be for the same PR). Press `v` to switch
between the diagram and detailed list. Press `q` to return home or Ctrl+C to
quit; both stop only processes the TUI started.

See [TUI](docs/tui.md) for all controls and settings.

## How to tell it worked

- **Terminal:** Look for `reviewing: <pr-url>`, then `cycle done`.
- **GitHub:** Look for the `review` check and a status comment from `<app-name>[bot]`. A review posts only for new findings; a previous finding thread can still keep the check failing.

Press Ctrl-C to stop. If nothing appears, see [Troubleshooting](docs/troubleshooting.md).

## Security

Treat the PR checkout as untrusted. The limits below apply to Claude Code.
[Codex](docs/running.md#codex) and the [Antigravity CLI](docs/running.md#antigravity-cli)
have different safeguards.

**What the daemon isolates**

- **Agent settings.** `--restricted --strict-mcp-config` prevents the PR checkout's `.claude/`, settings, hooks, MCP servers, and `CLAUDE.md` or `AGENTS.md` instructions from configuring the roles. The Code Finder may still read the PR checkout's `CLAUDE.md`, `AGENTS.md`, and ADRs as conventions.
- **Review guidance.** `REVIEW.md` comes from the base branch at the commit being reviewed against, not the PR checkout. A top-level file applies to the whole repository; a nested file applies to changed paths in its directory and subdirectories. Neither defines agent roles.
- **Shell commands.** Claude Code denies commands needing approval. Read-only commands need none; the review call's `acceptEdits` mode approves edits and `mkdir`, `touch`, `rm`, `rmdir`, `mv`, `cp`, and `sed` inside the PR checkout. A separate OS sandbox blocks shell writes in the PR checkout, network access, and reads of your home directory, daemon files, or other PR checkouts. Without the sandbox, no review starts.
- **Credentials and working files.** The App token goes to one `gh` call at a time, never to a role. The daemon removes top-level `.pr-review-*` entries in the PR checkout before writing its own files.

**What this does not protect against**

- **Prompt injection:** PR text can still steer a role into a wrong or empty review.
- **File tool writes:** The Write tool can overwrite files within the PR checkout, including other roles' output. The OS sandbox blocks shell writes, not file tools.
- **Other system reads:** Shell commands can still read system paths such as `/etc` outside the denied locations.
- **Linux:** The sandbox is tested on macOS only.
- **Provider disclosure:** PR files go to your CLI's model provider under your account's training settings.

The App holds the [five permissions](docs/github-app.md#steps) ([why Contents: write](docs/github-app.md#why-contents-needs-write-access)). Its private key stays on your machine.

Use "Report a vulnerability" on this repository's Security tab, not a public issue.

## Documentation

- [GitHub App](docs/github-app.md): registration and permissions.
- [Configuration](docs/configuration.md): settings and defaults.
- [Running](docs/running.md): requirements, the agent CLI and model, the `review` check, replies, background mode, one-shot commands, forking.
- [TUI guide](docs/tui.md): terminal dashboard, controls, and settings.
- [Default review guide](docs/review-guide.md): what the Code, Intent, and Security Finders look for.
- [Troubleshooting](docs/troubleshooting.md): errors and fixes.
- [ADRs](docs/adr/): design decisions.

## License

[MIT](./LICENSE).
