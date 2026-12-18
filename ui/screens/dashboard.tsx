import { useState } from 'react';
import { Box, Text, useInput } from 'ink';
import { Panel, useTerminalSize } from '../components/primitives.js';
import { useDashboard, type ReviewMode } from '../core/use-dashboard.js';
import { currentActivity, elapsed, liveWorkflow } from '../domain/workflow.js';
import { costSummary } from '../domain/review.js';
import { diagramRows } from './workflow-diagram.js';
import { NavigationHints, workflowAndModels } from './navigation-hints.js';

export function Dashboard({ mode, onBack }: { mode: ReviewMode; onBack: () => void }) {
  return <DashboardView mode={mode} onBack={onBack} dashboard={useDashboard(mode)} />;
}

export function DashboardView({
  mode,
  onBack,
  dashboard,
}: {
  mode: ReviewMode;
  onBack: () => void;
  dashboard: ReturnType<typeof useDashboard>;
}) {
  const { state, logs, exitCode, now, stopping, stop, steps, view, toggleView, viewNotice } =
    dashboard;
  const [index, setIndex] = useState(0);
  const [showLogs, setShowLogs] = useState(false);
  const [offset, setOffset] = useState(0);
  const terminal = useTerminalSize();
  useInput((input, key) => {
    if ((input === 'q' || key.escape) && !stopping) void stop().then(onBack);
    if (input === 'l') setShowLogs((s) => !s);
    if (input === 'v') {
      toggleView();
      setOffset(0);
    }
    if (key.rightArrow) {
      setIndex((i) => Math.min(i + 1, state.reviews.length - 1));
      setOffset(0);
    }
    if (key.leftArrow) {
      setIndex((i) => Math.max(0, i - 1));
      setOffset(0);
    }
    if (key.downArrow) setOffset((i) => Math.min(i + 1, maxOffset));
    if (key.upArrow) setOffset((i) => Math.max(0, Math.min(i, maxOffset) - 1));
  });
  const review = state.reviews[Math.max(0, Math.min(index, state.reviews.length - 1))];
  const route = review?.route;
  const tokens = review?.agents.reduce((sum, a) => sum + (a.tokens ?? 0), 0) ?? 0;
  const canSwitchReviews = state.reviews.length > 1;
  const displayLogs = showLogs || (exitCode !== undefined && exitCode !== 0);
  const output = logs.slice(-Math.max(1, Math.min(3, terminal.rows - 20)));
  const narrow = terminal.columns < 74;
  const splitFooter = terminal.columns < 50;
  const compactFooterRows = splitFooter ? 2 : 1;
  // Leave one row beyond the app heading so Ink can redraw without scrolling.
  const appRows = 4;
  const reviewRows = 5; // Borders, title, current activity, and workflow controls.
  const sharedRows = appRows + reviewRows + Number(canSwitchReviews);
  const detailRows = view === 'list' ? 4 : 2;
  const compactOutputRows = displayLogs ? 1 + output.length : 0;
  const fullOutputRows = compactOutputRows + (displayLogs ? 2 : 0);
  const fullFixedRows =
    sharedRows + 2 + detailRows + 1 + fullOutputRows + (narrow ? compactFooterRows : 4);
  const compact = terminal.rows <= fullFixedRows;
  const fixedRows = compact
    ? sharedRows + 1 + compactOutputRows + compactFooterRows
    : fullFixedRows;
  const visibleSteps = Math.max(1, terminal.rows - fixedRows);
  const workflow = review ? liveWorkflow(steps, review) : steps;
  const publishDetail =
    mode.kind === 'demo'
      ? 'combine findings · demo'
      : mode.dryRun
        ? mode.kind === 'watch'
          ? 'render preview without posting'
          : 'save .pr-review-payload.json'
        : 'combine findings & post review';
  const diagram =
    view === 'diagram' ? diagramRows(workflow, terminal.columns, now, route, publishDetail) : [];
  const totalRows = view === 'diagram' ? diagram.length : workflow.length;
  const maxOffset = Math.max(0, totalRows - visibleSteps);
  const start = Math.min(offset, maxOffset);
  const rows = workflow.slice(start, start + visibleSteps);
  const status = stopping
    ? 'Stopping owned processes…'
    : exitCode === undefined
      ? 'Running'
      : `Stopped · exit ${exitCode}`;
  const shortBack = stopping ? 'Returning home…' : 'q/Esc stop → home';
  const shortControls = 'v view · l logs · ↑↓ scroll';
  const logLines = output.map((line, i) => (
    <Text key={i} wrap="truncate-end">
      {line}
    </Text>
  ));
  return (
    <Box flexDirection="column">
      <Text bold color="cyan" wrap="truncate-end">
        {mode.kind === 'demo'
          ? 'DEMO · no network calls, no settings changed'
          : mode.kind === 'watch'
            ? mode.dryRun
              ? 'Live polling loop · dry run · nothing posted to GitHub'
              : 'Live polling loop'
            : mode.dryRun
              ? 'Dry run · no review posted'
              : 'Live review · posts to GitHub'}
        {compact && ` · ${status}`}
      </Text>
      {!compact && (
        <Text wrap="truncate-end">
          {status} · {state.reviews.filter((r) => r.status === 'running').length} active reviews
        </Text>
      )}
      <Panel
        title={review ? `${review.label}  ·  ${review.status}` : 'Waiting for review activity'}
      >
        {!review && (
          <Text dimColor wrap="truncate-end">
            {mode.kind === 'watch'
              ? 'Waiting for the next polling cycle. Press l for daemon output.'
              : 'Preparing the review. Press l for output and preflight errors.'}
          </Text>
        )}
        {review && (
          <>
            <Text bold color="cyan" wrap="truncate-end">
              Now: {currentActivity(review, now)}
            </Text>
            {!compact && view === 'list' && (
              <Text wrap="truncate-end">
                {route
                  ? `Router: ${route.pr_kind} · ${route.risky ? 'risky' : 'standard'} · ${route.code_finder_models} Code Finder(s)`
                  : 'Router: pending'}
              </Text>
            )}
            {!compact && view === 'list' && route && (
              <Text dimColor wrap="truncate-end">
                Intent Finder {route.run_intent_finder ? 'enabled' : 'skipped'} · Security Finder{' '}
                {route.run_security_finder ? 'enabled' : 'skipped'}
              </Text>
            )}
            <Text dimColor wrap="truncate-end">
              Workflow · {view} · ↑↓ scroll · {start + 1}–
              {Math.min(start + visibleSteps, totalRows)}/{totalRows}
            </Text>
            {view === 'diagram'
              ? diagram.slice(start, start + visibleSteps)
              : rows.map((step) => {
                  const a = step.agent;
                  const activity = step.phase ?? a;
                  const inactive = step.status === 'skipped' || step.status === 'not run';
                  return (
                    <Text
                      key={step.id}
                      color={
                        inactive
                          ? '#808080'
                          : step.status === 'failed'
                            ? 'red'
                            : step.status === 'done'
                              ? 'green'
                              : step.status === 'running'
                                ? 'cyan'
                                : undefined
                      }
                      wrap="truncate-end"
                    >
                      {step.status === 'running' ? '●' : step.status === 'done' ? '✓' : '·'}{' '}
                      {step.label} · {step.status} ·{' '}
                      {step.id === 'router' || step.id.startsWith('phase-')
                        ? 'no tokens'
                        : a?.tokens === undefined
                          ? 'tokens —'
                          : `${a.tokens.toLocaleString()} tokens`}
                      {' · '}
                      {step.model}
                      {activity ? ` · ${elapsed(activity, now)}s` : ''}
                    </Text>
                  );
                })}
            {!compact && (
              <>
                <Text bold wrap="truncate-end">
                  Tokens {tokens.toLocaleString()} · Cost {costSummary(review.agents)}
                </Text>
                <Text dimColor wrap="truncate-end">
                  Reported at call end; missing usage —.
                </Text>
              </>
            )}
          </>
        )}
      </Panel>
      {!compact && (
        <Text wrap="truncate-end">
          Latest: {review?.message ?? logs.at(-1) ?? state.messages.at(-1) ?? 'No activity yet.'}
        </Text>
      )}
      {canSwitchReviews && (
        <Text dimColor wrap="truncate-end">
          Review {Math.max(0, Math.min(index, state.reviews.length - 1)) + 1}/{state.reviews.length}{' '}
          · ←→ switch
        </Text>
      )}
      {displayLogs &&
        (compact ? (
          <>
            <Text bold wrap="truncate-end">
              Daemon output
            </Text>
            {logLines}
          </>
        ) : (
          <Panel title="Daemon output">{logLines}</Panel>
        ))}
      {compact || narrow ? (
        <>
          <Text dimColor wrap="truncate-end">
            {shortBack}
            {!splitFooter && ` · ${workflowAndModels} on home`}
            {' · '}
            {shortControls}
          </Text>
          {splitFooter && (
            <Text dimColor wrap="truncate-end">
              Home → {workflowAndModels}
            </Text>
          )}
        </>
      ) : (
        <>
          <Text dimColor wrap="truncate-end">
            {viewNotice || 'v list/diagram · ↑↓ scroll · ←→ reviews · l logs · Ctrl+C quit'}
          </Text>
          <NavigationHints
            back={
              stopping
                ? 'Returning home once the review stops…'
                : 'q/Esc stops the review and returns home.'
            }
            settings="via-home"
            showSetupCommand
          />
        </>
      )}
    </Box>
  );
}
