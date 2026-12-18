import { useState } from 'react';
import { Box, Text, useInput } from 'ink';
import { Panel, useTerminalSize } from '../components/primitives.js';
import { useDashboard, type ReviewMode } from '../core/use-dashboard.js';
import { currentActivity, elapsed, liveWorkflow } from '../domain/workflow.js';
import { costSummary } from '../domain/review.js';
import { latestPerPullRequest, reviewPage } from '../domain/review-list.js';
import { ReviewList } from './review-list.js';
import { diagramRows } from './workflow-diagram.js';

export function Dashboard({ mode, onBack }: { mode: ReviewMode; onBack: () => void }) {
  const { state, logs, exitCode, now, stopping, stop, steps, view, changeView, viewNotice } =
    useDashboard(mode);
  const [selectedLabel, setSelectedLabel] = useState<string>();
  const [openedId, setOpenedId] = useState<string>();
  const [showLogs, setShowLogs] = useState(false);
  const [offset, setOffset] = useState(0);
  const terminal = useTerminalSize();
  const reviews = latestPerPullRequest(state.reviews);
  const opened = state.reviews.find((review) => review.id === openedId);
  const showReviewList = reviews.length > 1 && !opened;
  const { index: selectedIndex } = reviewPage(reviews, selectedLabel, 1);
  const review = opened ?? reviews[0];
  const index = review ? state.reviews.indexOf(review) : 0;
  useInput((input, key) => {
    if (stopping) return;
    if (input === 'q' || key.escape) {
      if (key.escape && !showReviewList && reviews.length > 1) {
        setSelectedLabel(review?.label);
        setOpenedId(undefined);
      } else void stop().then(onBack);
      return;
    }
    if (input === 'l') setShowLogs((s) => !s);
    if (showReviewList) {
      const direction = key.downArrow ? 1 : key.upArrow ? -1 : 0;
      if (direction) {
        setSelectedLabel((label) => {
          const { index } = reviewPage(reviews, label, 1);
          return reviews[Math.max(0, Math.min(index + direction, reviews.length - 1))].label;
        });
      }
      if (key.return) {
        setOpenedId(reviews[selectedIndex].id);
        setOffset(0);
        changeView('diagram', false);
      }
      return;
    }
    if (input === 'v') {
      changeView(view === 'diagram' ? 'list' : 'diagram', true);
      setOffset(0);
    }
    if (state.reviews.length && (key.rightArrow || key.leftArrow)) {
      const next = Math.max(
        0,
        Math.min(index + (key.rightArrow ? 1 : -1), state.reviews.length - 1),
      );
      if (next !== index) setOpenedId(state.reviews[next].id);
      setOffset(0);
    }
    if (key.downArrow) setOffset((i) => Math.min(i + 1, maxOffset));
    if (key.upArrow) setOffset((i) => Math.max(0, Math.min(i, maxOffset) - 1));
  });
  const route = review?.route;
  const tokens = review?.agents.reduce((sum, a) => sum + (a.tokens ?? 0), 0) ?? 0;
  const displayLogs = showLogs || (exitCode !== undefined && exitCode !== 0);
  const logRows = Math.max(1, Math.min(3, terminal.rows - 20));
  const visibleSteps = Math.max(
    1,
    terminal.rows - (view === 'diagram' ? 15 : 17) - (displayLogs ? logRows + 3 : 0),
  );
  const workflow = review ? liveWorkflow(steps, review) : steps;
  const publishDetail =
    mode.kind === 'demo'
      ? 'combine findings · demo'
      : mode.kind === 'review' && mode.dryRun
        ? 'save .pr-review-payload.json'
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
  const header = (
    <>
      <Text bold color="cyan" wrap="truncate-end">
        {mode.kind === 'demo'
          ? 'DEMO · no network calls, no settings changed'
          : mode.kind === 'watch'
            ? 'Live polling loop'
            : mode.dryRun
              ? 'Dry run · no review posted'
              : 'Live review · posts to GitHub'}
      </Text>
      <Text wrap="truncate-end">
        {status} · {reviews.filter((r) => r.status === 'running').length} active reviews
      </Text>
    </>
  );
  const output = displayLogs && (
    <Panel title="Daemon output">
      {!logs.length && (
        <Text dimColor wrap="truncate-end">
          No daemon output yet.
        </Text>
      )}
      {logs.slice(-logRows).map((line, i) => (
        <Text key={i} wrap="truncate-end">
          {line}
        </Text>
      ))}
    </Panel>
  );
  if (showReviewList) {
    const height = Math.max(0, terminal.rows - 4);
    const logHeight = displayLogs && height >= logRows + 7 ? logRows + 3 : 0;
    return (
      <Box flexDirection="column" height={height < 2 ? height : undefined} overflow="hidden">
        {header}
        <ReviewList
          reviews={reviews}
          selectedLabel={selectedLabel}
          now={now}
          columns={Math.max(0, terminal.columns - 2)}
          height={Math.max(0, height - 2 - logHeight)}
        />
        {logHeight > 0 && output}
      </Box>
    );
  }
  return (
    <Box flexDirection="column">
      {header}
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
            {view === 'list' && (
              <Text wrap="truncate-end">
                {route
                  ? `Router: ${route.pr_kind} · ${route.risky ? 'risky' : 'standard'} · ${route.code_finder_models} Code Finder(s)`
                  : 'Router: pending'}
              </Text>
            )}
            {view === 'list' && route && (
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
            <Text bold wrap="truncate-end">
              Tokens {tokens.toLocaleString()} · Cost {costSummary(review.agents)}
            </Text>
            <Text dimColor wrap="truncate-end">
              Reported at call end; missing usage —.
            </Text>
          </>
        )}
      </Panel>
      <Text wrap="truncate-end">
        Latest: {review?.message ?? logs.at(-1) ?? state.messages.at(-1) ?? 'No activity yet.'}
      </Text>
      {state.reviews.length > 1 && (
        <Text dimColor wrap="truncate-end">
          Review {index + 1}/{state.reviews.length} · ←→ switch
          {reviews.length > 1 && ' · Esc pull requests'}
        </Text>
      )}
      {output}
      <Text dimColor wrap="truncate-end">
        {viewNotice ||
          'v list/diagram · ↑↓ scroll · ←→ reviews · l logs · q/Esc back · Ctrl+C quit'}
      </Text>
    </Box>
  );
}
