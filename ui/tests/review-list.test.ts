import assert from 'node:assert/strict';
import { test } from 'node:test';
import { latestPerPullRequest, reportedTokens, reviewPage } from '../domain/review-list.js';
import { emptyState, reduceEvent } from '../domain/review.js';

test('review selection tracks the same run across insertion, completion and bounded history', () => {
  let state = emptyState();
  let time = 0;
  const add = (review: string, run: string, event: string, tokens?: number) => {
    state = reduceEvent(state, { version: 1, review, run, event, tokens, time: time++, code: 0 });
  };
  add('example/repo#1', 'old', 'review-start');
  add('example/repo#1', 'old', 'review-end');
  add('example/repo#1', 'new', 'review-start');
  const id = 'example/repo#1@new';
  assert.deepEqual(
    latestPerPullRequest(state.reviews).map((r) => r.id),
    [id],
  );
  assert.equal(reportedTokens(state.reviews[1]), undefined);
  add('example/repo#1', 'new', 'agent-end', 0);
  assert.equal(reportedTokens(state.reviews[1]), 0);

  for (let i = 2; i < 60; i++) {
    if (i === 30) add('example/repo#1', 'new', 'review-end');
    const label = `example/repo#${i}`;
    add(label, 'run', 'review-start');
    add(label, 'run', 'review-end');
    const reviews = latestPerPullRequest(state.reviews);
    const expected = reviews.find((review) => review.id === id) ?? reviews[0];
    for (let capacity = 1; capacity <= reviews.length + 1; capacity++) {
      const page = reviewPage(reviews, id, capacity);
      assert.equal(reviews[page.index], expected);
      assert.equal(page.rows[page.index - page.start], expected);
      assert.equal(page.rows.length, Math.min(capacity, reviews.length));
    }
  }
  assert.ok(state.reviews.every((review) => review.id !== id));
  assert.deepEqual(reviewPage([], id, 1).rows, []);
});
