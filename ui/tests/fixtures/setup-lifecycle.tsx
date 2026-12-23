import React, { act } from 'react';
import assert from 'node:assert/strict';
import { existsSync, readFileSync, readdirSync, writeFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { homedir } from 'node:os';
import { setTimeout as delay } from 'node:timers/promises';
import { render, cleanup } from 'ink-testing-library';
import { useSetup } from '../../core/use-setup.js';
import { Setup } from '../../screens/setup.js';
import { SetupNavigation } from '../../screens/setup-navigation.js';
import { root } from '../../services/backend.js';
import { clearDraft, readReviewView, writeReviewView } from '../../services/settings.js';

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
async function waitFor(check: () => boolean) {
  const deadline = Date.now() + 3000;
  while (!check() && Date.now() < deadline) await act(async () => delay(10));
  assert.ok(check(), 'expected catalog state did not arrive');
}
const stateDir = join(homedir(), '.pr-review-agent');
const drafts = () =>
  existsSync(stateDir) ? readdirSync(stateDir).filter((name) => name.endsWith('.json')) : [];
const saveConfig = (harness: string, model: string, council = '') =>
  writeFileSync(
    join(root, '.env'),
    `REVIEW_HARNESS=${harness}\nREVIEW_MODEL=${model}\nREVIEW_EFFORT=high\nCODE_FINDER_COUNCIL_MODELS=${council}\n`,
  );

assert.equal(readReviewView(), 'diagram');
writeReviewView('list');
assert.equal(readReviewView(), 'list');
const viewPath = join(stateDir, 'ink-review-view');
assert.equal(statSync(viewPath).mode & 0o777, 0o600);
writeFileSync(viewPath, 'unknown-view');
assert.equal(readReviewView(), 'diagram');
writeReviewView('diagram');

saveConfig('claude', 'initial');
writeFileSync(join(root, 'bin/setup-model.sh'), '#!/usr/bin/env bash\nexit 0\n');
await mount();
assert.equal(drafts().length, 0, 'opening setup must not save an unedited snapshot');
await act(async () => current.update('model', 'edited'));
const legacyPath = join(stateDir, drafts()[0]);
await unmount();

saveConfig('claude', 'edited');
await mount();
assert.equal(drafts().length, 0, 'opening setup clears a patch already applied to .env');
await unmount();
saveConfig('claude', 'initial');
await mount();
assert.equal(current.settings.model, 'initial', 'an applied draft cannot shadow later settings');
await unmount();

const legacyDraft = JSON.stringify({
  harness: 'claude',
  model: 'legacy-model',
  effort: 'low',
  council: '',
});
writeFileSync(legacyPath, legacyDraft);
await mount();
assert.equal(current.settings.model, 'initial', 'legacy snapshots cannot override saved settings');
assert.equal(
  readFileSync(legacyPath, 'utf8'),
  legacyDraft,
  'opening setup preserves legacy drafts',
);
await unmount();
clearDraft();

const setupBack = {
  summary: 'home',
  harness: 'summary',
  effort: 'summary',
  stepEffort: 'summary',
  parallel: 'summary',
  parallelCustom: 'parallel',
  model: 'summary',
  council: 'summary',
  councilItem: 'council',
  models: 'picker',
  confirm: 'summary',
  saving: 'cancel',
  done: 'summary',
  picker: 'summary',
  stepHarness: 'picker',
  stepModel: 'picker',
} satisfies Record<
  typeof current.screen,
  'home' | 'summary' | 'picker' | 'council' | 'parallel' | 'cancel'
>;
const backHints = {
  home: 'Esc returns home',
  summary: 'Esc returns to Workflow and models summary',
  picker: 'Esc returns to the model picker',
  council: 'Esc returns to Code Finder council',
  parallel: 'Esc returns to Parallel reviews',
  cancel: 'Esc cancels the operation',
};
for (const { screen, pickerTarget, busy, back } of [
  ...Object.entries(setupBack).map(([screen, back]) => ({
    screen: screen as typeof current.screen,
    pickerTarget: { kind: 'step' as const, id: 'risk-check' },
    busy: screen === 'saving',
    back,
  })),
  { screen: 'picker', pickerTarget: { kind: 'add-council-member' }, busy: false, back: 'council' },
  {
    screen: 'stepModel',
    pickerTarget: { kind: 'replace-council-member', index: 0 },
    busy: false,
    back: 'picker',
  },
  { screen: 'models', pickerTarget: undefined, busy: false, back: 'summary' },
  { screen: 'summary', pickerTarget: undefined, busy: true, back: 'cancel' },
  {
    screen: 'picker',
    pickerTarget: { kind: 'step', id: 'risk-check' },
    busy: true,
    back: 'cancel',
  },
] as const) {
  let destination = '';
  let view!: ReturnType<typeof render>;
  await act(async () => {
    view = render(
      <SetupNavigation
        setup={{
          ...current,
          screen,
          pickerTarget,
          busy,
          cancel: () => (destination = 'cancel'),
          setScreen: (target) =>
            (destination = typeof target === 'function' ? target(screen) : target),
        }}
        onBack={() => (destination = 'home')}
      />,
    );
  });
  assert.ok(view.lastFrame()?.includes(backHints[back]), screen);
  assert.match(
    view.lastFrame() ?? '',
    /You’re in Workflow and models · edit models and the Code Finder council/,
  );
  await act(async () => view.stdin.write('\x1b'));
  assert.equal(destination, back, screen);
  await unmount();
}

saveConfig('claude', 'base');
await mount();
await act(async () => current.pickStep('risk-check'));
await act(async () => current.chooseModel('claude:drafted'));
await unmount();
writeFileSync(
  join(root, '.env'),
  readFileSync(join(root, '.env'), 'utf8') + 'SECURITY_FINDER_MODEL=codex:newer\nMAX_PARALLEL=6\n',
);
await mount();
assert.equal(current.settings.steps?.['risk-check'], 'claude:drafted');
assert.equal(
  current.settings.steps?.security,
  'codex:newer',
  'a draft cannot overwrite an unedited step',
);
assert.equal(
  current.settings.maxParallel,
  '6',
  'a model-only draft cannot overwrite a newer MAX_PARALLEL in .env',
);
writeFileSync(
  join(root, 'bin/setup-model.sh'),
  '#!/usr/bin/env bash\n[[ "$1" == --list-models ]] || printf "%s\\n" "$@" > save-argv.txt\n',
);
await act(async () => current.save(false));
assert.doesNotMatch(
  readFileSync(join(root, 'save-argv.txt'), 'utf8'),
  /--max-parallel/,
  'saving an unchanged parallel limit must not pass --max-parallel',
);
await unmount();

saveConfig('claude', 'older', 'claude:old-council');
writeFileSync(
  join(root, '.env'),
  readFileSync(join(root, '.env'), 'utf8') + 'RISK_CHECK_MODEL=claude:old-risk\n',
);
await mount();
await act(async () => current.update('model', 'claude-only'));
await act(async () => current.selectEffort('low'));
await act(async () => current.pickStep('risk-check'));
await act(async () => current.chooseModel(''));
await unmount();
saveConfig('codex', 'newer', 'codex:new-council');
writeFileSync(
  join(root, '.env'),
  readFileSync(join(root, '.env'), 'utf8') + 'RISK_CHECK_MODEL=codex:new-risk\n',
);
await mount();
assert.equal(current.settings.harness, 'codex');
assert.equal(current.settings.model, 'newer', 'a draft model cannot cross CLIs');
assert.equal(current.settings.council, 'codex:new-council');
assert.equal(current.settings.effort, 'high', 'a draft effort cannot cross CLIs');
assert.equal(current.settings.steps?.['risk-check'], '', 'an explicit clear must resume');
await unmount();
clearDraft();

// An invalid saved MAX_PARALLEL cannot silently bypass save validation on model-only edits.
saveConfig('claude', 'base');
writeFileSync(join(root, '.env'), readFileSync(join(root, '.env'), 'utf8') + 'MAX_PARALLEL=17\n');
await mount();
await act(async () => current.update('model', 'updated'));
await act(async () => current.save(false));
assert.equal(current.screen, 'summary');
assert.match(current.notice, /1 to 16/);
await act(async () => current.selectMaxParallel('4'));
await act(async () => current.save(false));
assert.equal(current.screen, 'done');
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
  '#!/usr/bin/env bash\n[[ "$1" == --list-models ]] || printf "%s\\n" "$@" > save-argv.txt\n',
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
assert.match(readFileSync(join(root, 'save-argv.txt'), 'utf8'), /--model\nrepaired\n/);
assert.match(readFileSync(join(root, 'save-argv.txt'), 'utf8'), /--effort\nlow/);
assert.match(
  readFileSync(join(root, 'save-argv.txt'), 'utf8'),
  /--council-models\nclaude:kept-council/,
);
assert.equal(drafts().length, 0);
await unmount();

// Saving a bare council model normalizes its CLI prefix so a later Edit more + CLI switch keeps it.
saveConfig('codex', 'gpt-base');
writeFileSync(
  join(root, 'bin/setup-model.sh'),
  '#!/usr/bin/env bash\n[[ "$1" == --list-models ]] || printf "%s\\n" "$@" > save-argv.txt\n',
);
await mount();
await act(async () => current.update('council', 'bare-council'));
await act(async () => current.save(false));
assert.equal(current.settings.council, 'codex:bare-council');
await act(async () => current.editMore());
await act(async () => current.selectHarness('claude'));
await act(async () => current.save(false));
assert.match(
  readFileSync(join(root, 'save-argv.txt'), 'utf8'),
  /--council-models\ncodex:bare-council/,
);
await unmount();

// Exercise the rendered Ink controls against isolated files and the stub writer.
saveConfig('codex', 'old-default');
writeFileSync(
  join(root, 'bin/setup-model.sh'),
  '#!/usr/bin/env bash\nif [[ "$1" == --list-models ]]; then printf "catalog-model\\thigh\\n"; else printf "%s\\n" "$@" > save-argv.txt; fi\n',
);
await mount();
await act(async () => current.pickStep('security'));
await act(async () => current.discoverDefault());
assert.equal(current.screen, 'models');
await act(async () => current.selectCatalogModel('catalog-model'));
assert.equal(current.settings.model, 'catalog-model');
assert.equal(current.settings.steps?.security, '', 'default discovery cannot edit the last step');
await act(async () => current.save(false));
await unmount();

saveConfig('claude', 'rendered');
for (const status of [0, 1]) {
  saveConfig('codex', 'old-default');
  writeFileSync(
    join(root, 'bin/setup-model.sh'),
    `#!/usr/bin/env bash\nif [[ "$1" == --list-models ]]; then exit ${status}; else printf "%s\\n" "$@" > save-argv.txt; fi\n`,
  );
  await mount();
  await act(async () => current.pickStep('security'));
  await act(async () => current.discoverDefault());
  assert.equal(current.screen, 'model', 'failed or empty default catalogs use the default editor');
  await act(async () => current.update('model', 'manual-default'));
  assert.equal(current.settings.model, 'manual-default');
  assert.equal(current.settings.steps?.security, '');
  await act(async () => current.save(false));
  await unmount();
}
saveConfig('claude', 'rendered', 'claude:finder-one,codex:finder-two');
let app!: ReturnType<typeof render>;
await act(async () => {
  app = render(<Setup onBack={() => {}} />);
  Object.defineProperties(app.stdout, {
    columns: { value: 110, configurable: true },
    rows: { value: 40, configurable: true },
  });
  app.stdout.emit('resize');
});
assert.match(app.lastFrame() ?? '', /Risk Check/);
assert.match(app.lastFrame() ?? '', /Router.*rules.*no model/);
assert.match(app.lastFrame() ?? '', /finder-one/);
assert.match(app.lastFrame() ?? '', /finder-two/);
assert.match(app.lastFrame() ?? '', /Esc returns home/);
assert.match(app.lastFrame() ?? '', /Workflow & models · Saved/);
assert.match(app.lastFrame() ?? '', /Selected:.*Risk Check/);
await act(async () => app.stdin.write('\r'));
const frame = app.lastFrame() ?? '';
assert.match(frame, /› claude:haiku\s+✓ current\s+\[step default/);
assert.match(frame, /claude:rendered.*\[workflow default/);
assert.match(frame, /finder-one.*in use/);
assert.doesNotMatch(frame, /Use workflow default/);
assert.equal(frame.match(/claude:haiku/g)?.length, 1);
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Selected:.*Risk Check/);
assert.doesNotMatch(app.lastFrame() ?? '', /Draft change/);
await act(async () => app.stdin.write('\r'));
await act(async () => app.stdin.write('\x1b[A'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /model for claude/);
await act(async () => app.stdin.write('chosen-risk'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Risk Check.*claude:chosen-risk/);
assert.match(app.lastFrame() ?? '', /Draft change:.*→.*claude:chosen-risk/);
await act(async () => app.stdin.write('\x1b[B'));
assert.match(app.lastFrame() ?? '', /Selected:.*Code Finder 1/);
await act(async () => app.stdin.write('\x1b[B'));
assert.match(app.lastFrame() ?? '', /Selected:.*Code Finder 2/);
assert.match(app.lastFrame() ?? '', /e effort/);
await act(async () => app.stdin.write('e'));
assert.match(app.lastFrame() ?? '', /Editing Code Finder 2 effort/);
assert.match(app.lastFrame() ?? '', /Inherit · high/);
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /finder-two \[low\]/);
assert.match(app.lastFrame() ?? '', /finder-one \[high\]/);
assert.match(app.lastFrame() ?? '', /Draft change: \(inherit\) → low/);
await act(async () => app.stdin.write('e'));
await act(async () => app.stdin.write('\x1b[A'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /finder-two \[high\]/);
assert.doesNotMatch(app.lastFrame() ?? '', /Draft change/);
await act(async () => app.stdin.write('\x1b[B'));
assert.match(app.lastFrame() ?? '', /Selected:.*Verifier · code/);
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Editing Verifier · code/);
await act(async () => app.stdin.write('\x1b[A'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /model for claude/);
await act(async () => app.stdin.write('chosen-verifier'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Verifier.*claude:chosen-verifier/);
assert.match(app.lastFrame() ?? '', /Draft change:.*→.*claude:chosen-verifier/);
await act(async () => app.stdin.write('\x1b[C'));
assert.match(app.lastFrame() ?? '', /Selected:.*Verifier · intent/);
await act(async () => app.stdin.write('\x1b[D'));
assert.match(app.lastFrame() ?? '', /Selected:.*Verifier · code/);

// The diagram toggle keeps the existing list controls, and narrow terminals fall back to it.
await act(async () => app.stdin.write('v'));
assert.match(app.lastFrame() ?? '', /Pipeline: Risk Check/);
assert.match(app.lastFrame() ?? '', /↑↓ choose · ←→ cycle · Enter select · v diagram · s save/);
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('v'));
assert.match(app.lastFrame() ?? '', /Selected:.*Intent Finder/);
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\x1b[D'));
assert.match(app.lastFrame() ?? '', /Selected:.*Verifier · code/);
await act(async () => {
  Object.defineProperties(app.stdout, {
    columns: { value: 70, configurable: true },
    rows: { value: 20, configurable: true },
  });
  app.stdout.emit('resize');
});
assert.match(app.lastFrame() ?? '', /Pipeline: Risk Check/);
assert.doesNotMatch(app.lastFrame() ?? '', /v diagram/);
await act(async () => app.stdin.write('e'));
assert.match(app.lastFrame() ?? '', /Editing Verifier · code effort/);
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\r'));
await act(async () => {
  Object.defineProperties(app.stdout, {
    columns: { value: 110, configurable: true },
    rows: { value: 40, configurable: true },
  });
  app.stdout.emit('resize');
});
assert.match(app.lastFrame() ?? '', /Selected:.*Verifier · code/);
await act(async () => app.stdin.write('s'));
assert.match(app.lastFrame() ?? '', /Review 3 pending changes to \.env/);
assert.match(app.lastFrame() ?? '', /Save without test calls/);
await act(async () => app.stdin.write('\x1b'));
await unmount();
await mount();
assert.equal(
  current.settings.steps?.['risk-check'],
  'claude:chosen-risk',
  'step edits survive unmount',
);
assert.equal(current.settings.steps?.['verifier-code'], 'claude:chosen-verifier');
assert.equal(current.settings.stepEfforts?.['verifier-code'], 'low');
assert.equal(current.settings.stepEfforts?.['code-2'], '');
await act(async () => current.selectMaxParallel('0'));
assert.match(current.notice, /1 to 16/);
await act(async () => current.selectMaxParallel('4'));
assert.equal(current.settings.maxParallel, '4');
await act(async () => current.save(false));
assert.match(
  readFileSync(join(root, 'save-argv.txt'), 'utf8'),
  /--step-effort\nverifier-code\nlow/,
);
assert.doesNotMatch(readFileSync(join(root, 'save-argv.txt'), 'utf8'), /--step-effort\ncode-2/);
assert.match(
  readFileSync(join(root, 'save-argv.txt'), 'utf8'),
  /--step-model\nrisk-check\nclaude:chosen-risk/,
);
assert.match(
  readFileSync(join(root, 'save-argv.txt'), 'utf8'),
  /--step-model\nverifier-code\nclaude:chosen-verifier/,
);
assert.match(readFileSync(join(root, 'save-argv.txt'), 'utf8'), /--max-parallel\n4/);
await unmount();

// A Finder must keep inheriting while the new CLI has no workflow model.
saveConfig('codex', '');
await act(async () => {
  app = render(<Setup onBack={() => {}} />);
});
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /› Follow workflow default \(not set\).*✓ current/);
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Selected:.*Code Finder.*\(choose a model\).*default/);
assert.equal(drafts().length, 0);
await unmount();

// Waiting state during save shows progress panel, models being tested, and cancels cleanly on Esc.
saveConfig('claude', 'rendered');
writeFileSync(join(root, 'bin/setup-model.sh'), '#!/usr/bin/env bash\nsleep 5\n');
await act(async () => {
  app = render(<Setup onBack={() => {}} />);
});
await act(async () => {
  Object.defineProperties(app.stdout, {
    columns: { value: 110, configurable: true },
    rows: { value: 40, configurable: true },
  });
  app.stdout.emit('resize');
});
await act(async () => app.stdin.write('s'));
assert.match(app.lastFrame() ?? '', /Send test calls, then save/);
// Choose "Send test calls, then save" (second option)
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Testing models & saving to \.env/);
assert.match(app.lastFrame() ?? '', /claude:rendered/);
assert.match(app.lastFrame() ?? '', /Esc cancels the operation/);
await act(async () => app.stdin.write('\x1b'));
await unmount();

saveConfig('claude', 'before-error');
await mount();
await act(async () => current.update('model', 'draft-after-error'));
const originalTmpdir = process.env.TMPDIR;
try {
  process.env.TMPDIR = join(root, '.env');
  await act(async () => current.save(false));
  assert.equal(current.screen, 'summary');
  assert.equal(current.busy, false);
  assert.equal(current.busyOperation, undefined);
  assert.match(current.notice, /ENOTDIR/);
  assert.equal(current.settings.model, 'draft-after-error');
  assert.match(readFileSync(join(root, '.env'), 'utf8'), /REVIEW_MODEL=before-error/);
} finally {
  if (originalTmpdir === undefined) delete process.env.TMPDIR;
  else process.env.TMPDIR = originalTmpdir;
}
await unmount();
await mount();
assert.equal(current.settings.model, 'draft-after-error');
await unmount();
clearDraft();

// Interactive Code Finder council editor: add, reorder, replace, trim unused, and clear.
saveConfig('agy', 'gemini-4-neon');
writeFileSync(
  join(root, 'bin/setup-model.sh'),
  '#!/usr/bin/env bash\n[[ "$1" == --list-models ]] || printf "%s\\n" "$@" > save-argv.txt\n',
);
await mount();
await act(async () => current.startAddCouncilMember());
assert.equal(current.screen, 'picker');
await act(async () => current.chooseModel('agy:gemini-4-neon'));
assert.equal(current.screen, 'council');
assert.equal(current.settings.council, 'agy:gemini-4-neon');
await act(async () => current.startAddCouncilMember());
await act(async () => current.chooseModel('codex:gpt-6.2-sol'));
await act(async () => current.startAddCouncilMember());
await act(async () => current.chooseModel('agy:claude-opus-5-5'));
assert.equal(current.settings.council, 'agy:gemini-4-neon,codex:gpt-6.2-sol,agy:claude-opus-5-5');
await act(async () => current.moveCouncil(2, -1));
assert.equal(current.settings.council, 'agy:gemini-4-neon,agy:claude-opus-5-5,codex:gpt-6.2-sol');
await act(async () => current.startReplaceCouncilMember(1));
assert.equal(current.screen, 'picker');
await act(async () => current.chooseModel('claude:opus'));
assert.equal(current.screen, 'council');
assert.equal(current.settings.council, 'agy:gemini-4-neon,claude:opus,codex:gpt-6.2-sol');
await act(async () => current.trimUnusedCouncil());
assert.equal(current.settings.council, 'agy:gemini-4-neon,claude:opus');
await act(async () => current.save(false));
assert.match(
  readFileSync(join(root, 'save-argv.txt'), 'utf8'),
  /--council-models\nagy:gemini-4-neon,claude:opus/,
);
await act(async () => current.editMore());
await act(async () => current.clearCouncil());
assert.equal(current.settings.council, '');
// Manually entered draft model survives cycling away and back with ←/→
await act(async () => current.pickStep('risk-check'));
await act(async () => current.chooseModel('codex:draft-only'));
assert.equal(current.settings.steps?.['risk-check'], 'codex:draft-only');
await act(async () => current.cycleSummaryItem('risk-check', 1));
assert.equal(current.settings.steps?.['risk-check'], '');
await act(async () => current.cycleSummaryItem('risk-check', -1));
assert.equal(current.settings.steps?.['risk-check'], 'codex:draft-only');
await act(async () => current.cycleSummaryItem('risk-check', 1));
await act(async () => current.save(false));
assert.match(readFileSync(join(root, 'save-argv.txt'), 'utf8'), /--council-models\n\n/);
await unmount();

saveConfig('codex', 'gpt-5.6-luna');
writeFileSync(
  join(root, 'bin/setup-model.sh'),
  `#!/usr/bin/env bash
[[ "$1" == --list-models ]] || exit 0
printf '%s\\n' "$3" >> catalog-queries
trap 'touch "$3-cancelled"; exit 143' TERM
for ((i=0; i<120; i++)); do
  [[ -e "$3-ready" ]] && break
  sleep 0.05
done
if [[ "$3" == agy ]]; then
  printf 'Antigravity is not available\\n' >&2
  exit 1
fi
printf 'gpt-5.6-luna\\thigh\\nnew-model\\tlow,high\\nthird-model\\tmedium\\n'
`,
);
const queries = () =>
  existsSync(join(root, 'catalog-queries'))
    ? readFileSync(join(root, 'catalog-queries'), 'utf8').trim().split('\n')
    : [];
await mount();
await waitFor(() => queries().length >= 2);
assert.deepEqual(new Set(queries().slice(0, 2)), new Set(['codex', 'agy']));
assert.equal(current.screen, 'summary');
assert.equal(current.busy, false, 'background discovery must keep controls available');
assert.equal(current.notice, 'Changes stay in a draft until you save.');
await act(async () => current.cycleSummaryItem('code', 1));
assert.match(current.notice, /discovering CLI models in the background/);
assert.equal(drafts().length, 0);
await act(async () => current.pickStep('code'));
await act(async () => current.selectPickerHarness('agy'));
await act(async () => current.selectPickerHarness('codex'));
await act(async () => current.selectPickerHarness('agy'));
writeFileSync(join(root, 'codex-ready'), '');
await waitFor(() => current.catalogModels.some(({ value }) => value === 'codex:new-model'));
for (const startingModel of ['', 'codex:new-model', 'codex:third-model']) {
  assert.equal(current.settings.council, startingModel);
  for (const [first, second] of [
    [-1, 1],
    [1, -1],
  ] as const) {
    await act(async () => current.cycleSummaryItem('code', first));
    assert.notEqual(current.settings.council, startingModel);
    await act(async () => current.cycleSummaryItem('code', second));
    assert.equal(current.settings.council, startingModel, 'opposite arrows undo a model cycle');
  }
  await act(async () => current.cycleSummaryItem('code', 1));
}
for (const [direction, expected] of [
  [1, 'codex:new-model'],
  [1, 'codex:third-model'],
  [1, ''],
  [-1, 'codex:third-model'],
] as const) {
  await act(async () => current.cycleSummaryItem('code', direction));
  assert.equal(current.settings.council, expected);
}
await act(async () => current.update('council', 'codex:gpt-5.6-luna,codex:new-model'));
await act(async () => current.cycleCouncilSlot(0, 1));
assert.equal(current.settings.council, 'codex:third-model,codex:new-model');
const priorNotice = current.notice;
writeFileSync(join(root, 'agy-ready'), '');
await waitFor(() => !current.catalogLoading);
assert.equal(current.notice, priorNotice, 'background failures cannot replace edit notices');
assert.ok(current.catalogModels.every(({ value }) => value.startsWith('codex:')));
await act(async () => current.selectHarness('agy'));
await act(async () => current.selectHarness('codex'));
assert.equal(current.catalogLoading, false, 'returning to a tried CLI must not re-query it');
assert.deepEqual(queries().sort(), ['agy', 'codex']);
await unmount();
clearDraft();

// Open with both catalog CLIs in the council, then pick a discovered option using the keyboard.
saveConfig('claude', 'base');
writeFileSync(
  join(root, '.env'),
  readFileSync(join(root, '.env'), 'utf8').replace(
    'CODE_FINDER_COUNCIL_MODELS=',
    'CODE_FINDER_COUNCIL_MODELS=codex:old-default,agy:configured',
  ),
);
await act(async () => {
  app = render(<Setup onBack={() => {}} />);
  Object.defineProperties(app.stdout, {
    columns: { value: 110, configurable: true },
    rows: { value: 40, configurable: true },
  });
  app.stdout.emit('resize');
});
await waitFor(() => queries().length === 4);
assert.deepEqual(queries().slice(2).sort(), ['agy', 'codex']);
await act(async () => app.stdin.write('\r'));
await waitFor(() => app.lastFrame()?.includes('Catalogs · codex 3 · agy unavailable') ?? false);
const catalogFrame = app.lastFrame() ?? '';
assert.match(catalogFrame, /Catalogs · codex 3 · agy unavailable/);
assert.match(catalogFrame, /codex:new-model/);
assert.ok(
  catalogFrame.indexOf('codex:new-model') < catalogFrame.indexOf('Actions'),
  'catalog models must appear before picker actions',
);
for (let i = 0; i < 12 && !/^\s*› codex:new-model\s*$/m.test(app.lastFrame() ?? ''); i++)
  await act(async () => app.stdin.write('\x1b[B'));
assert.match(app.lastFrame() ?? '', /^\s*› codex:new-model\s*$/m);
assert.match(app.lastFrame() ?? '', /Supported efforts: low, high/);
assert.doesNotMatch(app.lastFrame() ?? '', /codex:new-model · Supported efforts/);
for (let i = 0; i < 12 && !/^\s*› codex:third-model\s*$/m.test(app.lastFrame() ?? ''); i++)
  await act(async () => app.stdin.write('\x1b[B'));
assert.match(app.lastFrame() ?? '', /^\s*› codex:third-model\s*$/m);
assert.match(app.lastFrame() ?? '', /Supported efforts: medium/);
assert.doesNotMatch(app.lastFrame() ?? '', /codex:third-model · Supported efforts/);
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Draft change:.*→.*codex:third-model/);
await act(async () => app.stdin.write('e'));
assert.match(app.lastFrame() ?? '', /^\s*medium\s*$/m);
assert.doesNotMatch(app.lastFrame() ?? '', /^\s*(low|high|xhigh|max)\s*$/m);
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /third-model \[medium\]/);
await unmount();
clearDraft();

