import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  agentLabel,
  clean,
  costSummary,
  emptyState,
  interruptReviews,
  parseEvent,
  reduceEvent,
  type ProgressEvent,
} from '../domain/review.js';
import { demoEvents } from '../domain/demo.js';

const event = (extra: Partial<ProgressEvent>): ProgressEvent => ({
  version: 1,
  time: 1,
  event: 'message',
  review: 'a/repo#1',
  ...extra,
});

test('unknown model prices remain unknown and a reported zero stays zero', () => {
  let state = emptyState();
  assert.equal(costSummary([]), '—');
  for (const [id, harness, model, tokens] of [
    ['risk', 'agy', 'gemini-4-neon', 393869],
    ['code', 'codex', 'gpt-6.2-sol', 1000000],
  ] as const) {
    state = reduceEvent(state, event({ event: 'agent-start', id, harness, model }));
    state = reduceEvent(state, event({ event: 'agent-end', id, code: 0, tokens }));
  }
  assert.equal(costSummary(state.reviews[0].agents), 'unknown');
  state = reduceEvent(state, event({ event: 'agent-end', id: 'risk', cost: 0.25 }));
  assert.equal(costSummary(state.reviews[0].agents), 'unknown ($0.250 reported)');
  state = reduceEvent(state, event({ event: 'agent-end', id: 'code', cost: 0 }));
  assert.equal(costSummary(state.reviews[0].agents), '$0.250');
  state = reduceEvent(state, event({ event: 'agent-end', id: 'risk', cost: 0 }));
  assert.equal(costSummary(state.reviews[0].agents), '$0.000');
});

test('invalid or future event shapes cannot reach the renderer', () => {
  for (const value of [
    null,
    [],
    {},
    { version: 2 },
    { ...event({}), tokens: -1 },
    { ...event({}), message: {} },
    { ...event({}), time: '1' },
    { ...event({}), event: 'future' },
    { ...event({}), event: 'context', name: 'caller-found' },
    { ...event({}), route: { pr_kind: {} } },
    { ...event({}), route: { risky: 'true' } },
    { ...event({}), route: { code_finder_models: -1 } },
  ]) {
    assert.equal(parseEvent(JSON.stringify(value)), undefined);
  }
  assert.equal(parseEvent('{partial'), undefined);
  assert.deepEqual(parseEvent(JSON.stringify(event({}))), event({}));
});

test('context lookup outcome persists on its review attempt', () => {
  for (const outcome of ['serena', 'partial', 'fallback', 'local', 'skipped', 'unavailable']) {
    let state = reduceEvent(emptyState(), event({ event: 'review-start' }));
    state = reduceEvent(state, event({ event: 'context', name: outcome }));
    state = reduceEvent(state, event({ event: 'review-end', code: 0 }));
    assert.equal(state.reviews[0].contextOutcome, outcome);
  }
  const oldReview = reduceEvent(emptyState(), event({ event: 'review-start' }));
  assert.equal(oldReview.reviews[0].contextOutcome, undefined);
});

test('concurrent runs of the same PR do not reset one another', () => {
  let state = emptyState();
  for (const run of ['100', '200'])
    state = reduceEvent(state, event({ event: 'review-start', run }));
  state = reduceEvent(state, event({ event: 'review-end', run: '200', code: 0 }));
  assert.deepEqual(
    state.reviews.map((r) => r.status),
    ['running', 'done'],
  );
  assert.equal(state.reviews[0].label, 'a/repo#1');
});

test('replaying a saved dry-run result restores it without replacing actual review history', () => {
  const message = '/state/dry-run-results/a/repo/1/head/latest';
  const saved = event({ event: 'dry-run-results', run: 'review', message });
  const skipped = event({ ...saved, run: 'poll', name: 'skipped' });
  const restarted = reduceEvent(emptyState(), skipped);
  assert.equal(restarted.reviews[0].status, 'skipped');
  assert.equal(restarted.reviews[0].dryRunResultsPath, message);
  assert.strictEqual(reduceEvent(restarted, { ...skipped, run: 'next-poll' }), restarted);

  const completed = reduceEvent(
    reduceEvent(emptyState(), saved),
    event({ event: 'review-end', run: 'review', code: 0 }),
  );
  assert.equal(completed.reviews[0].status, 'done');
  assert.strictEqual(reduceEvent(completed, skipped), completed);
});

test('repeated poll replays cannot evict completed workflows or replace a running attempt', () => {
  let state = emptyState();
  const results = Array.from({ length: 10 }, (_, index) =>
    event({
      event: 'dry-run-results',
      run: 'worker',
      review: `a/repo#${index + 1}`,
      message: `/results/${index + 1}/head/latest`,
    }),
  );
  for (const result of results) {
    state = reduceEvent(state, {
      ...result,
      event: 'agent-end',
      name: 'code',
      tokens: 42,
      code: 0,
    });
    state = reduceEvent(state, result);
    state = reduceEvent(state, { ...result, event: 'review-end', code: 0 });
  }
  const completed = state.reviews;
  assert.equal(completed.length, 9);
  for (const run of ['first', 'second']) {
    for (const result of results) {
      state = reduceEvent(state, { ...result, run, name: 'skipped' });
    }
    assert.deepEqual(
      state.reviews.filter((r) => r.status === 'done'),
      completed,
    );
    assert.equal(state.reviews.filter((r) => r.status === 'skipped').length, 1);
  }
  const first = results[0];
  state = reduceEvent(state, { ...first, event: 'review-start', run: 'new' });
  assert.equal(state.reviews.filter((r) => r.label === first.review).length, 1);
  assert.strictEqual(reduceEvent(state, { ...first, name: 'skipped', run: 'new' }), state);
});

