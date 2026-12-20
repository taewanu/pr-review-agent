import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  addCouncilMember,
  chooseStepModel,
  councilMembers,
  cycleStepModel,
  defaultSettings,
  draftChanges,
  liveWorkflow,
  moveCouncilMember,
  removeCouncilMember,
  replaceCouncilMember,
  stepDraftDiff,
  stepEffort,
  trimUnusedCouncilMembers,
  uniqueEditableModels,
  workflowSteps,
  workflowModelSettings,
  currentActivity,
  elapsed,
} from '../domain/workflow.js';
import { isSettingsRecord, saveArguments, stepModelKeys } from '../domain/setup.js';
import { demoEvents } from '../domain/demo.js';
import { emptyState, reduceEvent } from '../domain/review.js';

test('role effort overrides are independent of model assignments and can be cleared', () => {
  const saved = { ...defaultSettings, harness: 'codex', model: 'primary', council: 'a,b' };
  const draft = {
    ...saved,
    stepEfforts: { code: 'medium', 'code-2': 'low', 'verifier-code': 'high' },
  };
  const levels = (settings: typeof saved) =>
    workflowModelSettings(settings).map((step) => stepEffort(settings, step));
  assert.deepEqual(levels(saved), ['low', 'high', 'high', 'low', 'high', 'low', 'high', 'low']);
  assert.deepEqual(levels(draft), ['low', 'medium', 'low', 'high', 'high', 'low', 'high', 'low']);
  assert.deepEqual(
    draftChanges(saved, draft).map((change) => change.label),
    ['Code Finder 1 effort', 'Code Finder 2 effort', 'Verifier · code effort'],
  );
  const reset = { ...draft, stepEfforts: { 'code-2': '' } };
  assert.deepEqual(levels(reset), levels(saved));
  assert.deepEqual(saveArguments(reset, false).slice(-4), [
    '--step-effort',
    'code-2',
    '',
    '--no-test-call',
  ]);
  assert.equal(isSettingsRecord({ ...draft, stepEfforts: { router: 'medium' } }), false);
  assert.throws(() => saveArguments({ ...draft, stepEfforts: { intent: 'low medium' } }, false));
  const custom = { ...saved, steps: { 'risk-check': 'agy:other', 'verifier-code': 'codex:other' } };
  assert.deepEqual(levels(custom).slice(0, 4), ['auto', 'high', 'high', 'high']);
});

test('a CLI without a configured model cannot inherit another CLI’s default', () => {
  for (const harness of ['agy', 'codex']) {
    const settings = { ...defaultSettings, harness, model: '' };
    const steps = workflowModelSettings(settings, 'claude-default');
    assert.equal(steps.find((step) => step.id === 'code')?.model, `${harness}:(choose a model)`);
    assert.ok(steps.every((step) => !step.model.includes('claude-default')));
  }
});

test('workflow includes every model step and a non-model router, without a fixed council', () => {
  const steps = workflowSteps(defaultSettings, 'review-model');
  assert.equal(steps.length, 9);
  assert.equal(steps.filter((step) => step.id.startsWith('code')).length, 1);
  assert.equal(steps.find((step) => step.id === 'router')?.editable, false);
  assert.equal(steps.find((step) => step.id === 'publish')?.editable, false);
  assert.equal(steps[0].model, 'claude:haiku');
  assert.equal(steps.find((step) => step.id === 'verifier-security')?.model, 'claude:haiku');
  assert.equal(steps.at(-1)?.id, 'publish');
});

test('each step edit changes only its target and round-trips through setup arguments', () => {
  for (const id of Object.keys(stepModelKeys)) {
    const before = { ...defaultSettings, model: 'base' };
    const changed = chooseStepModel(before, id, 'codex:selected');
    assert.equal(before.steps, undefined);
    const steps = workflowSteps(changed);
    for (const step of workflowSteps(before))
      assert.equal(
        steps.find((s) => s.id === step.id)?.model,
        step.id === id ? 'codex:selected' : step.model,
      );
    assert.ok(isSettingsRecord(changed));
    assert.deepEqual(saveArguments(changed, false).slice(-4), [
      '--step-model',
      id,
      'codex:selected',
      '--no-test-call',
    ]);
    const reset = chooseStepModel(changed, id, '');
    assert.deepEqual(workflowSteps(reset), workflowSteps(before));
    assert.ok(saveArguments(reset, false).includes(''));
  }
});

