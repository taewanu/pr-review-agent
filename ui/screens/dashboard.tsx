import React, { useState } from 'react';
import { Box, Text, useInput, useStdout } from 'ink';
import { Panel } from '../components/primitives.js';
import { useDashboard, type ReviewMode } from '../core/use-dashboard.js';
import { agentLabel } from '../domain/review.js';

export function Dashboard({ mode, onBack }: { mode: ReviewMode; onBack: () => void }) {
  const { state, logs, exitCode, now, stopping, stop } = useDashboard(mode);
  const [index, setIndex] = useState(0);
  const [showLogs, setShowLogs] = useState(false);
  const { stdout } = useStdout();
  useInput((input, key) => {
    if ((input === 'q' || key.escape) && !stopping) void stop().then(onBack);
    if (input === 'l') setShowLogs((s) => !s);
    if (key.rightArrow || key.downArrow) setIndex((i) => Math.min(i + 1, state.reviews.length - 1));
    if (key.leftArrow || key.upArrow) setIndex((i) => Math.max(0, i - 1));
  });
  const review = state.reviews[Math.max(0, Math.min(index, state.reviews.length - 1))];
  const route = review?.route;
  const tokens = review?.agents.reduce((sum, a) => sum + (a.tokens ?? 0), 0) ?? 0;
  const cost = review?.agents.reduce((sum, a) => sum + (a.cost ?? 0), 0) ?? 0;
  const height = Math.max(1, (stdout.rows || 24) - 20);
  const visibleAgents = Math.max(
    1,
    Math.floor(((stdout.rows || 24) - 18 - (showLogs ? 6 : 0)) / 2),
  );
  const rows = review?.agents.slice(-visibleAgents) ?? [];
  const status = stopping
    ? 'Stopping owned processes…'
    : exitCode === undefined
      ? 'Running'
      : `Stopped · exit ${exitCode}`;
  return (
    <Box flexDirection="column">
      <Text bold color="cyan">
        {mode.kind === 'demo'
          ? 'DEMO · no network calls, no settings changed'
          : mode.kind === 'watch'
            ? 'Live polling loop'
            : mode.dryRun
              ? 'Dry run · no review posted'
              : 'Live review · posts to GitHub'}
      </Text>
      <Text>
        {status} · {state.reviews.filter((r) => r.status === 'running').length} active reviews
      </Text>
      <Panel
        title={review ? `${review.label}  ·  ${review.status}` : 'Waiting for review activity'}
      >
        {!review && (
          <Text dimColor>
            {mode.kind === 'watch'
              ? 'Waiting for the next polling cycle. Press l for daemon output.'
              : 'Preparing the review. Press l for output and preflight errors.'}
          </Text>
        )}
        {review && (
          <>
            <Text>
              {route
                ? `Router: ${route.pr_kind} · ${route.risky ? 'risky' : 'standard'} · ${route.code_finder_models} Code Finder(s)`
                : 'Router: pending'}
            </Text>
            {route && (
              <Text dimColor>
                Intent Finder {route.run_intent_finder ? 'enabled' : 'skipped'} · Security Finder{' '}
                {route.run_security_finder ? 'enabled' : 'skipped'}
              </Text>
            )}
            {review.agents.length > rows.length && (
              <Text dimColor>
                {review.agents.length - rows.length} earlier agent calls hidden in this terminal
              </Text>
            )}
            {rows.map((a) => (
              <Box key={a.id} flexDirection="column">
                <Text
                  color={a.status === 'failed' ? 'red' : a.status === 'done' ? 'green' : 'cyan'}
                >
                  {a.status === 'running' ? '●' : a.status === 'done' ? '✓' : '×'}{' '}
                  {agentLabel(a.name)} · {a.status} ·{' '}
                  {Math.max(0, Math.floor((a.ended ?? now) - a.started))}s
                </Text>
                <Text dimColor>
                  {' '}
                  {a.model} ·{' '}
                  {a.tokens === undefined ? 'tokens —' : `${a.tokens.toLocaleString()} tokens`}
                  {a.cost === undefined ? '' : ` · $${a.cost.toFixed(3)}`}
                </Text>
              </Box>
            ))}
            <Text bold>
              {tokens.toLocaleString()} reported tokens · ${cost.toFixed(3)} reported cost
            </Text>
            <Text dimColor>
              Usage appears when each agent finishes; unavailable metrics stay —.
            </Text>
          </>
        )}
      </Panel>
      <Text wrap="truncate-end">
        {review?.message ?? state.messages.at(-1) ?? 'No activity yet.'}
      </Text>
      {state.reviews.length > 1 && (
        <Text dimColor>
          Review {Math.max(0, Math.min(index, state.reviews.length - 1)) + 1}/{state.reviews.length}{' '}
          · ←→ switch
        </Text>
      )}
      {(showLogs || (exitCode !== undefined && exitCode !== 0)) && (
        <Panel title="Daemon output">
          {logs.slice(-Math.max(2, Math.min(height, 8))).map((line, i) => (
            <Text key={i} wrap="truncate-end">
              {line}
            </Text>
          ))}
        </Panel>
      )}
      <Text dimColor>l output · q / Esc stop and go back · Ctrl+C quit</Text>
    </Box>
  );
}
