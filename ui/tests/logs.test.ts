import assert from 'node:assert/strict';
import { test } from 'node:test';
import { appendLog, logPage, type LogBuffer } from '../domain/logs.js';

test('log paging follows the tail and clamps a paused cursor as the buffer rolls over', () => {
  let buffer: LogBuffer = { lines: [], first: 0 };
  for (let appended = 0; appended < 85; appended++) {
    buffer = appendLog(buffer, String(appended));
    for (const height of [1, 5, 25, 60]) {
      const latest = logPage(buffer, undefined, height);
      assert.deepEqual(latest.lines, buffer.lines.slice(-height));
      assert.equal(latest.start, latest.tail);
      for (const cursor of [-1, 0, 20, 39, 59, 100]) {
        const page = logPage(buffer, cursor, height);
        assert.ok(page.start >= buffer.first && page.start <= page.tail);
        assert.equal(page.lines[0], String(page.start));
        assert.equal(page.lines.length, Math.min(height, buffer.lines.length));
        if (cursor >= buffer.first && cursor <= page.tail) assert.equal(page.start, cursor);
      }
    }
  }
  assert.deepEqual(logPage({ lines: [], first: 0 }, undefined, 1), {
    start: 0,
    tail: 0,
    lines: [],
  });
});
