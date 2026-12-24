# pr-review-agent

Reviews pull requests from your machine. Posts findings as inline comments under a GitHub App you register.

## What it does

- Runs on your Claude Code, Codex, or Antigravity CLI sign-in. No hosted service.
- Uses a [Finder and verifier workflow](#pr-review-workflow) to check candidate findings before posting.
- Groups stale PR description corrections in one review-body note. Findings that require a code change still use the normal comment flow.
- Checks a reply's claimed fix against the file at the current commit, then confirms it or names the mismatch.
- Resolves its thread when a later commit fixes the finding. Leaves it open if in doubt.
- Keeps one status comment per PR and sets a `review` check on each reviewed commit, failed while a finding thread is open.
- Ignores the reviewed repository's `.claude/` directory and settings.

A finding from the `intent` role on this repository's PR #310, whose test plan claimed more than the test checked. The author fixed it; the review agent confirmed:

> _🔀 intent_ | _🔴 important_
>
> **`test_callers_reach_pr_metadata_through_the_seam` doesn't guard what the test plan promises: a caller re-adding its own `gh pr view`.**
>
> - The test plan pins "that neither caller carries its own `gh pr view` again," but at HEAD the test asserts only `derive_pr_metadata in text` per caller.
> - A caller that keeps `derive_pr_metadata` and re-adds its own `gh pr view` passes, so the re-fetch regression the plan claims is caught goes unnoticed.
>
> ✅ _Resolved_: confirmed fixed by the author

## PR review workflow

The **Finder and verifier** workflow runs the selected Finders independently.
The Intent Finder and its Verifier see PR claims; the Code Finder and Security
Finder and their Verifiers do not. Each Verifier checks its batch against the
code, drops unconfirmed findings, and merges duplicates within that batch.

```mermaid
flowchart TD
    PR["Check out PR and fetch diff"] --> Number["Number the diff"]
    Number --> Budget["Initialize shared source-read budget when Bounded Exploration is enabled"]
    Budget --> Route["Router: changed paths, Semgrep, and Risk Check on the numbered diff when needed"]
    Route --> Context["Prepare Finder inputs: base-branch REVIEW.md and context map when enabled"]
    Context -->|Always| Code["Code Finder"]
    Context -->|Actionable PR description or linked issue| Intent["Intent Finder"]
    Context -->|Risk detected or diff too large for Risk Check| Security["Security Finder"]
    Code --> Gate["Combine findings and apply confidence threshold"]
    Intent --> Gate
    Security --> Gate
    Gate --> Select{"Selective Verification enabled?"}
    Select -->|Yes| Filter["Filter narrowly defined diff-contradicted Code findings on non-risky PRs"]
    Select -->|No| Remain{"Candidates remain?"}
    Filter --> Remain
    Remain -->|Yes| Verify["Run a separate Verifier for each Finder type with findings"]
    Remain -->|No| Anchor["Anchor findings to the diff"]
    Verify --> Anchor
    Anchor --> Result{"Review mode"}
    Result -->|Dry run| Preview["Save local results without posting"]
    Result -->|Post| Publish["Update GitHub status comment and review check; post review only if there are new findings"]
```

The confidence threshold defaults to 60 of 100. If the Router detects risk and
the Code Finder council has a second member configured, both Code Finders feed
one Verifier batch. If a diff qualifies for Risk Check but exceeds its size
limit, the Router selects the Security Finder without adding a second Code
Finder on size alone.

Compatible live Codex and Antigravity CLI reviews default to
[Bounded Exploration and Selective Verification](docs/running.md#bounded-exploration-and-selective-verification).
Ordinary dry runs use the standard workflow by default. Selective Verification
can drop a low-severity Code finding before Verifier batching only when it
asserts the opposite of a uniquely quoted, newly added JavaScript or TypeScript
Boolean constant and explicitly confirms that the changed line settles the claim.
It does not filter findings on risky PRs or when the Security Finder runs.

## Know before you start

- **You register a GitHub App and keep the machine on.** Reviews run only while the daemon runs. Tested on macOS.
- **It polls.** A review starts on the next polling cycle (default 5 minutes) and takes several minutes.
- **It runs an agent over files any PR author wrote.** See [Security](#security).
- **It is a `0.x` preview.** Review wording, line anchoring, and re-review skipping still change.
- **It needs Claude Code, the Codex CLI, or the Antigravity CLI, `gh`, `jq`, and Python 3.13.** See [Requirements](docs/running.md#requirements).
- **The first polling cycle reviews every open non-draft PR**, `MAX_PARALLEL` at a time. Each review spends agent CLI usage.

## Quick start

1. **Register a GitHub App** ([walkthrough](docs/github-app.md)). You end with its App ID, its private key at `~/.pr-review-agent/app.pem` (mode 0600), five permissions, the webhook off, and an install per watched repository.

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

4. **Start the daemon.** Then open a non-draft PR on a watched repository. On first interactive startup with the template settings, [setup prompts](docs/running.md#choosing-the-agent-cli-and-model) let you choose the review CLI and model; `n` keeps Claude Code and its default model. Run `bash bin/setup-model.sh` to resume saved progress or change settings later.

   ```bash
   source .venv/bin/activate
   bash daemon/run.sh
   ```

## TUI guide

With Node.js 22.13+, run these commands from the repository root in an
interactive terminal:

```bash
npm ci
npm start -- --demo
```

The demo replays three concurrent PRs without making GitHub or model calls.
Run `npm start` for the home screen. Use ↑/↓ and Enter to choose:

- **Start live reviews**: choose dry run or posting, then poll the repositories
  in `.env`.
- **Review one pull request**: enter its GitHub PR URL, then choose dry run
  (the default) or posting.
- **Workflow and models**: choose the CLI, models, reasoning effort, and Code
  Finder council. You can also open this screen with `npm start -- setup`.
  Select a step and press Enter to pick a model or `e` to set its effort.
  Press `s` to review changes, then choose whether to send test calls before
  saving to `.env`.

Dry runs and posted reviews both use your model account. Activate the Python
virtual environment from Quick start before running either. The TUI runs the
same daemon; Node.js is optional when you use the bash commands.

In the dashboard, press Enter on a PR in the overview to open its workflow
diagram. Use ↑/↓ to scroll the steps and ←/→ to move between retained review
attempts, which may belong to the same PR. Press `v` to switch between the
diagram and detailed list. The dashboard shows each step's status and usage
when reported by the CLI. Press `q` to return home or Ctrl+C to quit; both stop
only processes the TUI started.

See [TUI](docs/tui.md) for all controls and settings.

## How to tell it worked

- The terminal prints `reviewing: <pr-url>`, then `cycle done`.
- The PR gets a `review` check, a status comment from `<app-name>[bot]`, and a review with inline findings. With no findings, the check passes and no review posts.

Press Ctrl-C to stop. If nothing appears, see [Troubleshooting](docs/troubleshooting.md).

## Security

The PR's author writes everything in the per-PR clone; everything else on the machine is yours. Below are Claude Code's limits; [Codex's](docs/running.md#codex) and [the Antigravity CLI's](docs/running.md#antigravity-cli) differ.

**What a pull request cannot do**

- Configure the review agent. The roles run with `--restricted --strict-mcp-config`: no settings, hooks, MCP servers, or `CLAUDE.md` or `AGENTS.md` instructions load from the clone. The Code Finder still reads the clone's `CLAUDE.md`, `AGENTS.md`, and ADRs as conventions.
- Rewrite its own `REVIEW.md` guidance. Finders use `REVIEW.md` from the PR's base revision, not from the proposed changes. A root file covers the whole repo; a nested file covers only changed paths in its directory and descendants. These files are review guidance, not agent definitions.
- Run a shell command outside a fixed set. Claude Code, running unattended, denies any command that needs approval. Read-only commands need none, and the review call's `acceptEdits` mode approves file edits and `mkdir`, `touch`, `rm`, `rmdir`, `mv`, `cp`, and `sed` inside the per-PR clone.
- Read your home directory, the daemon's files, or another PR's clone from a shell command, write in the clone, or reach the network. The roles' commands run in Claude Code's OS sandbox; without it, no review starts.
- Reach the App's token, which goes to one `gh` call at a time, never into the roles' environment.
- Plant files under the daemon's working-file names. The daemon deletes every `.pr-review-*` entry at the clone's root before it writes.

**What this does not protect against**

- Prompt injection. PR text can steer a role into a wrong or empty review. The limits above bound a role's actions, not its words.
- Changes inside the per-PR clone. In the review call, a steered role can overwrite files there with the Write tool, including the other role's output. The sandbox blocks shell writes, not the file tools.
- Reads outside the denied locations. A role's shell command can still read system paths like `/etc`.
- Linux. The sandbox is tested on macOS only.
- Disclosure to the model provider. The PR's files go to your agent CLI's provider, under your account's training settings.

The App holds the [five permissions](docs/github-app.md#steps) ([why Contents: write](docs/github-app.md#why-contents-needs-write-access)). Its private key stays on your machine.

Use "Report a vulnerability" on this repository's Security tab, not a public issue.

## Documentation

- [GitHub App](docs/github-app.md): registration and permissions.
- [Configuration](docs/configuration.md): settings and defaults.
- [Running](docs/running.md): requirements, the agent CLI and model, the `review` check, replies, background mode, one-shot commands, forking.
- [Troubleshooting](docs/troubleshooting.md): errors and fixes.
- [ADRs](docs/adr/): design decisions.

## License

[MIT](./LICENSE).