test('council edits preserve ordering and do not change any other workflow model', () => {
  const original = { ...defaultSettings, model: 'base', council: 'claude:one,codex:two' };
  const changed = chooseStepModel(original, 'code-2', 'agy:three');
  assert.equal(changed.council, 'claude:one,agy:three');
  assert.equal(changed.model, 'base');
  assert.equal(chooseStepModel(changed, 'code', '').council, 'agy:three');
  assert.equal(
    chooseStepModel({ ...defaultSettings }, 'code', 'claude:chosen', 'resolved').council,
    'claude:chosen',
  );
  assert.deepEqual(chooseStepModel(original, 'router', 'codex:no'), original);
});

test('live steps retain identity across routing and every event; recorded model and usage win', () => {
  const steps = workflowSteps({ ...defaultSettings, council: 'claude:one,codex:two' });
  let state = emptyState();
  for (const event of demoEvents(1)) {
    state = reduceEvent(state, event);
    const live = liveWorkflow(steps, state.reviews[0]);
    assert.deepEqual(
      live.filter((step) => !step.id.startsWith('phase-')).map((step) => step.id),
      steps.map((step) => step.id),
    );
    for (const agent of state.reviews[0].agents) {
      const step = live.find((step) => step.id === agent.name);
      assert.equal(step?.status, agent.status);
      assert.equal(step?.model, agent.model);
      assert.equal(step?.agent?.tokens, agent.tokens);
    }
  }
});

test('settings group each Verifier with its Finders and label unused council entries honestly', () => {
  const settings = { ...defaultSettings, council: 'one,two,three' };
  assert.equal(
    workflowSteps(settings).some((step) => step.id === 'code-3'),
    false,
  );
  const models = workflowModelSettings(settings);
  assert.equal(
    models.some((step) => step.id === 'router'),
    false,
  );
  const code = models.filter((step) => step.section.startsWith('Code review'));
  assert.deepEqual(
    code.map((step) => step.id),
    ['code', 'code-2', 'verifier-code'],
  );
  assert.match(models.find((step) => step.id === 'code-3')?.label ?? '', /Unused/);
  assert.match(models.find((step) => step.id === 'code-3')?.condition ?? '', /only the first two/);
  assert.equal(chooseStepModel(settings, 'code-3', '').council, 'claude:one,claude:two');
});

test('preparation has real timestamps, stays outside usage totals, and exposes the current work', () => {
  const events = demoEvents(10);
  const cloneIndex = events.findIndex(
    (event) => event.event === 'phase-start' && event.name === 'clone',
  );
  const state = events.slice(0, cloneIndex + 1).reduce(reduceEvent, emptyState());
  const review = state.reviews[0];
  const rows = liveWorkflow(workflowSteps(defaultSettings), review);
  assert.equal(rows.find((step) => step.id === 'phase-clone')?.status, 'running');
  assert.equal(rows.find((step) => step.id === 'phase-checkout')?.status, 'pending');
  assert.equal(review.agents.length, 0);
  assert.match(currentActivity(review, events[cloneIndex].time + 15), /Clone repository · 15s/);
  assert.equal(elapsed({ started: 10, ended: 14 }, 99), 4);
  assert.equal(elapsed({ started: 100 }, 1), 0);
});

