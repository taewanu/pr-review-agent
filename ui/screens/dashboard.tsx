import { useState } from 'react';
import { Box, Text, useInput } from 'ink';
import { Panel, useTerminalSize } from '../components/primitives.js';
import { useDashboard, type ReviewMode } from '../core/use-dashboard.js';
import { currentActivity, elapsed, liveWorkflow } from '../domain/workflow.js';
import { costSummary } from '../domain/review.js';
import { logPage } from '../domain/logs.js';
import { latestPerPullRequest, reviewPage } from '../domain/review-list.js';
import { buildWorkflowDiagram, diagramPage } from '../domain/workflow-diagram.js';
import { ReviewList } from './review-list.js';
import { diagramRows } from './workflow-diagram.js';
import { NavigationHints, workflowAndModels } from './navigation-hints.js';
import { DaemonOutput } from './daemon-output.js';
import { ReviewRail, reviewRailRows } from './review-rail.js';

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
  const { state, logs, exitCode, now, stopping, stop, steps, view, changeView, viewNotice } =
    dashboard;
  const [selectedLabel, setSelectedLabel] = useState<string>();
  const [openedId, setOpenedId] = useState<string>();
  const [showLogs, setShowLogs] = useState<boolean>();
  const [logCursor, setLogCursor] = useState<number>();
  const [offset, setOffset] = useState(0);
  const terminal = useTerminalSize();
  const attempts = state.reviews;
  const reviews = latestPerPullRequest(attempts);
  const opened = attempts.find((review) => review.id === openedId);
  const showReviewList = reviews.length > 1 && !opened;
  const { index: selectedIndex } = reviewPage(reviews, selectedLabel, 1);
  const review = opened ?? reviews[0];
  const index = review ? attempts.indexOf(review) : 0;
  const failed = exitCode !== undefined && exitCode !== 0;
  const displayLogs = showLogs ?? failed;
  const appRows = 4;
  const logHeight = Math.max(0, terminal.rows - appRows);
  const frameLogs = logHeight >= 6 && terminal.columns >= 32;
  const output = logPage(logs, logCursor, Math.max(1, logHeight - (frameLogs ? 5 : 3)));
  const status = stopping
    ? 'Stopping owned processes…'
    : exitCode === undefined
      ? 'Running'
      : `Stopped · exit ${exitCode}`;
  useInput((input, key) => {
    if (stopping) return;
    if (input === 'l' || (displayLogs && key.escape)) {
      setShowLogs(displayLogs ? (failed ? false : undefined) : true);
      setLogCursor(undefined);
      return;
    }
    if (displayLogs && input !== 'q') {
      if (key.end) setLogCursor(undefined);
      if (key.upArrow && output.start > logs.first) setLogCursor(output.start - 1);
      if (key.downArrow)
        setLogCursor(output.start + 1 >= output.tail ? undefined : output.start + 1);
      return;
    }
    if (input === 'q' || key.escape) {
      if (key.escape && !showReviewList && reviews.length > 1) {
        setSelectedLabel(review?.label);
        setOpenedId(undefined);
      } else void stop().then(onBack);
      return;
    }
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
    if (attempts.length > 1 && (key.rightArrow || key.leftArrow)) {
      const next = Math.max(0, Math.min(index + (key.rightArrow ? 1 : -1), attempts.length - 1));
      if (next !== index) {
        setOpenedId(attempts[next].id);
        setOffset(0);
      }
    }
    if (key.downArrow) setOffset((i) => Math.min(i + 1, maxOffset));
    if (key.upArrow) setOffset((i) => Math.max(0, Math.min(i, maxOffset) - 1));
  });
  if (displayLogs) {
    return (
      <DaemonOutput
        buffer={logs}
        page={output}
        height={logHeight}
        framed={frameLogs}
        status={status}
        following={logCursor === undefined}
      />
    );
  }
  const route = review?.route;
  const tokens = review?.agents.reduce((sum, a) => sum + (a.tokens ?? 0), 0) ?? 0;
  const showRail = attempts.length > 1 && terminal.columns >= 7;
  const narrow = terminal.columns < 74;
  const splitFooter = terminal.columns < 50;
  const compactFooterRows = splitFooter ? 2 : 1;
  // Leave one row beyond the app heading so Ink can redraw without scrolling.
  const resultsPath = mode.kind === 'watch' && mode.dryRun ? review?.dryRunResultsPath : undefined;
  const reviewRows = 5 + Number(Boolean(resultsPath)); // Borders, title, activity, and workflow controls.
  const detailRows = view === 'list' ? 4 : 2;
  const detailAndFooterRows = 2 + detailRows + 1 + (narrow ? compactFooterRows : 4);
  const minWorkflowRowsWithThumbnails = 14;
  const workflow = review ? liveWorkflow(steps, review) : steps;
  const publishDetail =
    mode.kind === 'demo'
      ? 'combine findings · demo'
      : mode.dryRun
        ? mode.kind === 'watch'
          ? 'save results without posting'
          : 'save .pr-review-payload.json'
        : 'combine findings & post review';
  const diagram =
    view === 'diagram'
      ? buildWorkflowDiagram(workflow, terminal.columns, now, route, publishDetail)
      : [];
  const totalRows = view === 'diagram' ? diagram.length : workflow.length;
  const showThumbnails =
    terminal.columns >= 28 &&
    terminal.rows >=
      appRows + reviewRows + detailAndFooterRows + reviewRailRows + minWorkflowRowsWithThumbnails;
  const sharedRows = appRows + reviewRows + (showRail ? (showThumbnails ? reviewRailRows : 1) : 0);
  const fullFixedRows = sharedRows + detailAndFooterRows;
  const compact = terminal.rows <= fullFixedRows;
  const fixedRows = compact ? sharedRows + 1 + compactFooterRows : fullFixedRows;
  const visibleSteps = Math.max(1, terminal.rows - fixedRows);
  const listMaxOffset = Math.max(0, totalRows - visibleSteps);
  const listStart = Math.min(offset, listMaxOffset);
  const { start, end, maxOffset } =
    view === 'diagram'
      ? diagramPage(diagram, offset, visibleSteps)
      : {
          start: listStart,
          end: Math.min(listStart + visibleSteps, totalRows),
          maxOffset: listMaxOffset,
        };
  const rows = workflow.slice(start, end);
  const shortBack = stopping
    ? 'Returning home…'
    : reviews.length > 1
      ? 'Esc PRs · q stop → home'
      : 'q/Esc stop → home';
  const header = (
    <>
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
        {!showReviewList && compact && ` · ${status}`}
      </Text>
      {(showReviewList || !compact) && (
        <Text wrap="truncate-end">
          {status} · {reviews.filter((r) => r.status === 'running').length} active reviews
        </Text>
      )}
    </>
  );
  if (showReviewList) {
    const height = Math.max(0, terminal.rows - appRows);
    return (
      <Box flexDirection="column" height={height < 2 ? height : undefined} overflow="hidden">
        {header}
        <ReviewList
          reviews={reviews}
          selectedLabel={selectedLabel}
          now={now}
          columns={Math.max(0, terminal.columns - 2)}
          height={Math.max(0, height - 2)}
        />
      </Box>
    );
  }
  return (
    <Box flexDirection="column">
      {header}
      {showRail && (
        <ReviewRail
          reviews={attempts}
          index={index}
          columns={terminal.columns - 2}
          steps={steps}
          publishDetail={publishDetail}
          showThumbnails={showThumbnails}
        />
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
            {resultsPath && <Text wrap="truncate-end">Dry-run results: {resultsPath}</Text>}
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
              Workflow · {view} · ↑↓ scroll · {end > start ? `${start + 1}–${end}` : '—'}/
              {totalRows}
            </Text>
            {view === 'diagram'
              ? diagramRows(diagram.slice(start, end))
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
            {view === 'diagram' && (end < totalRows || start > 0) && (
              <Text dimColor wrap="truncate-end">
                {end === start ? 'Enlarge terminal to see this section · ' : ''}
                {end < totalRows ? `↓ ${totalRows - end} more` : `↑ ${start} above`} · ↑↓ scroll
              </Text>
            )}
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
          Latest:{' '}
          {review?.message ?? logs.lines.at(-1) ?? state.messages.at(-1) ?? 'No activity yet.'}
        </Text>
      )}
      {compact || narrow ? (
        <>
          <Text dimColor wrap="truncate-end">
            {shortBack} · v view · l logs
            {!splitFooter && ` · ${workflowAndModels} on home`}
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
            {viewNotice || 'v list/diagram · ↑↓ scroll · l logs · Ctrl+C quit'}
          </Text>
          <NavigationHints
            back={
              stopping
                ? 'Returning home once the review stops…'
                : reviews.length > 1
                  ? 'Esc returns to pull requests. q stops reviews and returns home.'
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