test('restored rows stay bounded and show the latest saved head per PR', () => {
  let state = emptyState();
  const saved = event({ event: 'dry-run-results', name: 'skipped', message: '/head/one' });
  for (let i = 0; i < 30; i++) {
    state = reduceEvent(state, { ...saved, review: `a/repo#${i}` });
  }
  state = reduceEvent(state, { ...saved, review: 'a/repo#29', message: '/head/two' });
  assert.equal(state.reviews.length, 9);
  assert.equal(state.reviews.filter((r) => r.label === 'a/repo#29').length, 1);
  assert.equal(state.reviews.at(-1)?.dryRunResultsPath, '/head/two');
});

function* schedules(remaining: string[][], prefix: string[] = []): Generator<string[]> {
  if (remaining.every((lane) => lane.length === 0)) {
    yield prefix;
    return;
  }
  for (let i = 0; i < remaining.length; i++) {
    if (remaining[i].length)
      yield* schedules(
        remaining.map((lane, j) => (i === j ? lane.slice(1) : lane)),
        [...prefix, remaining[i][0]],
      );
  }
}

test('every legal three-Finder interleaving preserves identity and exact usage', () => {
  let count = 0;
  for (const schedule of schedules([
    ['a-start', 'a-end'],
    ['b-start', 'b-end'],
    ['c-start', 'c-end'],
  ])) {
    let state = emptyState();
    for (const step of schedule) {
      const [id, phase] = step.split('-');
      const prior = structuredClone(state);
      const next = reduceEvent(
        state,
        event({
          event: phase === 'start' ? 'agent-start' : 'agent-end',
          id,
          name: id,
          code: 0,
          ...(phase === 'end' ? { tokens: 100, cost: 0.01 } : {}),
        }),
      );
      assert.deepEqual(state, prior, 'the reducer must not mutate a previous render snapshot');
      state = next;
    }
    const review = state.reviews[0];
    assert.equal(new Set(review.agents.map((a) => a.id)).size, 3);
    assert.equal(
      review.agents.reduce((sum, a) => sum + (a.tokens ?? 0), 0),
      300,
    );
    assert.ok(review.agents.every((a) => a.status === 'done'));
    count++;
  }
  assert.equal(count, 90);
});

test('duplicate endings do not double-count and review end cannot leave running agents', () => {
  let state = reduceEvent(emptyState(), event({ event: 'agent-start', id: 'a' }));
  const ending = event({ event: 'agent-end', id: 'a', tokens: 13, code: 0 });
  state = reduceEvent(reduceEvent(state, ending), ending);
  state = reduceEvent(state, event({ event: 'agent-start', id: 'b' }));
  state = reduceEvent(state, event({ event: 'review-end', code: 1 }));
  state = reduceEvent(state, event({ event: 'agent-start', id: 'late' }));
  assert.equal(state.reviews[0].agents.length, 2);
  assert.equal(state.reviews[0].agents[0].tokens, 13);
  assert.ok(state.reviews[0].agents.every((a) => a.status !== 'running'));
});

test('a fallback retry replaces the same agent and keeps cumulative ending usage', () => {
  let state = reduceEvent(
    emptyState(),
    event({ event: 'agent-start', id: 'code', name: 'code', harness: 'agy', model: 'first' }),
  );
  state = reduceEvent(
    state,
    event({ event: 'agent-end', id: 'code', code: 1, error: 'quota', tokens: 20 }),
  );
  state = reduceEvent(
    state,
    event({
      event: 'agent-start',
      id: 'code',
      name: 'code',
      harness: 'codex',
      model: 'fallback',
      message: 'quota fallback from agy:first',
    }),
  );
  const retry = state.reviews[0].agents[0];
  assert.equal(state.reviews[0].agents.length, 1);
  assert.equal(retry.status, 'running');
  assert.equal(retry.model, 'codex:fallback');
  assert.equal(retry.retry, 'quota fallback from agy:first');
  assert.equal(retry.error, undefined);
  assert.equal(retry.tokens, undefined);

  state = reduceEvent(state, event({ event: 'agent-end', id: 'code', code: 0, tokens: 70 }));
  assert.equal(state.reviews[0].agents[0].tokens, 70);
});

