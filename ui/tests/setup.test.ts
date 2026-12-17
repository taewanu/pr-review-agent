import assert from 'node:assert/strict';
import { test } from 'node:test';
import { isSettingsRecord, saveArguments, type Settings } from '../domain/setup.js';

const settings: Settings = { harness: 'claude', model: '', effort: 'high', council: '' };

test('saving is opt-in, uses argv not shell text, and explicitly clears the council', () => {
  assert.deepEqual(saveArguments(settings, false), [
    '--harness',
    'claude',
    '--effort',
    'high',
    '--council-models',
    '',
    '--no-test-call',
  ]);
  assert.ok(!saveArguments(settings, true).includes('--no-test-call'));
  assert.equal(
    saveArguments({ ...settings, model: '$(touch /tmp/no)' }, false).at(-2),
    '$(touch /tmp/no)',
  );
});

test('invalid harness, absent non-Claude model, or unknown effort never reach the writer', () => {
  for (const change of [
    { harness: 'unknown' },
    { harness: 'codex' },
    { harness: 'agy' },
    { effort: 'invalid' },
  ])
    assert.throws(() => saveArguments({ ...settings, ...change }, false));
});

test('malformed and oversized saved drafts cannot restore UI state', () => {
  for (const value of [
    null,
    {},
    { ...settings, council: [] },
    { ...settings, model: 'a'.repeat(2001) },
  ])
    assert.equal(isSettingsRecord(value), false);
  assert.equal(isSettingsRecord(settings), true);
  assert.equal(isSettingsRecord({ ...settings, harness: 'needs-repair' }), true);
});
