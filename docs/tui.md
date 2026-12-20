# TUI

The optional TUI is a React + Ink frontend. It does not reimplement routing,
reviews, sandboxing, GitHub authentication, or config validation.

## Try it

With Node.js 22.13+ (or `mise install`) in this checkout:

```bash
npm ci
npm start -- --demo
```

The demo is an explicitly labeled replay of three concurrent PRs through the same
state reducer as live reviews. It never starts a daemon, calls a provider, accesses GitHub, or changes
settings. Example model names and usage are illustrative, not model recommendations.

Run `npm start` for the home screen or `npm start -- setup` to open
**Workflow and models** directly.
Use an interactive terminal; redirected stdin/stdout prints an actionable error.
Scripts and automation can keep using the existing bash entry points without Node.js.
`npm run build` also creates a runnable entry point at `ui/dist/cli.js`.

## Home screen

| Action | Behavior |
| --- | --- |
| Try the demo | Safe review replay; no accounts needed. |
| Start live reviews | Confirm before starting `daemon/run.sh`. Polls the repos in `.env` and posts reviews. |
| Review one pull request | Enter its GitHub URL, then choose dry run (default) or post. Both spend model usage. |
| Workflow and models | Edit CLI, model, effort, or the Code Finder council independently. |

Live reviews need the same GitHub App, CLI sign-in, Python environment, and sandbox
support as [the daemon](running.md). Activate your Python virtual environment before
starting the TUI. The TUI does not install or sign in to providers for you.

## Controls

| Key | Action |
| --- | --- |
| ↑ / ↓, Enter | Choose and confirm a menu item. Long model lists scroll. |
| ↑ / ↓, Enter in the PR overview | Select a PR and open its workflow diagram. |
| ← / → in a review | Switch between concurrent/recent reviews. |
| ↑ / ↓ in a review | Scroll the workflow steps. |
| `l` in a review | Toggle bounded daemon output. Failures open it automatically. |
| `v` in a review | Switch between the workflow diagram and detailed list. The last choice is remembered. |
| Esc in a workflow with multiple PRs | Return to the PR overview without stopping reviews. |
| `q` in a review, or Esc in the overview or a single-PR workflow | Stop the TUI-owned process group, then return home. Choose **Workflow and models** there to change models or the Code Finder council. |
| Esc in a home prompt | Return home. |
| Esc in **Workflow and models** | Return to the model picker, summary, or home, depending on the screen; cancel an active operation. |
| Ctrl+U in a text field | Clear the field. Backspace edits from the end. |
| Ctrl+C | Stop owned processes and exit. |

The dashboard shows a PR overview when multiple PRs are available. Each row
shows the PR, current stage, total elapsed time, and tokens reported so far.
The overview keeps recent completed reviews available to inspect. Enter always
opens the selected PR's diagram; the single-PR dashboard uses your saved workflow view.
The diagram
branches from Risk Check and Router into Code, Intent, and Security Finders,
each connected to its own Verifier. Skipped branches are dimmed. Wide terminals
show parallel columns; narrow terminals stack the branches. The list shows full
model names and per-call usage. Both views scroll and keep the current activity,
elapsed time, and latest per-review daemon message visible.

Preparation includes access checks, PR metadata, clone, checkout, and diff fetch.
These have their own statuses and elapsed times; no model or usage is attributed
to them. A failed or interrupted preparation step is never shown as successful.

The dashboard shows the same planned workflow as setup, with pending, running,
done, failed, skipped, or not-run states. Scroll when terminal height is limited.
Usage totals still include every call. Tokens and cost appear only when the CLI
reports them at the end of a call. Missing metrics are shown as unavailable, never
estimated. An interrupted call is not shown as successful.

Cost is `unknown` if any started model call has no reported cost, including
models without pricing. A known subtotal is labeled `reported`, never presented
as the full cost. A dash marks the initial cost until a call starts.

## Workflow and models

Settings are read through `bin/tui-settings.sh` using the daemon's existing
`.env` resolution, not by evaluating `.env` as shell code. Only model-setting keys
are returned. Exported settings still override `.env`; the TUI names them.