test('shutdown marks unfinished calls interrupted, never successful', () => {
  const state = reduceEvent(emptyState(), event({ event: 'agent-start', id: 'a' }));
  const closed = interruptReviews(state, 3);
  assert.equal(closed.reviews[0].status, 'interrupted');
  assert.equal(closed.reviews[0].agents[0].status, 'interrupted');
  assert.equal(state.reviews[0].status, 'running');
});

test('bounded history keeps active reviews and clears old per-run metrics', () => {
  let state = reduceEvent(emptyState(), event({ review: 'active#1', event: 'review-start' }));
  for (let i = 0; i < 100; i++) {
    state = reduceEvent(
      state,
      event({ review: `done#${i}`, event: 'review-end', message: `message ${i}`, code: 0 }),
    );
  }
  assert.ok(state.reviews.some((r) => r.id === 'active#1'));
  assert.ok(state.reviews.length <= 10);
  assert.equal(state.messages.length, 40);
  state = demoEvents(1).reduce(reduceEvent, state);
  state = reduceEvent(state, event({ review: 'example/payments#42', event: 'review-start' }));
  assert.equal(state.reviews.at(-1)?.agents.length, 0);
});

test('parallel review completions and shutdown bound history without evicting active or saved rows', () => {
  const saved = event({
    review: 'saved/repo#1',
    event: 'dry-run-results',
    name: 'skipped',
    message: '/saved/one',
  });
  const reviews = Array.from({ length: 16 }, (_, i) =>
    event({ review: `parallel/repo#${i + 1}`, event: 'review-start' }),
  );
  const active = [...reviews, saved].reduce(reduceEvent, emptyState());
  const almostDone = reviews
    .slice(1)
    .reduce(
      (state, review) => reduceEvent(state, { ...review, event: 'review-end', code: 0 }),
      active,
    );
  assert.equal(almostDone.reviews.filter((review) => review.status === 'done').length, 9);
  assert.equal(
    almostDone.reviews.find((review) => review.label === reviews[0].review)?.status,
    'running',
  );
  const done = reduceEvent(almostDone, { ...reviews[0], event: 'review-end', code: 1 });
  assert.deepEqual(
    done.reviews.filter((review) => review.status !== 'skipped').map((review) => review.label),
    reviews.slice(-9).map((review) => review.review),
  );
  const interrupted = interruptReviews(active, 9);
  assert.equal(interrupted.reviews.filter((review) => review.status === 'interrupted').length, 9);
  for (const state of [almostDone, done, interrupted])
    assert.equal(state.reviews.find((review) => review.label === saved.review)?.status, 'skipped');
  assert.deepEqual(interruptReviews(emptyState(), 9), emptyState());
});

test('a slow review finishing after nine newer attempts stays in completed history', () => {
  const slow = 'slow/repo#1';
  let state = reduceEvent(emptyState(), event({ review: slow, event: 'review-start' }));
  for (let i = 0; i < 9; i++) {
    const review = `fast/repo#${i + 1}`;
    state = reduceEvent(state, event({ review, event: 'review-start', time: 2 + i }));
    state = reduceEvent(state, event({ review, event: 'review-end', time: 3 + i, code: 0 }));
  }
  state = reduceEvent(state, event({ review: slow, event: 'review-end', time: 12, code: 1 }));
  assert.equal(state.reviews.length, 9);
  assert.equal(state.reviews.find((review) => review.label === slow)?.status, 'failed');
  assert.ok(!state.reviews.some((review) => review.label === 'fast/repo#1'));
});

test('demo finishes through the real state reducer and terminal controls are stripped', () => {
  const state = demoEvents(1).reduce(reduceEvent, emptyState());
  assert.equal(state.reviews[0].status, 'done');
  assert.ok(state.reviews[0].agents.every((a) => a.status === 'done'));
  assert.equal(state.reviews[0].phases?.length, 6);
  assert.ok(state.reviews[0].phases?.every((phase) => phase.status === 'done'));
  assert.equal(clean('\x1b[31mred\x1b[0m\x1b]0;title\x07\r'), 'red ');
  assert.equal(agentLabel('verifier-security'), 'Verifier · security');
});

test('preparation failures and shutdown never leave a clone running or pretend it succeeded', () => {
  const start = event({ event: 'phase-start', name: 'clone', message: 'Cloning repository' });
  assert.ok(parseEvent(JSON.stringify(start)));
  const state = reduceEvent(emptyState(), start);
  const prior = structuredClone(state);
  const failed = reduceEvent(state, event({ event: 'review-end', code: 1, time: 20 }));
  assert.deepEqual(state, prior);
  assert.equal(failed.reviews[0].phases?.[0].status, 'failed');
  assert.equal(failed.reviews[0].phases?.[0].ended, 20);
  assert.equal(failed.reviews[0].message, 'Cloning repository');
  const closed = interruptReviews(state, 30);
  assert.equal(closed.reviews[0].phases?.[0].status, 'interrupted');
  const ended = reduceEvent(state, event({ event: 'phase-end', name: 'clone', code: 0, time: 4 }));
  assert.equal(ended.reviews[0].phases?.[0].status, 'done');
  assert.equal(ended.reviews[0].agents.length, 0);
});