test('all route combinations show absent branches skipped, not running or successful', () => {
  for (const intent of [true, false])
    for (const security of [true, false]) {
      const review = {
        id: 'r',
        label: 'r',
        started: 0,
        status: 'running',
        agents: [],
        route: { run_intent_finder: intent, run_security_finder: security, code_finder_models: 1 },
      };
      const live = liveWorkflow(workflowSteps({ ...defaultSettings, council: 'a,b' }), review);
      assert.equal(live.find((s) => s.id === 'intent')?.status, intent ? 'pending' : 'skipped');
      assert.equal(live.find((s) => s.id === 'security')?.status, security ? 'pending' : 'skipped');
      assert.equal(live.find((s) => s.id === 'code-2')?.status, 'skipped');
      assert.equal(live.find((s) => s.id === 'router')?.status, 'done');
      assert.equal(
        liveWorkflow(workflowSteps(defaultSettings), { ...review, status: 'failed' }).find(
          (s) => s.id === 'verifier-code',
        )?.status,
        'not run',
      );
    }
});

test('invalid step drafts cannot restore unbounded or unknown settings', () => {
  for (const steps of [
    [],
    { unknown: 'a' },
    { intent: 1 },
    { security: 'x'.repeat(2001) },
    JSON.parse('{"__proto__":"x"}'),
  ])
    assert.equal(isSettingsRecord({ ...defaultSettings, steps }), false);
});

test('code finders are numbered 1 and 2 when a council is configured, and unnumbered for a single model', () => {
  const single = workflowSteps(defaultSettings, 'review-model');
  assert.equal(single.find((step) => step.id === 'code')?.label, 'Code Finder');

  const council = workflowSteps({ ...defaultSettings, council: 'claude:a,codex:b' });
  assert.equal(council.find((step) => step.id === 'code')?.label, 'Code Finder 1');
  assert.equal(council.find((step) => step.id === 'code-2')?.label, 'Code Finder 2');
  assert.equal(council.find((step) => step.id === 'code-2')?.condition, 'when risk is detected');

  const running = {
    id: 'r',
    label: 'r',
    started: 0,
    status: 'running',
    agents: [
      { id: 'code', name: 'code', model: 'claude:a', status: 'running', started: 1 },
      { id: 'code2', name: 'code-2', model: 'codex:b', status: 'running', started: 2 },
    ],
  };
  assert.equal(currentActivity(running, 5), 'Code Finder 1 · 4s | Code Finder 2 · 3s');
});

test('step origins and draft diffs distinguish default, custom, council, unused, and edited state', () => {
  const saved = {
    ...defaultSettings,
    harness: 'agy',
    model: 'gemini-4-neon',
    effort: 'high',
    maxParallel: '1',
    council: 'agy:gemini-4-neon,agy:claude-opus-5-5,codex:gpt-6.2-sol',
    steps: { security: 'claude:opus' },
  };
  const steps = workflowModelSettings(saved);
  assert.equal(steps.find((s) => s.id === 'risk-check')?.origin, 'default');
  assert.equal(steps.find((s) => s.id === 'code')?.origin, 'council');
  assert.equal(steps.find((s) => s.id === 'code-2')?.origin, 'council');
  assert.equal(steps.find((s) => s.id === 'code-3')?.origin, 'unused');
  assert.equal(steps.find((s) => s.id === 'security')?.origin, 'custom');
  assert.deepEqual(draftChanges(saved, saved), []);
  assert.equal(stepDraftDiff(saved, saved, 'risk-check'), undefined);

  const edited = {
    ...chooseStepModel(saved, 'risk-check', 'codex:fast'),
    effort: 'medium',
    maxParallel: '4',
  };
  const changes = draftChanges(saved, edited);
  assert.deepEqual(
    changes.map((c) => c.id),
    ['effort', 'parallel', 'risk-check'],
  );
  assert.deepEqual(stepDraftDiff(saved, edited, 'risk-check'), {
    before: 'agy:gemini-4-neon',
    after: 'codex:fast',
  });
  assert.deepEqual(uniqueEditableModels(workflowModelSettings(edited)), [
    'codex:fast',
    'agy:gemini-4-neon',
    'agy:claude-opus-5-5',
    'claude:opus',
    'codex:gpt-6.2-sol',
  ]);
});

