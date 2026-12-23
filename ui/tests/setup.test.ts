import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  changeHarness,
  harnesses,
  isSettingsPatch,
  isSettingsRecord,
  isValidMaxParallel,
  mergeSettings,
  normalizedMaxParallel,
  parseModelCatalog,
  saveArguments,
  settingsPatch,
  type Settings,
} from '../domain/setup.js';

const settings: Settings = { harness: 'claude', model: '', effort: 'high', council: '' };

test('model catalogs keep CLI order and effort hints without duplicate or malformed names', () => {
  const listing =
    'gpt-example\tlow,high\r\ninvalid name\tmedium\nprovider/model:v2\txhigh\n' +
    'gpt-example\tmax\nclaude-default\nother\t\x1b[31m\n';
  const expected = [
    { label: 'gpt-example', value: 'gpt-example', hint: 'low,high' },
    { label: 'provider/model:v2', value: 'provider/model:v2', hint: 'xhigh' },
    { label: 'claude-default', value: 'claude-default', hint: undefined },
    { label: 'other', value: 'other', hint: undefined },
  ];
  for (let count = 1; count < 6; count++)
    assert.deepEqual(parseModelCatalog(listing.repeat(count)), expected);
  assert.deepEqual(parseModelCatalog('\nmissing executable\n\tlow\n'), []);
});

test('CLI selection only clears the model when switching away from its CLI', () => {
  for (const previous of [...harnesses, 'invalid-cli']) {
    for (const selected of harnesses) {
      const before: Settings = {
        harness: previous,
        model: 'existing',
        effort: 'medium',
        council: 'claude:council',
      };
      const after = changeHarness(Object.freeze(before), selected);
      assert.deepEqual(after, {
        ...before,
        harness: selected,
        model: previous === selected ? before.model : '',
      });
    }
  }
});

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
    { ...settings, maxParallel: 3 },
    { ...settings, maxParallel: '1'.repeat(17) },
  ])
    assert.equal(isSettingsRecord(value), false);
  assert.equal(isSettingsRecord(settings), true);
  assert.equal(isSettingsRecord({ ...settings, maxParallel: '4' }), true);
  assert.equal(isSettingsRecord({ ...settings, harness: 'needs-repair' }), true);
});

test('setup patches accept omitted settings and explicit clears but reject malformed edits', () => {
  assert.equal(isSettingsPatch({}), true);
  assert.equal(isSettingsPatch({ council: '', steps: { 'risk-check': '' } }), true);
  for (const patch of [null, [], { unknown: '' }, { model: 5 }, { steps: { unknown: '' } }])
    assert.equal(isSettingsPatch(patch), false);
});

test('draft defaults resume only for their original or explicitly drafted CLI', () => {
  const patch = { model: 'draft-model', effort: 'low', maxParallel: '3' };
  const original = { ...settings, steps: { 'risk-check': 'claude:risk' }, stepEfforts: {} };
  const newer = { ...original, harness: 'codex', model: 'new-model' };
  assert.deepEqual(mergeSettings(original, { baseHarness: 'claude', patch }), {
    ...original,
    ...patch,
  });
  for (const baseHarness of ['claude', undefined])
    assert.deepEqual(mergeSettings(newer, { baseHarness, patch }), {
      ...newer,
      maxParallel: '3',
    });
  assert.deepEqual(
    mergeSettings(newer, { baseHarness: 'claude', patch: { ...patch, harness: 'agy' } }),
    { ...newer, ...patch, harness: 'agy' },
  );
  const harnessSwitch = settingsPatch(settings, changeHarness(settings, 'agy'));
  assert.equal(mergeSettings(newer, { baseHarness: 'claude', patch: harnessSwitch }).model, '');
});

test('parallel review count validates integer range 1..16 and passes --max-parallel', () => {
  for (const [input, canonical] of [
    ['1', '1'],
    ['3', '3'],
    ['16', '16'],
    [' 4 ', '4'],
    ['04', '4'],
    ['01', '1'],
  ]) {
    assert.equal(isValidMaxParallel(input), true);
    const args = saveArguments({ ...settings, maxParallel: input }, false);
    const idx = args.indexOf('--max-parallel');
    assert.ok(idx !== -1);
    assert.equal(args[idx + 1], canonical);
  }
  for (const invalid of ['', '0', '00', '-1', '17', '3.5', 'abc']) {
    assert.equal(isValidMaxParallel(invalid), false);
    if (invalid !== '')
      assert.throws(() => saveArguments({ ...settings, maxParallel: invalid }, false));
  }
  assert.equal(normalizedMaxParallel(settings), '1');
  assert.equal(normalizedMaxParallel({ ...settings, maxParallel: ' 06 ' }), '6');
});
