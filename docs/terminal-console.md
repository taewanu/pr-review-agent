# Terminal console

The optional console is a React + Ink frontend. It does not reimplement routing,
reviews, sandboxing, GitHub authentication, or config validation.

## Try it

With Node.js 22.13+ (or `mise install`) in this checkout:

```bash
npm ci
npm start -- --demo
```

The demo is an explicitly labeled replay through the same state reducer as live
reviews. It never starts a daemon, calls a provider, accesses GitHub, or changes
settings. Example model names and usage are illustrative, not model recommendations.

Run `npm start` for the home screen or `npm start -- setup` for setup prompts.
Use an interactive terminal; redirected stdin/stdout prints an actionable error.
Scripts and automation can keep using the existing bash entry points without Node.js.
`npm run build` also creates a runnable entry point at `ui/dist/cli.js`.

## Home screen

| Action | Behavior |
| --- | --- |
| Try the demo | Safe review replay; no accounts needed. |
| Start live reviews | Confirm before starting `daemon/run.sh`. Polls the repos in `.env` and posts reviews. |
| Review one pull request | Enter its GitHub URL, then choose dry run (default) or post. Both spend model usage. |
| Setup prompts | Edit CLI, model, effort, or the Code Finder council independently. |

Live reviews need the same GitHub App, CLI sign-in, Python environment, and sandbox
support as [the daemon](running.md). Activate your Python virtual environment before
starting the console. The console does not install or sign in to providers for you.

## Controls

| Key | Action |
| --- | --- |
| ↑ / ↓, Enter | Choose and confirm a menu item. Long model lists scroll. |
| ← / → in a review | Switch between concurrent/recent reviews. |
| `l` in a review | Toggle bounded daemon output. Failures open it automatically. |
| `q` / Esc in a review | Stop the console-owned process group, then return home. |
| Esc in setup | Back to the summary/home; cancel an active operation. |
| Ctrl+U in a text field | Clear the field. Backspace edits from the end. |
| Ctrl+C | Stop owned processes and exit. |

The dashboard adapts to terminal height; older calls are hidden when space is
limited. Usage totals still include them. Tokens and cost appear only when the CLI
reports them at the end of a call. Missing metrics are shown as unavailable, never
estimated. An interrupted call is not shown as successful.

## Setup prompts

Settings are read through `bin/console-settings.sh` using the daemon's existing
`.env` resolution, not by evaluating `.env` as shell code. Only the four model-setting
keys are returned. Exported settings still override `.env`; the console names them.

Changes are kept in a private, checkout-specific draft under `~/.pr-review-agent/`.
Returning to setup resumes accepted edits. The `.env` file changes only after
**Save settings…** and a final choice:

- **Save without test calls** (default).
- **Send test calls, then save**. Shows every selected destination and provider data
  notices before consent. The probe sends only `Reply with OK`, not repository code.

The existing `bin/setup-model.sh` flag API validates combinations and writes settings.
An invalid model/effort or failed probe leaves `.env` unchanged and keeps the draft.
An empty Claude model uses the daemon default; Codex and Antigravity need a model.
An empty council means use only the review model. For Codex/Antigravity, an explicit
**Discover available models** action asks the selected CLI for its catalog.

Restart a running daemon to apply settings. Clear exported overrides in your shell
if you want future reviews to use the saved values.

## Process ownership and progress feed

The console starts its own foreground loop/review and stops only that process group.
It does not attach to or stop a launchd daemon or an existing foreground loop. The
daemon's singleton and PR locks remain authoritative; an already-running loop is
reported in the output. Stop it separately before starting a loop in the console.
On shutdown, the console sends TERM for cleanup, escalating to KILL after five seconds.

`PRA_UI_EVENTS` opts a child daemon into a versioned JSON-lines feed in a private
temporary directory. Without it, no telemetry Python process is started. The feed
contains review/run IDs, final routing, agent start/end, numeric usage, and normal
daemon messages—not prompts, provider stream content, or credentials. Concurrent
writers append whole records; UI shutdown drains the feed and removes its directory.
A missing/closed feed cannot fail a review. GitHub output formats are unchanged.

## Engineering boundaries

| Directory | Responsibility | Allowed local dependencies |
| --- | --- | --- |
| `ui/domain` | Pure review state, setup arguments, demo events | Domain only |
| `ui/services` | Process groups, settings, private files, feed decoding | Services, domain |
| `ui/core` | React resource lifetimes and framework hooks | Core, services, domain |
| `ui/components` | Shared terminal controls | Components only |
| `ui/screens` | Presentation and user actions | Screens, components, core, domain |

ESLint rejects raw effects or OS/service imports in presentation code. An automated
normalized-import graph check rejects forbidden dependencies and cycles; strict
TypeScript checks every layer. Tests cover all 90 legal interleavings of three
Finder lifecycles, repeat events, concurrent runs of one PR, bounded history,
interruption, private feed cleanup, process termination, menu controls, and consent.

```bash
npm run check
mise exec -- pytest -q
mise exec -- pre-commit run --all-files
```
