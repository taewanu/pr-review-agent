import type { ProgressEvent } from './review.js';

const review = 'example/payments#42';
const steps: Omit<ProgressEvent, 'time' | 'version' | 'review'>[] = [
  { event: 'review-start', message: 'DEMO · no GitHub or model calls' },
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
  { event: 'message', message: 'Demo complete · a real run would now publish its review' },
  { event: 'review-end', code: 0 },
];

export const demoEvents = (start: number): ProgressEvent[] =>
  steps.map((step, i) => ({
    ...step,
    version: 1,
    review,
    time: start + i * 0.6,
  }));