test('council list helpers add, replace, reorder, remove, and trim unused entries', () => {
  const base = { ...defaultSettings, harness: 'agy', model: 'gemini-4-neon', council: '' };
  assert.deepEqual(councilMembers(base), []);

  const one = addCouncilMember(base, 'agy:gemini-4-neon');
  assert.deepEqual(councilMembers(one), ['agy:gemini-4-neon']);

  const two = addCouncilMember(one, 'codex:gpt-6.2-sol');
  const three = addCouncilMember(two, 'claude-opus-5-5');
  assert.deepEqual(councilMembers(three), [
    'agy:gemini-4-neon',
    'codex:gpt-6.2-sol',
    'agy:claude-opus-5-5',
  ]);

  const movedUp = moveCouncilMember(three, 2, -1);
  assert.deepEqual(councilMembers(movedUp), [
    'agy:gemini-4-neon',
    'agy:claude-opus-5-5',
    'codex:gpt-6.2-sol',
  ]);
  assert.equal(moveCouncilMember(movedUp, 0, -1).council, movedUp.council);

  const replaced = replaceCouncilMember(movedUp, 1, 'claude:sonnet');
  assert.deepEqual(councilMembers(replaced), [
    'agy:gemini-4-neon',
    'claude:sonnet',
    'codex:gpt-6.2-sol',
  ]);

  const trimmed = trimUnusedCouncilMembers(replaced);
  assert.deepEqual(councilMembers(trimmed), ['agy:gemini-4-neon', 'claude:sonnet']);

  const removed = removeCouncilMember(trimmed, 0);
  assert.deepEqual(councilMembers(removed), ['claude:sonnet']);
  assert.equal(removeCouncilMember(removed, 0).council, '');
});

test('cycleStepModel cycles council slots and step overrides cleanly with left/right arrows', () => {
  const saved = {
    ...defaultSettings,
    harness: 'agy',
    model: 'gemini-4-neon',
    council: 'agy:gemini-4-neon,agy:claude-opus-5-5',
    steps: { security: 'codex:gpt-6.2-sol' },
  };
  // Council slot #1 cycles only through models not already in other council slots
  const step1 = cycleStepModel(saved, saved, 'code', 1);
  assert.equal(step1.changed, true);
  assert.equal(step1.settings.council, 'codex:gpt-6.2-sol,agy:claude-opus-5-5');
  const back = cycleStepModel(saved, step1.settings, 'code', -1);
  assert.equal(back.settings.council, 'agy:gemini-4-neon,agy:claude-opus-5-5');

  // Duplicate council additions and replacements are rejected
  assert.equal(addCouncilMember(saved, 'agy:claude-opus-5-5').council, saved.council);
  assert.equal(replaceCouncilMember(saved, 0, 'agy:claude-opus-5-5').council, saved.council);

  // Non-council step (risk-check) starts at default ('') and cycles to distinct models, then back to default
  const risk1 = cycleStepModel(saved, saved, 'risk-check', 1);
  assert.equal(risk1.changed, true);
  assert.equal(risk1.settings.steps?.['risk-check'], 'agy:claude-opus-5-5');
  const risk2 = cycleStepModel(saved, risk1.settings, 'risk-check', 1);
  assert.equal(risk2.settings.steps?.['risk-check'], 'codex:gpt-6.2-sol');
  const riskBackToDefault = cycleStepModel(saved, risk2.settings, 'risk-check', 1);
  assert.equal(riskBackToDefault.settings.steps?.['risk-check'], '');

  // Single-model workflow with no discovered models reports changed=false;
  // cycling right through 2 discovered alternatives visits each once and returns to empty council
  const single = { ...defaultSettings, harness: 'agy', model: 'gemini-4-neon', council: '' };
  assert.equal(cycleStepModel(single, single, 'code', 1).changed, false);
  const discovered = ['codex:first', 'codex:second'];
  const code1 = cycleStepModel(single, single, 'code', 1, '', discovered);
  assert.equal(code1.changed, true);
  assert.equal(code1.settings.council, 'codex:first');
  const code2 = cycleStepModel(single, code1.settings, 'code', 1, '', discovered);
  assert.equal(code2.settings.council, 'codex:second');
  const codeBack = cycleStepModel(single, code2.settings, 'code', 1, '', discovered);
  assert.equal(codeBack.settings.council, '');
});
