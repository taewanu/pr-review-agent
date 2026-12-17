import { useState } from 'react';
import { Box, Text, useInput } from 'ink';
import { Panel, useTerminalSize } from '../components/primitives.js';
import { useDashboard, type ReviewMode } from '../core/use-dashboard.js';
import { liveWorkflow } from '../domain/workflow.js';

export function Dashboard({ mode, onBack }: { mode: ReviewMode; onBack: () => void }) {
  const { state, logs, exitCode, now, stopping, stop, steps } = useDashboard(mode);
  const [index, setIndex] = useState(0);
  const [showLogs, setShowLogs] = useState(false);
  const [offset, setOffset] = useState(0);
  const terminal = useTerminalSize();
  useInput((input, key) => {
    if ((input === 'q' || key.escape) && !stopping) void stop().then(onBack);
    if (input === 'l') setShowLogs((s) => !s);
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
  const cost = review?.agents.reduce((sum, a) => sum + (a.cost ?? 0), 0) ?? 0;
  const displayLogs = showLogs || (exitCode !== undefined && exitCode !== 0);
  const logRows = Math.max(1, Math.min(3, terminal.rows - 20));
  const visibleSteps = Math.max(1, terminal.rows - 16 - (displayLogs ? logRows + 3 : 0));
  const workflow = review ? liveWorkflow(steps, review) : steps;
  const maxOffset = Math.max(0, workflow.length - visibleSteps);
  const start = Math.min(offset, maxOffset);
  const rows = workflow.slice(start, start + visibleSteps);
  const status = stopping
    ? 'Stopping owned processes…'
    : exitCode === undefined
      ? 'Running'
      : `Stopped · exit ${exitCode}`;
  return (
    <Box flexDirection="column">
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
        {status} · {state.reviews.filter((r) => r.status === 'running').length} active reviews
      </Text>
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
            <Text wrap="truncate-end">
              {route
                ? `Router: ${route.pr_kind} · ${route.risky ? 'risky' : 'standard'} · ${route.code_finder_models} Code Finder(s)`
                : 'Router: pending'}
            </Text>
            {route && (
              <Text dimColor wrap="truncate-end">
                Intent Finder {route.run_intent_finder ? 'enabled' : 'skipped'} · Security Finder{' '}
                {route.run_security_finder ? 'enabled' : 'skipped'}
              </Text>
            )}
            <Text dimColor wrap="truncate-end">
              Workflow · ↑↓ scroll · {start + 1}–{start + rows.length}/{workflow.length}
            </Text>
            {rows.map((step) => {
              const a = step.agent;
              return (
                <Text
                  key={step.id}
                  color={
                    step.status === 'failed'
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
                  {step.id === 'router'
                    ? 'no tokens'
                    : a?.tokens === undefined
                      ? 'tokens —'
                      : `${a.tokens.toLocaleString()} tokens`}
                  {' · '}
                  {step.model}
                  {a ? ` · ${Math.max(0, Math.floor((a.ended ?? now) - a.started))}s` : ''}
                </Text>
              );
            })}
            <Text bold wrap="truncate-end">
              Tokens {tokens.toLocaleString()} · Cost ${cost.toFixed(3)}
            </Text>
            <Text dimColor wrap="truncate-end">
              Reported at call end; missing usage —.
            </Text>
          </>
        )}
      </Panel>
      <Text wrap="truncate-end">
        {review?.message ?? state.messages.at(-1) ?? 'No activity yet.'}
      </Text>
      {state.reviews.length > 1 && (
        <Text dimColor wrap="truncate-end">
          Review {Math.max(0, Math.min(index, state.reviews.length - 1)) + 1}/{state.reviews.length}{' '}
          · ←→ switch
        </Text>
      )}
      {displayLogs && (
        <Panel title="Daemon output">
          {logs.slice(-logRows).map((line, i) => (
            <Text key={i} wrap="truncate-end">
              {line}
            </Text>
          ))}
        </Panel>
      )}
      <Text dimColor wrap="truncate-end">
        ↑↓ steps · ←→ reviews · l logs · q/Esc back · Ctrl+C quit
      </Text>
    </Box>
  );
}
