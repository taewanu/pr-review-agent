# Running the daemon

This page covers what the daemon needs, choosing the agent CLI and model, how a review runs, running on Codex or the Antigravity CLI, foreground and background operation, one-shot commands, replies to findings, and forking.

## Requirements

- **A machine that stays on.** macOS is the tested platform. CI runs the test suite on Linux. The foreground loop runs without `launchd`. Only background mode needs it.
- **Claude Code v2.1.281 or later**, as `claude` on your `PATH`, signed in. The daemon checks the version before each review. To review with the Codex or Antigravity CLI instead, see [Codex](#codex) or [Antigravity CLI](#antigravity-cli).
- **On Linux, `bubblewrap` and `socat`.** Claude Code's sandbox needs both there. On Ubuntu 26.04, Ubuntu's default AppArmor profile for `bwrap` stops agent shell commands from running in the sandbox, and the AppArmor fixes in Claude Code's sandboxing docs did not lift it in testing.
- **`gh`** ([GitHub CLI](https://cli.github.com/)), **`git`**, **`jq`**, **`openssl`**, and **`curl`** on your `PATH`. You do not need `gh auth login`. The daemon signs in as the App.
- **Python 3.13 or later**, with the dependencies in `pyproject.toml` installed in a virtual environment.
- **A GitHub App you register.** See [Register the GitHub App](github-app.md).

The daemon's scripts run the first `python3` on `PATH`. Create the virtual environment in the checkout with a Python 3.13 or later:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

`pip install -e .` installs Semgrep along with the Python dependencies. The daemon looks next to the Python executable, then in the checkout's `.venv/bin`, then on `PATH`. You do not need to install Semgrep separately. If you already set up the daemon, rerun the install command in your activated virtual environment.

Activate it with `source .venv/bin/activate` in each new shell before you run a daemon script. Homebrew's Python refuses `pip install` outside a virtual environment with `externally-managed-environment`. The `python3` that ships with macOS is 3.9.

If you use mise, `mise install` provides the Python 3.13 pinned in `mise.toml` instead, and you run `pip install -e .` and each daemon script under `mise exec --`.

## Choosing the agent CLI and model

Before a Claude review or a reply that needs a model, the daemon tests a file read in
an isolated workspace. A temporary server on `127.0.0.1` supplies one fixed Bash
command to the installed Claude CLI. The check uses a temporary home and a dummy key.
It sends no repository data and makes no paid request. Run `bash bin/setup-model.sh --check`
to test the configured workflow. If macOS refuses to start the sandbox, run the check
from a regular terminal outside the enclosing sandbox.

`bin/setup-model.sh` sets `REVIEW_HARNESS`, `REVIEW_MODEL`, and `REVIEW_EFFORT` in `.env`. It checks that the CLI is installed and signed in. For Claude Code it also checks the version; for Codex it checks that the `codex` it runs is the real binary, not a version-manager shim, and that it accepts every flag and config key the daemon sends; for the Antigravity CLI it checks the effort against the models `agy models` lists. Before asking whether to send test calls, the wizard lists every distinct provider and model that would receive "Reply with OK" and shows a data-use notice for each provider. The calls contain no repository code. It writes nothing unless every required check passes. `bash bin/setup-model.sh --help` lists every flag and exit status.

`run.sh` offers setup in a terminal when `REVIEW_HARNESS=` is empty in `.env` and no harness or model overrides are set. A manual `review-pr.sh` run in a terminal also offers setup when no review CLI is configured. Decline either offer to use Claude Code. Noninteractive runs skip the setup prompts. To open them yourself:

```bash
bash bin/setup-model.sh
```

After setup, run the same command in a terminal and choose which setting to change: harness, model, effort, or council. You can also re-run full setup. Changing the harness asks you to choose a model and only asks for effort if the existing effort is incompatible.

Set a role's effort with `--step-effort STEP LEVEL` or press `e` in [Workflow & models](tui.md). Use `--step-effort STEP ''` to restore inheritance. A role keeps its explicit effort when you change its model with `--step-model STEP MODEL` or reset the model with `--step-model STEP ''`.

By default, Finders use the workflow effort. Risk Check and Verifiers use low effort with `claude:haiku`, `codex:gpt-5.6-luna` or `agy:gemini-4-neon` on the configured CLI. Verifiers with explicit models inherit the workflow effort. Risk Check with an explicit model uses low for Claude, the workflow effort for a matching review model, and the CLI default otherwise.

Use Up/Down (or `j`/`k`) to move and Enter to select. The picker starts on the current value when it is still available. Colors appear only in a terminal with room for the picker; set `NO_COLOR` to turn them off. At the Code Finder council step, choose **Use only the review model**, **Keep the existing council** (if configured), or open the checklist to change it. In the checklist, use Space to select or deselect, `c` to add a custom model, and Enter to confirm. The numbers next to selected models show their order.

Without a large enough interactive terminal, fixed choices use plain numbered lists and Enter accepts the value shown in brackets. For the council, enter a comma-separated list of numbers or model names in order (for example, `4,2,codex:my-model`), or add them one at a time. Choose `keep` to retain an existing council, or `done` without adding any models to use only the review model. Setup shows a summary before saving.

If you press Ctrl-C or a setup prompt times out, setup can save a draft without changing `.env`. It saves progress once you've picked a harness or chosen a single setting to change, including any council picks. Run the same setup command for the same env file and choose **Resume** to continue, or **Start over** to discard the draft. The draft is private to your user in `~/.pr-review-agent` (or `PR_REVIEW_STATE_DIR`) and is removed when setup succeeds. Flag-driven commands and `--check` ignore it.

To configure setup without prompts, pass flags. With `codex` or `agy`, list the models first; each line is a model name, a tab, and the effort levels the model takes:

```bash
bash bin/setup-model.sh --list-models --harness codex
bash bin/setup-model.sh --harness codex --model <model>
```

`<model>` is a name from that list. With `claude`, `--model` takes any model name or alias Claude Code accepts; on initial Claude setup you can omit the model to use the daemon default. Once a harness is configured, flags write only the settings you pass: for example, `--effort high` or `--council-models <list>` leaves the harness and model unchanged. Switching harnesses requires `--model`. If the current effort is not compatible with the new model, pass a compatible `--effort <level>` in the same command. `--no-test-call` skips the test calls.

To check the current setting without changing it:

```bash
bash bin/setup-model.sh --check
```

It prints the CLI, model, effort, and any configured council, then one line per check, and exits non-zero if a check failed. Add `--test-call` to probe the default and each active model once per effort level. Only the first two council entries can run. Setup keeps extra entries but leaves them out of effort checks and probes.

Council members inherit `REVIEW_EFFORT` unless you set `--step-effort code` or `--step-effort code-2` with a level. You can mix `claude`, `codex`, and `agy`. Claude Code has no model catalog, so enter a name or alias to change its default. Pass `--council-models ''` to clear an existing council without prompts. With no council configured, the daemon runs one Code Finder on `REVIEW_MODEL` and logs a setup hint when the router asks for two.

### Quota fallback

Both live reviews and dry runs skip a quota-limited group until its reset, or for one hour if the reset is unknown. Codex, Gemini on agy, and other models on agy have separate timers. When a Code Finder hits its limit, a valid result from another Code Finder is enough to continue without another call.

Set `REVIEW_FALLBACK_MODELS` to an ordered, comma-separated list such as `codex:my-model,agy:gemini-my-model` to allow retries on the listed providers. Each provider you enable can receive review data and charge for usage. Leave it unset to disable retries.

A quota failure retries only the affected role, at most once per group. Retries use the fallback model's default effort because supported levels vary by model. Other errors do not trigger a provider switch. If a required role exhausts its options, polling defers that PR revision in the current mode while other reviews continue.

## How it works

Each polling cycle, the daemon lists open PRs on each watched repository. It skips drafts, PRs with the [opt-out label](configuration.md#skipping-a-single-pr), and commits it has already reviewed.

The daemon reviews each remaining PR in five steps.

1. Makes a per-PR clone.
2. Runs the first Code Finder on every PR. A risky path, Semgrep finding, or positive Risk Check also starts the Security Finder and the second Code Finder if configured. Risk Check reads only the numbered diff when the rules find no risk on a nonempty change that includes code. A failed or invalid check stops a bounded review; otherwise it logs a warning and adds no risk signal.
3. Filters low-confidence findings and runs one Verifier per Finder type with candidates. Verifiers run concurrently within the shared slot limit. Both Code Finders share a single Verifier so it can compare duplicates without seeing which model reported them. With two Code Finders the findings cap applies after verification.
4. Posts the remaining findings as one `COMMENT` review.
5. Concludes the `review` check ([ADR 0039](adr/0039-review-state-on-the-checks-row.md)).

Numbered diffs replace long SVG path coordinates with their character count until a script, CDATA section or gap in the diff makes the context uncertain. Each Verifier starts with the files named by its candidates and receives the entire numbered diff if any path is missing. In [bounded reviews](#bounded-exploration-and-selective-verification), Finders and Verifiers inspect source through read-only review tools instead of opening files in the clone. The daemon uses the original diff to place comments.

On later commits, the daemon reviews only the new changes. It resolves threads whose findings the new code fixed ([ADR 0017](adr/0017-commit-driven-thread-resolution.md)).

Role definitions come from `.claude/agents/` in the daemon's checkout, not from the per-PR clone ([ADR 0007](adr/0007-operator-bundled-agents.md)). To change how reviews behave, edit those files.

On both harnesses, the Code finder and the Verifier (editor) run without GitHub tokens, `gh`, or web tools. The daemon keeps PR claims outside the clone and supplies them to the Verifier only in its prompt, when there are intent findings to verify.

### Checking usage

The daemon appends one record per reported call to `usage-observations.jsonl` in the state directory (default `~/.pr-review-agent/`). Each record identifies the PR, commit, role, harness, model and dry-run status. It includes tool counts and the token counters the CLI supplied, without prompts, responses or tool arguments. Missing counters stay absent. Cache accounting varies by CLI, so compare runs with the same harness and avoid adding cache reads to the reported total.

To inspect local attempts without calling a model or GitHub, set `PR_URL` to the full pull request URL and run `python3 eval/review_usage.py "$PR_URL"`. Add `--sha` followed by a full commit SHA to narrow the report. Missing counters from older runs appear as `unavailable`.

Each attempt splits tool events into `read`, `search`, `shell` and `other`. Three counters overlap those categories. `repeat` counts subsequent requests with the same tool name and nonempty arguments. `reread` counts subsequent explicit reads of the same path, even across different line ranges. `context` counts explicit reads of files named `.pr-review-context.json`.

Codex reports shell commands and counts MCP calls under `other`. Only commands contribute to its repeat count. Shell commands can read files without exposing individual reads, so Codex file metrics are unavailable. Counts include failed agy steps. They cannot establish which requests were unnecessary or how many tokens a particular tool used.

## Codex

With `REVIEW_HARNESS=codex` in `.env`, agent calls default to the Codex CLI.

- **Requirements:** `codex` on your `PATH`, signed in, and `REVIEW_MODEL` set to a model Codex accepts. An unset or `claude-` model fails at startup. The daemon checks the CLI flags and reads a temporary file with the review sandbox profile before starting Codex. Neither check sends a model prompt.
- **Check sandbox access** with `python3 daemon/codex_exec.py check` from the repository root in the terminal that starts reviews. Exit code zero means both checks passed. On macOS, if `sandbox_apply: Operation not permitted` appears, rerun the check in a regular terminal outside the enclosing sandbox before starting reviews there. Keep the review sandbox enabled.
- **Cost:** Codex reports no dollar cost. The routing ledger and `eval/run_eval.py` show it as unknown, and `eval/run_eval.py --max-cost` refuses to run.
- **Roles:** each role runs as its own `codex exec` process, holding one slot of `CLAUDE_SLOT_POOL_SIZE`, instead of as a subagent of one session. Codex's own subagent tools are off.
- **Sandbox:** each role's shell commands can read the per-PR clone, the Codex install, and system paths, write nothing, and reach no network. The clone's skills, rules, and hooks do not load. The sandbox is tested with Codex 0.154.0 on macOS and on Ubuntu 26.04, where Codex runs the system's bubblewrap 0.11.1.
- **Your repo's `AGENTS.md`:** the review agent does not load it as instructions, because it comes from the PR's own head. The `code` role reads it, with `CLAUDE.md`, as your repo's conventions and judges the change against it.
- **Temp directories:** the sandbox denies `/tmp` and `/var/tmp` to every command, so the daemon refuses a per-PR clone under them. Where `mktemp` uses `/tmp`, as on Linux, set `TMPDIR` to a private directory outside the system directories and the Codex install, which the sandbox lets every command read.

## Antigravity CLI

With `REVIEW_HARNESS=agy` in `.env`, agent calls default to the Antigravity CLI (`agy`) instead of Claude Code. It is tested with agy 1.5.23 on macOS, and refuses to run elsewhere.

- **Requirements:** `agy` on your `PATH`, signed in via `agy login` (or `agy login --no-browser`) on 1.5.28 or later, or by running `agy` once on earlier versions. Set `REVIEW_MODEL` to a name from `bash bin/setup-model.sh --list-models --harness agy`. `agy models` lists one slug per model and effort, such as `gemini-4-hydrogen-high`; `REVIEW_MODEL` takes the name without the suffix, and `REVIEW_EFFORT` the level. An unset model fails at startup.
- **Cost:** agy reports no dollar cost, so it shows as unknown, as under Codex.
- **Setup check:** `bin/setup-model.sh` checks sign-in with `agy login --status` on 1.5.28 or later and uses `agy usage` on earlier versions.
- **Roles:** each role runs as its own `agy` process, holding one slot of `CLAUDE_SLOT_POOL_SIZE`.
- **Your agy settings:** each call runs with a private `HOME` that holds only a link to your login keychain, so none of your agy settings, permission rules, skills, hooks, or MCP servers load.
- **Sandbox:** the Code Finder, Security Finder, and Verifier use the built-in tools without shell commands. Other roles' shell commands can read the per-PR clone and system paths, write only a private temp directory, and reach no network; `/tmp` and `/var/tmp` are denied. The built-in file tools cannot write or read outside the clone, and the URL and MCP tools are denied.
- **Your repo's `AGENTS.md` and `GEMINI.md`:** agy loads them as instructions, along with the `.agents/` folder, whose hooks run outside its sandbox, and has no setting to stop it. Before each call the daemon removes `AGENTS.md`, `GEMINI.md`, `.agents/`, `.agent/`, `_agents/`, and `_agent/` from a private copy of the clone. Other harnesses still see the original checkout.
- **Temp directories:** as under Codex, the daemon refuses a per-PR clone under `/tmp` or `/var/tmp`.

## The `review` check

Each review concludes the `review` check:

- **failure** when a finding thread is open after the review.
- **success** when none is open, with "No findings open on this commit".
- **neutral** when the review stopped before reaching a verdict.

After the daemon answers replies, it brings the check and the status comment to the open finding threads, as long as the reviewed commit is still the PR's latest. Each is updated only if it differs, so a check left behind by an earlier failed update is repaired too. A thread resolved or reopened in the GitHub UI, with no reply, shows on both when the daemon next answers a reply or reviews a commit on the PR.

To block merges on the review, make `review` a required status check in the repository's branch protection.

## Replying to findings

The daemon answers any reply to a finding from a user who is not a bot, on the next polling cycle. It checks the reply against the file at the latest commit.

| Reply | Example | Reaction | Answer |
|---|---|---|---|
| Fix claim | "Done in `abc123`" | 👀 | confirms the fix or names the mismatch |
| Question or pushback | "This is a false positive" | 👀 | stands by the finding or withdraws it |
| Acknowledgment | "Thanks" | 👍 | none |

## Foreground

```bash
source .venv/bin/activate
bash daemon/run.sh
```

- **Stop:** press Ctrl-C. The loop exits and releases its lock.
- **Dry run:** choose **Start live reviews → Dry run · do not post** in the TUI, or run `bash daemon/run.sh --dry-run`. The loop uses the configured repos and concurrency, and removes each temporary checkout without posting to GitHub or handling replies. It leaves real review state unchanged and skips PRs with a saved dry-run result for their current head SHA.
- **Dry-run results:** open the PR in the dashboard or look for `Dry-run results:` in the log. The folder is `~/.pr-review-agent/dry-run-results/<owner>/<repo>/<PR>/<head SHA>/latest` (use `PR_REVIEW_STATE_DIR` to override `~/.pr-review-agent`). It holds `.pr-review-findings.json` and, when there are findings, `.pr-review-payload.json`. A successful rerun replaces both files for that SHA; a failed rerun leaves the previous result in place. Single-PR dry runs still keep their checkout.
- **Update:** stop it, run `git pull`, and start it again. A pull that changes only `daemon/poll.sh` or the review pipeline takes effect on the next polling cycle without a restart. `run.sh` starts `poll.sh` fresh each cycle.

Dry-run results also include nonempty stderr files from failed Finders. If a review fails before publishing, available Finder stderr goes into the sibling `latest-failed` folder without replacing `latest`.

One loop runs at a time. A second `run.sh` prints `another pr-review loop is already running` and exits.

## What a run looks like

In the terminal:

- `polling loop up (pid …, interval 300s, …)`: the loop started.
- `watched: <owner>/<repo> (app: <id>, …)`: your `.env` loaded.
- `reviewing: <pr-url> (HEAD <sha>)`: a review began.
- `cycle done · 1 repo · 1 reviewed`: the polling cycle finished.

On the pull request:

- A check named `review` appears while the review runs.
- A status comment from `<app-name>[bot]` names the commit under review. It then lists the findings and the commits reviewed.
- A review from `<app-name>[bot]` carries the findings inline.

If none of this happens, see [Troubleshooting](troubleshooting.md).

## Background (optional)

Background mode registers the daemon as a `launchd` job, which needs macOS. Run `install.sh` with the virtual environment active:

```bash
source .venv/bin/activate
bash bin/install.sh
```

This writes `~/Library/LaunchAgents/com.user.pr-review.plist` and starts the same `run.sh` loop. The job is a per-user LaunchAgent. It runs while you are logged in and starts again at login. `launchd` restarts the loop if it exits with an error. Output goes to `.daemon.log`.

The job keeps the `PATH` it was installed with. With the virtual environment active, that `PATH` starts with `.venv/bin`, so the job runs the same `python3`. With mise, run `mise exec -- bash bin/install.sh` instead. Re-run `install.sh` after changing your `PATH`.

To remove the job:

```bash
bash bin/uninstall.sh
```

This keeps the state in `~/.pr-review-agent/`.

Two limits:

- **Keep this checkout on `main`.** The job runs from this working tree, so switching branches changes the running daemon. Develop in a separate clone ([ADR 0011](adr/0011-foreground-first-operating-model.md)).
- **Shell variables do not reach the job.** It sees only `PATH`, `HOME`, and `.env`. Put settings in `.env` and keep the key at `~/.pr-review-agent/app.pem`.

Follow the log:

```bash
tail -f .daemon.log
```

Show the time since the last polling cycle started:

```bash
echo $(( $(date +%s) - $(cat ~/.pr-review-agent/daemon.heartbeat) ))s since last cycle
```

## One-shot commands

These run one step without the loop. `<pr-url>` is a full `https://github.com/<owner>/<repo>/pull/<number>` URL.

| Command | Does |
|---|---|
| `bash daemon/poll.sh` | one polling cycle |
| `bash daemon/review-pr.sh <pr-url>` | review one PR and post the result |
| `bash daemon/review-pr.sh --dry-run <pr-url>` | review one PR, post nothing |
| `bash daemon/reply-pr.sh <pr-url>` | answer pending replies on one PR |

`review-pr.sh` skips a commit it has already reviewed. `--dry-run` reviews it anyway and keeps the per-PR clone, whose path it prints. `--keep-scratch` keeps the per-PR clone on a normal run of either script. The clone sits alone in a directory of its own, so remove that parent directory, not only the clone.

When there are findings, `dryrun_payload=` and `dryrun_preview=` both point to `.pr-review-payload.json`, the rendered review body and inline comments. Live runs send that file to GitHub. File-level findings appear in the dry-run body instead of being posted separately. Use `dryrun_findings=` for the verified findings before placement, including on zero-finding runs.

### Replay a historical revision

`--at-sha` always keeps scratch and posts nothing. Supply the complete historical
head SHA and exactly one of the following. Do not use a moving branch as the base.

- **Code-only:** `bash daemon/review-pr.sh --at-sha "$HEAD" --base-sha "$BASE" "$PR_URL"`.
  Use the historical PR diff base (normally its merge-base commit). This compares
  the two pinned Git trees, loads base `REVIEW.md` and head conventions from them,
  and omits PR title, description, commit messages and linked issues. Intent is
  skipped. The daemon does not read the live PR to choose any replay input.
- **Frozen Intent:** `bash daemon/review-pr.sh --at-sha "$HEAD" --replay-snapshot snapshot.json "$PR_URL"`.
  Supply a trusted local archive of the PR text and linked issue text as of that
  head. Do not reconstruct it from today's PR or put expected findings in it.
  Version 1 snapshots are JSON objects with these fields:

  | Field | Value |
  |---|---|
  | `version` | `1` |
  | `repo`, `pr`, `head_sha` | Base repository (`owner/repo`), numeric PR number and full historical head SHA; must match the command |
  | `base_sha` | Full historical diff base SHA; must be an ancestor of the head |
  | `source` | Non-empty label identifying the archived evidence |
  | `title`, `body` | Archived PR text (use empty strings for empty fields) |
  | `linked_issues` | Archived issue objects with `repo`, numeric `number`, `title` and `body` (use `[]` for no issues) |

  The daemon reads commit messages from the pinned Git range, not the current
  PR commit list, and never fetches linked issues for replay. The snapshot binds
  inputs to the requested PR and commits; it cannot authenticate the archive's
  capture time. Invalid snapshots, unavailable Git objects or missing history
  stop the replay instead of falling back to live data.

You can prefix either invocation with the `--workflow-test` flag after the script
name. The kept checkout records the mode, commit IDs, provenance and omissions
in `.pr-review-replay.json`. Code-only results are not full-review or Intent
recall measurements. Both modes still use model quota in a configured checkout.

### Test the complete workflow on one PR

Run `bash daemon/review-pr.sh --workflow-test "$PR_URL"` from a configured checkout on macOS. Use the canonical GitHub PR URL without a trailing slash or query. This reads GitHub and uses model quota. It keeps the checkout and posts nothing. For a local test with simulated GitHub and model responses, run `python3 -m pytest -q tests/test_integrated_review.py`.

Both workflow commands use low effort, ignore saved model choices and disable quota fallbacks for this run. They leave setup and polling unchanged.

- Gemini Neon via `agy` gets the numbered diff for Risk Check when routing needs it. The workspace starts empty. The daemon requests tool restrictions and rejects reported tool activity.
- Codex Luna runs the first Code Finder, conditional Intent and Security Finders, and independent Verifiers. A risky change adds a second Code Finder on Codex Terra. Verifiers run only for remaining findings of their type.
- The preset requests sandboxed Serena lookup and logs the actual source of the index. `fallback` means only local results were available. Set `PRA_CONTEXT_MAP=select` for local indexing alone. The preset uses the project Python for review MCP, separate from Serena's environment. It ignores `PRA_MCP_PYTHON`.
- Verification defaults to `selective`. Set `PRA_BOUNDED_REVIEW=shadow` to measure proposed exclusions while retaining every verification batch. Both modes stop on missing or malformed Finder responses. Set `PRA_BOUNDED_REVIEW=off` to use the preset without bounded review.

The kept checkout contains `.pr-review-reflection.json` and `.pr-review-budget.json` alongside the dry-run results. The budget counts tool calls and returned bytes. Token totals include only reported usage. A small tool budget cannot guarantee a token ceiling.

**The preset's live command requires a separate invocation.** Run `bash daemon/review-pr.sh --workflow-live "$HEAD_SHA" "$PR_URL"` to use the preset and post a new review. Supply the full current PR head SHA. The daemon checks it before checkout, before publication and immediately before each review or file comment request. A mismatch stops remaining posts. Earlier comments, statuses and checks can remain. A push between the final read and the write can still make the pinned review outdated. Neither command accepts polling or incremental reviews. Only the test command accepts `--at-sha`. Omit both workflow flags to return to the configured workflow.

### Bounded exploration and selective verification

Live reviews, including polling, default to `PRA_BOUNDED_REVIEW=selective` when the configured harness is Codex or Antigravity CLI (`REVIEW_HARNESS=agy`, macOS, 1.6.0 or later) and their configured roles support bounded review. Configurations with a Claude role, a non-Gemini agy Risk Check, or a quota fallback that crosses harnesses keep the standard workflow unless you explicitly request bounded review. Bounded runs pin the PR head read at startup and recheck it before publishing and before each review or file comment request. Claude Code reviews are unchanged. Ordinary dry runs still default to the standard workflow; set `PRA_BOUNDED_REVIEW=selective` to preview the live behavior or `PRA_BOUNDED_REVIEW=shadow` to compare the local contradiction check with full verification.

To return to standard exploration and verification, set `PRA_BOUNDED_REVIEW=off` in `.env` or export it for the daemon. Unset `PRA_BOUNDED_DIFF` when opting out. Bounded review requires verification to be enabled, rejects unsupported role providers and does not fall back to unrestricted calls. It requires the project dependencies: the daemon prefers the checkout's `.venv/bin/python`, otherwise its current Python. Only a manual dry run without a workflow flag can override this with `PRA_MCP_PYTHON` set to the absolute path of an interpreter with `mcp==1.29.0`.

With `PR_URL` set to the full PR URL, check the tool environment first. The last command calls models and consumes quota.

```sh
.venv/bin/python -I daemon/review_mcp.py --help
python3 daemon/codex_exec.py check --bounded
PRA_BOUNDED_REVIEW=shadow bash daemon/review-pr.sh --dry-run "$PR_URL"
```

Risk Check receives the diff without source tools. Finders and Verifiers run in empty directories with shell access disabled. They share `PRA_REVIEW_MAX_CALLS` (8) and `PRA_REVIEW_MAX_BYTES` (16,384 UTF-8 bytes) across file reads, path lookup, literal search, patch lookups and caller pages. Retries count against the same limits. The limits cover returned source text. Prompts, model output, cached input and protocol overhead still consume tokens. Compare the tool report with [per-role usage](#checking-usage).

The bounded preflight checks the Codex arguments with an empty prompt and confirms that the CLI reports the shell and subagent features disabled. Standard reviews still require the sandboxed command probe. A bounded run rejects unexpected tool events and stops when required evidence is missing.

For `agy`, skip the Codex preflight command and select `REVIEW_HARNESS=agy` with a supported `REVIEW_MODEL`. A bounded agy run opens an empty workspace and loads only the review MCP server from its private HOME. The operator's MCP configuration is unchanged. Risk Check still has no tools and requires a Gemini model on agy; set `RISK_CHECK_MODEL=agy:<gemini-model>` if your primary model is not Gemini.

Code and Intent Finders start with the supplied evidence and request source for unresolved questions. Code Finders receive the numbered patch inline by default. They can read files, find paths and search code. A per-file diff tool remains available when the numbered patch omits SVG geometry. Other Finders and Verifiers retain per-file diff access.

Set `PRA_BOUNDED_DIFF=lookup` in a bounded review to compare patch delivery. Both modes include the same repository guidance. In lookup mode each Code Finder must fetch the numbered patch through `review_patch`, which counts against the shared limits. Setup rejects shortened patches and patches exceeding 8,192 bytes or the configured byte budget. Keep the commit, models and guidance fixed when comparing runs.

The Code Finder and its Verifier can establish a local defect with a valid input and an incorrect result. Claims about product impact require a traced caller. A bounded Intent decision must also quote a claim from the supplied PR text. A changed line alone cannot establish what the author promised.

When matching lines exceed 8 KiB, search returns just the file and line locations. Use `file_read` for the relevant ranges. If a search cannot return a complete result, the reviewer receives no fragment and must restrict its claims to evidence already available.

The initial numbered diff is separate from the shared tool budget. The `Bounded review` log shows its size as `patch_bytes`. Inline delivery preserves the numbered patch even above 16 KiB, so large patches can still consume substantial input tokens. Patch size never disables bounded exploration or selective verification. Above 64 KiB, the existing Risk Check size guard routes the change to Security without a model risk assessment.

If applicable head conventions exceed 16 KiB, setup stops before calling a model. Invalid requests, source errors and missing required patch or caller pages still stop the review. A fix check needs a complete HEAD file read before it can close a thread.

Optional file reads, path lookups, searches and supplemental file diffs stop at the shared limits. Code Finders still need the full patch, including any requested geometry omitted from the inline diff. If a result is partial or would exceed the remaining bytes, the tool withholds it. The attempt counts toward the call limit. Other roles can use the remaining capacity. Finders and Verifiers finish with the evidence they have and must omit unsupported claims.

The status comment names roles whose exploration was limited. Verified findings still post. Open threads still block merging, and a failed thread lookup still blocks the check. With no open threads, a limited review concludes neutral. Polling records the reviewed commit so a limit alone does not trigger a retry.

- `shadow` keeps all verification batches. The log compares proposed exclusions with findings the Verifier kept or merged. Agreement alone cannot establish correctness.
- `selective` applies those exclusions. Only a low-severity Code finding whose entire bold sentence claims the opposite of a uniquely quoted, newly added JavaScript or TypeScript Boolean constant can qualify. The finding must explicitly confirm that the changed line settles the claim. Risky changes, Security and Intent findings, uncertain claims and unmatched quotes retain independent verification. A model call is saved only when a whole batch becomes empty.

### Optional code locations

On macOS, a dry run automatically tries Serena when its Python executable is installed at `~/.local/share/pr-review-agent/serena/venv/bin/python`. Live reviews leave indexing off by default. Any explicit `PRA_CONTEXT_MAP` setting takes precedence. Use `0` to disable indexing or `1` to build only the local Tree-sitter index of possible callers, tests and callees.

In the activated virtual environment, install the optional parsers and preview the local index for the last commit without calling a model.

```sh
python3 -m pip install -e '.[context]'
patch_file="$(mktemp)"
git diff HEAD^ HEAD >"$patch_file"
python3 daemon/context_map.py . "$patch_file"
rm -f "$patch_file"
```

For a review, run `PRA_CONTEXT_MAP=1 bash daemon/review-pr.sh --dry-run "$PR_URL"` with the full PR URL in `PR_URL`. A dry run still consumes model tokens. Finder and Verifier prompts point to the same optional `.pr-review-context.json` in the clone. The file contains only names and locations from the checked-out Git revision. Each role can open the source independently, and the normal diff stays in place.

Set `PRA_CONTEXT_MAP=select` to give each Code Finder and the Code Verifier every caller and test location in the index. Each group lists the symbol, its definition, the kind of call, the file and the line numbers. Calls on the same line to different symbols stay separate. Add `--select` to the preview command to inspect the groups.

Up to 4 KiB of grouped locations goes directly into each code prompt. Larger lists go into `.pr-review-callers.jsonl`, one page per line. Standard reviews ask each code role to read every page but cannot confirm that it did. The daemon omits the optional navigation map if it exceeds 4 KiB in these modes.

Bounded reviews deliver large lists through `caller_locations(page)` instead. This also applies to local indexing with `PRA_CONTEXT_MAP=1` because bounded roles cannot open files directly. Before starting Finders, the daemon reserves calls and response bytes for each Code Finder's pages and any mandatory patch lookup. When another full set fits, it protects those pages for the Code Verifier too. Optional lookups and repeated reads can use only the remaining capacity. A Code Finder restoring omitted SVG coordinates can use the provisional Verifier reservation if needed. It cannot take another Finder's reserved pages. After the Finders finish, the daemon reserves pages only for a scheduled Code Verifier. If required pages cannot fit or go unread, the review remains incomplete. A page read confirms delivery only. It cannot establish that the model checked every call in source.

Set `PRA_CONTEXT_MAP=serena` to add Python and TypeScript call sites from Serena's SolidLSP. Pyright handles Python and TypeScript's native language server handles TS and TSX. Tree-sitter checks that each reference points at a call or JSX component before it enters the index. The local index still supplies possible calls, including aliases that Pyright can report only at their import. Both sources can miss calls or match unrelated symbols. Check the source even when the index is empty.

Install the tools outside any checkout under review. The commands below use a dedicated directory, a local Node executable on PATH and an active project environment with the context parsers. Set `PRA_SERENA_PATHS` to a colon-separated list of repository-relative import roots. This project's tests import modules from `daemon`. Omit the setting for projects that resolve imports from the root.

```sh
tools="$HOME/.local/share/pr-review-agent/serena"
uv venv "$tools/venv"
uv pip install --python "$tools/venv/bin/python" serena-agent
npm install --prefix "$tools" --ignore-scripts pyright typescript
export PRA_SERENA_PATHS=daemon
python3 daemon/context_map.py . <(git diff HEAD^ HEAD) --serena --sandbox --report
```

The diagram and list show the lookup outcome even after a review ends. The preview's `lookup` field reports the same result. A completed lookup can return zero callers. The outcome does not tell you whether a Finder used the returned locations.

| Outcome | Meaning |
| --- | --- |
| `serena` | Serena completed all eligible lookups. |
| `partial` | Some lookups failed or exceeded the definition limit. Local candidates remain available. |
| `fallback` | Serena could not complete any lookup. The review used local analysis. |
| `skipped` | No supported changed symbol qualified for Serena. |
| `local` | The review requested local analysis only. |
| `unavailable` | Indexing failed or timed out. The review continues without the map. The preview exits with an error. |

Previewing the index calls no model. The worker copies only committed, non-hidden Python, TS and TSX sources into temporary directories. It supplies its own configuration and runs preinstalled tools with a clean environment. Project-specific path aliases, dependency types and generated modules can therefore be missing.

Both dry and live reviews require the macOS sandbox for these workers. On unsupported hosts, failed launches or timeouts the affected language falls back to local selection. Check stderr for the number of definitions queried or an unavailable notice. A standalone preview without `--sandbox` starts the language servers with your account's permissions. Use that preview only on trusted code.

The two language workers run concurrently and query up to 12 changed definitions in total. A successful worker returns all references for syntax filtering. A response over 8 MiB triggers local fallback for that language. Each worker gets six seconds within the index timeout. Node limits its old generation to 384 MiB and Go targets 384 MiB of runtime memory. Neither sets a hard cap on total memory.

Tree-sitter finds named functions containing added lines or spanning a deletion in Python, Bash, JavaScript, TypeScript, JSX and TSX. The index resolves direct named relative imports in JavaScript and TypeScript, Python `from` imports and their aliases when the module and definition are unique. Other links use a unique name among the scanned files. Re-exports, dynamic calls and shadowed names can hide links or point to the wrong code. Files with parse errors contribute no local definitions. Intact call sites in such files can still corroborate language server references.

The scan prioritizes changed paths and reads up to 1,000 regular files, 256 KiB each and 8 MiB total. A Git tree listing over 8 MiB, missing parsers, an empty result or a 10-second timeout leaves the review without an index.

The same flag lets the Security Finder and its Verifier consult `.pr-review-semgrep.json` when the existing routing scan succeeds. The file holds up to 2 KiB of rule IDs, paths and the first added line in each matching range. No messages or code excerpts are copied. The index and the scan work independently. Neither changes which roles run or triggers another scan.

### Optional static correctness leads

Set `PRA_STATIC_TOOLS` to a comma-separated subset of `ruff,shellcheck,oxlint` to add local checks for Python, shell or JavaScript and TypeScript. The setting is off by default. Only Code Finders get the results. Routing and Verifier inputs stay the same. The daemon skips tools missing from its `PATH`.

```sh
PRA_STATIC_TOOLS=ruff,shellcheck,oxlint bash daemon/review-pr.sh --dry-run "$PR_URL"
```

Each tool runs once on copies of regular files from Git `HEAD` in a temporary directory with generated filenames. The scan uses a fixed set of rules and ignores repository configuration and plugins. It checks up to 50 relevant changed files of at most 256 KiB each and allows two seconds per tool. The prompt includes only `path:line rule` for added lines, up to 40 unique results and 1 KiB in total. Reviews continue if a tool fails.

## Forking

A fork posts under its own App. The review footer links to the page of the App the daemon signs in as. [Register your own App](github-app.md) and set `GITHUB_APP_ID`. Two Apps installed on one repository each post their own review on every PR.
