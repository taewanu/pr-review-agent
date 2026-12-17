import React, { act } from 'react';
import assert from 'node:assert/strict';
import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { homedir } from 'node:os';
import { render, cleanup } from 'ink-testing-library';
import { useSetup } from '../../core/use-setup.js';
import { root } from '../../services/backend.js';

Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
let current!: ReturnType<typeof useSetup>;
function Probe() {
  current = useSetup();
  return null;
}
async function mount() {
  await act(async () => {
    render(<Probe />);
  });
}
async function unmount() {
  await act(async () => cleanup());
}
const stateDir = join(homedir(), '.pr-review-agent');
const drafts = () =>
  existsSync(stateDir) ? readdirSync(stateDir).filter((name) => name.endsWith('.json')) : [];
const saveConfig = (harness: string, model: string) =>
  writeFileSync(
    join(root, '.env'),
    `REVIEW_HARNESS=${harness}\nREVIEW_MODEL=${model}\nREVIEW_EFFORT=high\nCODE_FINDER_COUNCIL_MODELS=\n`,
  );

saveConfig('claude', 'initial');
await mount();
assert.equal(drafts().length, 0, 'opening setup must not save an unedited snapshot');
await unmount();
saveConfig('claude', 'newer');
await mount();
assert.equal(current.settings.model, 'newer', 'a no-edit visit cannot shadow newer settings');
await act(async () => current.selectEffort('low'));
assert.equal(drafts().length, 1);
await unmount();
await mount();
assert.equal(current.settings.effort, 'low', 'accepted edits resume');
await act(async () => current.selectEffort('high'));
assert.equal(drafts().length, 0, 'reverting edits removes the stale draft');
await unmount();

saveConfig('invalid-cli', 'old-model');
writeFileSync(
  join(root, '.env'),
  readFileSync(join(root, '.env'), 'utf8')
    .replace('REVIEW_EFFORT=high', 'REVIEW_EFFORT=medium')
    .replace('CODE_FINDER_COUNCIL_MODELS=', 'CODE_FINDER_COUNCIL_MODELS=claude:kept-council'),
);
writeFileSync(
  join(root, 'bin/setup-model.sh'),
  '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > save-argv.txt\n',
);
await mount();
assert.match(current.notice, /invalid/);
assert.equal(current.settings.model, 'old-model');
assert.equal(current.settings.effort, 'medium');
assert.equal(current.settings.council, 'claude:kept-council');
await act(async () => current.selectEffort('low'));
await unmount();
await mount();
assert.equal(current.settings.harness, 'invalid-cli');
assert.equal(current.settings.effort, 'low', 'partial repairs must resume before the CLI is fixed');
assert.equal(current.settings.council, 'claude:kept-council');
await act(async () => current.selectHarness('codex'));
assert.equal(current.settings.model, '', 'switching CLI clears the old CLI’s model');
await act(async () => current.update('model', 'repaired'));
await act(async () => current.save(false));
assert.equal(
  current.screen,
  'done',
  'an old read error cannot block explicit replacement settings',
);
assert.match(
  readFileSync(join(root, 'save-argv.txt'), 'utf8'),
  /--model\nrepaired\n--no-test-call/,
);
assert.match(readFileSync(join(root, 'save-argv.txt'), 'utf8'), /--effort\nlow/);
assert.match(
  readFileSync(join(root, 'save-argv.txt'), 'utf8'),
  /--council-models\nclaude:kept-council/,
);
assert.equal(drafts().length, 0);
await unmount();