saveConfig('codex', 'old-default');
await mount();
await act(async () => current.selectHarness('agy'));
await waitFor(() => !current.catalogLoading);
assert.equal(current.settings.harness, 'agy');
assert.deepEqual(queries().slice(4).sort(), ['agy', 'codex']);
await unmount();
clearDraft();

saveConfig('codex', 'old-default');
writeFileSync(
  join(root, 'bin/setup-model.sh'),
  `#!/usr/bin/env bash
trap 'touch catalog-cancelled; exit 143' TERM
touch catalog-started
sleep 5
`,
);
await mount();
await waitFor(() => existsSync(join(root, 'catalog-started')));
await unmount();
await waitFor(() => existsSync(join(root, 'catalog-cancelled')));

// Rendered Ink council editor shows slots, active/unused badges, and member actions,
// and ←/→ cycles models directly on the Workflow & models screen and in the council list.
writeFileSync(
  join(root, 'bin/tui-settings.sh'),
  `#!/usr/bin/env bash
printf '{"settings":{"harness":"agy","model":"gemini-4-neon","effort":"high","council":"agy:gemini-4-neon,agy:claude-opus-5-5,codex:gpt-6.2-sol","maxParallel":"2","steps":{"security":"claude:opus"}},"defaultModel":"gemini-4-neon"}\\n'
`,
);
await act(async () => {
  app = render(<Setup onBack={() => {}} />);
});
await act(async () => {
  Object.defineProperties(app.stdout, {
    columns: { value: 110, configurable: true },
    rows: { value: 40, configurable: true },
  });
  app.stdout.emit('resize');
});
assert.doesNotMatch(app.lastFrame() ?? '', /codex:gpt-6\.2-sol/);
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /› agy:claude-opus-5-5\s+✓ current/);
assert.doesNotMatch(app.lastFrame() ?? '', /agy:gemini-4-neon/);
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Selected:.*Code Finder 2.*agy:claude-opus-5-5/);
await act(async () => app.stdin.write('\x1b[A'));
await act(async () => app.stdin.write('\x1b[A'));
await act(async () => app.stdin.write(']'));
assert.match(app.lastFrame() ?? '', /Risk Check.*agy:claude-opus-5-5/);
await act(async () => app.stdin.write('['));
assert.match(app.lastFrame() ?? '', /Selected:.*Risk Check.*agy:gemini-4-neon/);
await act(async () => app.stdin.write('c'));
assert.match(app.lastFrame() ?? '', /Code Finder council · 2 active, 1 unused/);
await act(async () => app.stdin.write('\x1b'));
await act(async () => app.stdin.write('d'));
assert.match(app.lastFrame() ?? '', /Selected:.*Default CLI/);
await act(async () => app.stdin.write('v'));
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\x1b[A'));
await act(async () => app.stdin.write('v'));
assert.match(app.lastFrame() ?? '', /←→ cycle · Enter edit/);
// Press → on Risk Check (row 0) to cycle model inline, then ← to return to default
await act(async () => app.stdin.write('\x1b[C'));
assert.match(app.lastFrame() ?? '', /Risk Check.*agy:claude-opus-5-5/);
assert.match(app.lastFrame() ?? '', /Model cycled in draft/);
await act(async () => app.stdin.write('\x1b[D'));
assert.match(app.lastFrame() ?? '', /Risk Check.*agy:gemini-4-neon.*default/);
// Move down to Code Finder 1 (row 1) and press →: must skip models already in Code Finder 2/#3
await act(async () => app.stdin.write('\x1b[B'));
await act(async () => app.stdin.write('\x1b[C'));
assert.match(app.lastFrame() ?? '', /Code Finder 1.*claude:opus/);
assert.match(app.lastFrame() ?? '', /Code Finder 2.*agy:claude-opus-5-5/);
await act(async () => app.stdin.write('\x1b[D'));
assert.match(app.lastFrame() ?? '', /Code Finder 1.*agy:gemini-4-neon/);
await act(async () => app.stdin.write('\x1b[A'));
// Move up from row 0: Back, Save settings…, Code Finder council (3 up)
await act(async () => app.stdin.write('\x1b[A'));
await act(async () => app.stdin.write('\x1b[A'));
await act(async () => app.stdin.write('\x1b[A'));
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Code Finder council · 2 active, 1 unused/);
assert.match(app.lastFrame() ?? '', /#1.*agy:gemini-4-neon.*active/);
assert.match(app.lastFrame() ?? '', /#3.*codex:gpt-6\.2-sol.*unused/);
assert.match(app.lastFrame() ?? '', /\+ Add model to council/);
assert.match(app.lastFrame() ?? '', /Remove unused entries \(1\)/);
// Press → on member #1 to cycle its model inline (skips models already in #2/#3), then ← back
await act(async () => app.stdin.write('\x1b[C'));
assert.match(app.lastFrame() ?? '', /#1.*claude:opus.*active/);
await act(async () => app.stdin.write('\x1b[D'));
assert.match(app.lastFrame() ?? '', /#1.*agy:gemini-4-neon.*active/);
// Open member #1 actions
await act(async () => app.stdin.write('\r'));
assert.match(app.lastFrame() ?? '', /Council member #1 · agy:gemini-4-neon/);
assert.match(app.lastFrame() ?? '', /Change model…/);
assert.match(app.lastFrame() ?? '', /Move down \(to #2\)/);
assert.match(app.lastFrame() ?? '', /Remove from council/);
assert.match(app.lastFrame() ?? '', /Esc returns to Code Finder council/);
// Esc returns to council list
await act(async () => app.stdin.write('\x1b'));
assert.match(app.lastFrame() ?? '', /Code Finder council · 2 active, 1 unused/);
await unmount();