The diagram pairs each Finder with its Verifier. Use ↑/↓ to move from Risk Check
through a branch and ←/→ to switch branches. Press Enter to pick a model or
`[` and `]` to cycle through choices. A check mark shows an assigned model, an
asterisk marks a draft change and the arrow shows keyboard focus. Router and
Publish use no model.

Press `e` on a role in the diagram or list to set its reasoning effort.
The brackets beside each model show its effective level. **Inherit** restores
the level shown beside that option. **auto** lets the CLI choose.
Each Code Finder keeps its effort by position when you reorder the council.

The picker opens on **✓ current**. Pressing Enter there keeps the assignment
and its inheritance unchanged. **Workflow default** is the shared model.
**Step default** marks a different model inherited by that step. **In use ×N**
counts configured roles, including conditional roles, and excludes unused
council entries. A Code Finder cannot reuse another council member's model.

Press `d` for defaults, `c` for the Code Finder council, or `s` to review changes
before saving. Press `v` to switch between the diagram and list. Terminals smaller
than 78 columns or 24 rows and screen readers use the list. In the list, ↑/↓
selects a setting and ←/→ cycles its value.

Finders inherit the review model unless overridden. Risk Check and the Verifiers
default to Haiku on Claude, Luna on Codex, and Gemini Neon on Antigravity at low
effort. Changing one Code Finder affects only that council member.

The first Code Finder reviews every PR. When a path rule, Semgrep, or Risk Check
detects risk, the router also selects Security Finder and a second Code Finder
if configured. A diff too large for Risk Check triggers Security Finder on its
own. One Code Verifier checks the combined findings. Further council members
appear as **unused** in the council editor and list.

The same settings are scriptable, for example:

```bash
bash bin/setup-model.sh --step-effort code medium --step-effort verifier-code low --no-test-call
bash bin/setup-model.sh --step-effort code '' --no-test-call
```

Both `--step-model` and `--step-effort` accept `risk-check`, `intent`, `security`,
`verifier-code`, `verifier-intent` and `verifier-security`. For Code Finders, use
`--step-effort code` or `--step-effort code-2` followed by the level, and choose
models with `--model` or `--council-models`. An empty value clears an override.
Unknown steps or malformed targets leave `.env` untouched.

Changes are kept in a private, checkout-specific draft under `~/.pr-review-agent/`.
Returning to setup resumes accepted edits. The `.env` file changes only after
**Save settings…** and a final choice:

- **Save without test calls** (default).
- **Send test calls, then save**. Setup shows the destinations and provider data
  notices before consent. Each distinct CLI, model and effort combination gets
  one `Reply with OK` prompt. Probes send no repository code.

The existing `bin/setup-model.sh` flag API validates combinations and writes settings.
An invalid model/effort or failed probe leaves `.env` unchanged and keeps the draft.
An empty Claude model uses the daemon default; Codex and Antigravity need a model.
An empty council means use only the review model. Setup lists both Codex and
Antigravity models in the background, even when the workflow uses just one CLI.
Listing models sends no review prompt. If a catalog is unavailable, choose the
CLI and refresh its list or enter a model name. Claude CLI models require manual
entry unless already configured.

New reviews read the saved settings. Active calls keep their original model;
clear exported overrides in your shell to use the saved values. Restart a TUI
review view to refresh pending-step model labels after editing `.env` elsewhere;
running/completed steps always display the model reported by their actual call.

## Process ownership and progress feed

The TUI starts its own foreground loop/review and stops only that process group.
It does not attach to or stop a launchd daemon or an existing foreground loop. The
daemon's singleton and PR locks remain authoritative; an already-running loop is
reported in the output. Stop it separately before starting a loop in the TUI.
On shutdown, the TUI sends TERM for cleanup, escalating to KILL after five seconds.

`PRA_UI_EVENTS` opts a child daemon into a versioned JSON-lines feed in a private
temporary directory. Without it, the daemon skips UI events. The feed
contains review/run IDs, preparation phase start/end, final routing, agent start/end, numeric usage, and normal
daemon messages. It excludes prompts, provider stream content, and credentials. Concurrent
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
