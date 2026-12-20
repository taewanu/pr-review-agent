import assert from 'node:assert/strict';
import { test } from 'node:test';
import { existsSync, statSync } from 'node:fs';
import { startBackend, stopAllBackends, capture } from '../services/backend.js';
import type { ProgressEvent } from '../domain/review.js';

test('backend drains Unicode events on close, propagates failure, and removes its private feed', async () => {
  const events: ProgressEvent[] = [];
  const logs: string[] = [];
  const code = await new Promise<number>((resolve) => {
    startBackend('ui/tests/fixtures/backend.sh', ['finish', ';touch /tmp/not-a-command'], {
      event: (event) => events.push(event),
      log: (line) => logs.push(line),
      close: resolve,
    });
  });
  assert.equal(code, 7);
  assert.equal(events[0].review, '한글/repo#1');
  assert.ok(logs.includes('argument=;touch /tmp/not-a-command'));
  const path = logs.find((line) => line.startsWith('feed='))?.slice(5);
  assert.ok(path);
  assert.equal(existsSync(path), false);
});

test(
  'stop is idempotent and escalates a TERM-ignoring owned process',
  { timeout: 12000 },
  async () => {
    let ready: () => void;
    let feed = '';
    const started = new Promise<void>((resolve) => {
      ready = resolve;
    });
    const backend = startBackend('ui/tests/fixtures/backend.sh', ['stop'], {
      event: () => {},
      log: (line) => {
        if (line.startsWith('feed=')) feed = line.slice(5);
        if (line === 'ready') ready();
      },
      close: () => {},
    });
    await started;
    assert.equal(statSync(feed).mode & 0o777, 0o600);
    await Promise.all([backend.stop(), backend.stop(), stopAllBackends()]);
    assert.equal(existsSync(feed), false);
    await backend.stop();
  },
);

test(
  'abort cancels a setup/catalog operation before leaving the screen',
  { timeout: 12000 },
  async () => {
    const controller = new AbortController();
    const result = capture('ui/tests/fixtures/backend.sh', ['stop'], controller.signal);
    controller.abort();
    assert.notEqual((await result).code, 0);
  },
);
