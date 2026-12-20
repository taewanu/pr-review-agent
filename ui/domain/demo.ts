import type { ProgressEvent } from './review.js';

const review = 'example/payments#42';
export const demoIntervalMs = 600;
const steps: Omit<ProgressEvent, 'time' | 'version' | 'review'>[] = [
  { event: 'review-start', message: 'DEMO · no GitHub or model calls' },
  { event: 'phase-start', name: 'preflight', message: 'Checking review CLI and GitHub App access' },
  { event: 'phase-end', name: 'preflight', code: 0 },
  {
    event: 'phase-start',
    name: 'metadata',
    message: 'Reading PR metadata and checking the review lock',
  },
  { event: 'phase-end', name: 'metadata', code: 0 },
  { event: 'phase-start', name: 'clone', message: 'Cloning the PR repository' },
  { event: 'message', message: 'Clone in progress · shallow repository fetch' },
  { event: 'message', message: 'Clone in progress · receiving repository objects' },
  { event: 'phase-end', name: 'clone', code: 0 },
  { event: 'phase-start', name: 'checkout', message: 'Fetching and checking out the PR commit' },
  { event: 'phase-end', name: 'checkout', code: 0 },
  { event: 'phase-start', name: 'diff', message: 'Fetching the PR diff' },
  { event: 'phase-end', name: 'diff', code: 0 },
  {
    event: 'agent-start',
    name: 'risk-check',
    id: 'risk',
    model: 'example-small',
    harness: 'claude',
  },
  { event: 'agent-end', name: 'risk-check', id: 'risk', code: 0, tokens: 840, cost: 0.002 },
  {
    event: 'route',
    route: {
      pr_kind: 'code',
      risky: true,
      code_finder_models: 2,
      run_intent_finder: true,
      run_security_finder: true,
    },
  },
  { event: 'agent-start', name: 'code', id: 'code', model: 'example-model-a', harness: 'claude' },
  { event: 'agent-start', name: 'code-2', id: 'code2', model: 'example-model-b', harness: 'codex' },
  {
    event: 'agent-start',
    name: 'intent',
    id: 'intent',
    model: 'example-model-a',
    harness: 'claude',
  },
  {
    event: 'agent-start',
    name: 'security',
    id: 'security',
    model: 'example-model-a',
    harness: 'claude',
  },
  { event: 'agent-end', name: 'code', id: 'code', code: 0, tokens: 18200, cost: 0.12 },
  { event: 'agent-end', name: 'intent', id: 'intent', code: 0, tokens: 7200, cost: 0.06 },
  { event: 'agent-end', name: 'code-2', id: 'code2', code: 0, tokens: 16400 },
  { event: 'agent-end', name: 'security', id: 'security', code: 0, tokens: 11400, cost: 0.08 },
  { event: 'message', message: 'Verifying each Finder’s batch independently' },
  {
    event: 'agent-start',
    name: 'verifier-code',
    id: 'verify0',
    model: 'example-model-a',
    harness: 'claude',
  },
  { event: 'agent-end', name: 'verifier-code', id: 'verify0', code: 0, tokens: 6100, cost: 0.04 },
  {
    event: 'agent-start',
    name: 'verifier-intent',
    id: 'verify1',
    model: 'example-model-a',
    harness: 'claude',
  },
  { event: 'agent-end', name: 'verifier-intent', id: 'verify1', code: 0, tokens: 3900, cost: 0.03 },
  {
    event: 'agent-start',
    name: 'verifier-security',
    id: 'verify2',
    model: 'example-model-a',
    harness: 'claude',
  },
  {
    event: 'agent-end',
    name: 'verifier-security',
    id: 'verify2',
    code: 0,
    tokens: 4100,
    cost: 0.03,
  },
  {
    event: 'phase-start',
    name: 'publish',
    message: 'Combining verified findings (demo · nothing posted)',
  },
  { event: 'phase-end', name: 'publish', code: 0 },
  { event: 'message', message: 'Demo complete · a real run would now publish its review' },
  { event: 'review-end', code: 0 },
];

export const demoEvents = (start: number): ProgressEvent[] =>
  steps.map((step, i) => ({
    ...step,
    version: 1,
    review,
    time: start + (i * demoIntervalMs) / 1000,
  }));

export function concurrentDemoFrames(start: number): ProgressEvent[][] {
  const frames: ProgressEvent[][] = [];
  const schedules = [
    { label: review, delay: 0, usage: 1 },
    { label: 'example/web#108', delay: 4, usage: 0.75 },
    { label: 'example/platform#7', delay: 9, usage: 1.2 },
  ];
  for (const { label, delay, usage } of schedules) {
    demoEvents(start + (delay * demoIntervalMs) / 1000).forEach((event, i) => {
      (frames[delay + i] ??= []).push({
        ...event,
        review: label,
        tokens: event.tokens === undefined ? undefined : Math.round(event.tokens * usage),
        cost: event.cost === undefined ? undefined : event.cost * usage,
      });
    });
  }
  return frames;
}
