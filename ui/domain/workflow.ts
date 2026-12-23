import { agentLabel, type Agent, type Phase, type Review } from './review.js';
import {
  effortSteps,
  type EffortStep,
  normalizedMaxParallel,
  stepModelKeys,
  type ModelStep,
  type Settings,
} from './setup.js';

export type WorkflowStep = {
  id: string;
  label: string;
  model: string;
  condition: string;
  editable: boolean;
  status?: string;
  error?: string;
  agent?: Agent;
  phase?: Phase;
};

export const defaultSettings: Settings = {
  harness: 'claude',
  model: '',
  effort: 'high',
  council: '',
};

export const codeFinderModelLimit = 2;

export function codeFinderIndex(id: string): number | undefined {
  if (id === 'code') return 0;
  const match = /^code-(\d+)$/.exec(id);
  return match ? Number(match[1]) - 1 : undefined;
}

const preparationPhases = [
  ['preflight', 'Check access'],
  ['metadata', 'Read PR'],
  ['clone', 'Clone repository'],
  ['checkout', 'Checkout PR commit'],
  ['diff', 'Fetch diff'],
] as const;

export function elapsed(activity: { started: number; ended?: number }, now: number) {
  return Math.max(0, Math.floor((activity.ended ?? now) - activity.started));
}

function phaseLabel(phase: Phase): string {
  return (
    preparationPhases.find(([id]) => id === phase.id)?.[1] ??
    (phase.id === 'publish' ? 'Publish' : phase.name)
  );
}

export function reviewStage(review: Review): string {
  if (review.status !== 'running') return review.status;
  const phase = review.phases?.find((item) => item.status === 'running');
  if (phase) return phaseLabel(phase);
  const stages = new Set(
    review.agents
      .filter((agent) => agent.status === 'running')
      .map(({ name }) => {
        if (/^(code(-\d+)?|intent|security)$/.test(name)) return 'Finders';
        if (name === 'editor' || name.startsWith('verifier-')) return 'Verifiers';
        return agentLabel(name);
      }),
  );
  return [...stages].join(' + ') || 'Preparing next step';
}

export function currentActivity(review: Review, now: number): string {
  const phase = review.phases?.find((item) => item.status === 'running');
  if (phase) return `${phaseLabel(phase)} · ${elapsed(phase, now)}s`;
  const active = review.agents.filter((agent) => agent.status === 'running');
  if (active.length) {
    const multipleCode =
      (review.route?.code_finder_models ?? 0) > 1 ||
      review.agents.some((agent) => /^code-\d+$/.test(agent.name));
    return active
      .map((agent) => {
        const label =
          agent.name === 'code' && multipleCode ? 'Code Finder 1' : agentLabel(agent.name);
        return `${label} · ${elapsed(agent, now)}s`;
      })
      .join(' | ');
  }
  return `${review.status === 'running' ? 'Preparing next step' : review.status} · ${elapsed(review, now)}s total`;
}

export function modelTarget(value: string, harness: string): string {
  return value.includes(':') ? value : `${harness}:${value}`;
}

export function councilMembers(settings: Settings): string[] {
  return settings.council
    ? settings.council
        .split(',')
        .map((value) => value.trim())
        .filter(Boolean)
        .map((value) => modelTarget(value, settings.harness))
    : [];
}

export function addCouncilMember(settings: Settings, target: string): Settings {
  const trimmed = target.trim();
  if (!trimmed) return settings;
  const normalized = modelTarget(trimmed, settings.harness);
  const members = councilMembers(settings);
  if (members.includes(normalized)) return settings;
  return { ...settings, council: [...members, normalized].join(',') };
}

export function replaceCouncilMember(settings: Settings, index: number, target: string): Settings {
  const members = councilMembers(settings);
  if (index < 0 || index >= members.length) return settings;
  const trimmed = target.trim();
  if (!trimmed) {
    members.splice(index, 1);
    return { ...settings, council: members.join(',') };
  }
  const normalized = modelTarget(trimmed, settings.harness);
  if (members.some((member, i) => i !== index && member === normalized)) return settings;
  members[index] = normalized;
  return { ...settings, council: members.join(',') };
}

export function removeCouncilMember(settings: Settings, index: number): Settings {
  const members = councilMembers(settings);
  if (index < 0 || index >= members.length) return settings;
  members.splice(index, 1);
  return { ...settings, council: members.join(',') };
}

export function moveCouncilMember(settings: Settings, index: number, delta: -1 | 1): Settings {
  const members = councilMembers(settings);
  const next = index + delta;
  if (index < 0 || index >= members.length || next < 0 || next >= members.length) return settings;
  const [item] = members.splice(index, 1);
  members.splice(next, 0, item);
  return { ...settings, council: members.join(',') };
}

export function trimUnusedCouncilMembers(settings: Settings): Settings {
  const members = councilMembers(settings);
  if (members.length <= codeFinderModelLimit) return settings;
  return { ...settings, council: members.slice(0, codeFinderModelLimit).join(',') };
}

export function workflowModelName(settings: Settings, defaultModel: string) {
  return (
    settings.model ||
    (settings.harness === 'claude' ? defaultModel || '(daemon default)' : '(choose a model)')
  );
}

export function codeModels(settings: Settings, defaultModel: string): string[] {
  const members = councilMembers(settings);
  return members.length
    ? members
    : [modelTarget(workflowModelName(settings, defaultModel), settings.harness)];
}

export function workflowSteps(settings: Settings, defaultModel = ''): WorkflowStep[] {
  const reviewModel = modelTarget(workflowModelName(settings, defaultModel), settings.harness);
  const smallStepModels: Record<string, string> = {
    claude: 'claude:haiku',
    codex: 'codex:gpt-5.6-luna',
    agy: 'agy:gemini-4-neon',
  };
  const smallStepModel = smallStepModels[settings.harness] ?? reviewModel;
  const step = (id: ModelStep, condition: string, fallback = reviewModel): WorkflowStep => ({
    id,
    label: agentLabel(id),
    condition,
    editable: true,
    model: settings.steps?.[id] ? modelTarget(settings.steps[id], settings.harness) : fallback,
  });
  const codeSteps = codeModels(settings, defaultModel).slice(0, codeFinderModelLimit);
  return [
    step('risk-check', 'on non-tidying changes with no path or Semgrep risk', smallStepModel),
    {
      id: 'router',
      label: 'Router',
      model: 'rules · no model',
      condition: 'routes the diff',
      editable: false,
    },
    ...codeSteps.map((model, i) => ({
      id: i ? `code-${i + 1}` : 'code',
      label: codeSteps.length > 1 ? `Code Finder ${i + 1}` : 'Code Finder',
      model,
      condition: i ? 'when risk is detected' : 'every PR',
      editable: true,
    })),
    step('intent', 'when description or linked issue exists'),
    step('security', 'when risk is detected or the diff exceeds the Risk Check limit'),
    step('verifier-code', 'when Code Finder has findings', smallStepModel),
    step('verifier-intent', 'when Intent Finder has findings', smallStepModel),
    step('verifier-security', 'when Security Finder has findings', smallStepModel),
    {
      id: 'publish',
      label: 'Publish',
      model: 'local · no model',
      condition: 'combines verified findings and posts review (or saves payload in dry run)',
      editable: false,
    },
  ];
}

export type StepOrigin = 'default' | 'custom' | 'council' | 'unused';

export type SettingChange = {
  id: string;
  label: string;
  before: string;
  after: string;
};

export function inheritedEffort(settings: Settings, step: Pick<WorkflowStep, 'id' | 'model'>) {
  const small = step.id === 'risk-check' || step.id.startsWith('verifier-');
  if (small && !settings.steps?.[step.id as ModelStep]) return 'low';
  if (step.id !== 'risk-check') return settings.effort;
  if (step.model.startsWith('claude:')) return 'low';
  return step.model.split(':').slice(1).join(':') === workflowModelName(settings, '')
    ? settings.effort
    : 'auto';
}

export function stepEffort(settings: Settings, step: Pick<WorkflowStep, 'id' | 'model'>) {
  return settings.stepEfforts?.[step.id as EffortStep] || inheritedEffort(settings, step);
}

export function workflowModelSettings(settings: Settings, defaultModel = '') {
  const steps = workflowSteps(settings, defaultModel);
  const sections = [
    { section: 'Pre-review', ids: ['risk-check'] },
    {
      section: 'Code review · Finders → Verifier',
      ids: [
        ...steps.filter((step) => step.id.startsWith('code')).map((step) => step.id),
        'verifier-code',
      ],
    },
    { section: 'Intent review · Finder → Verifier', ids: ['intent', 'verifier-intent'] },
    { section: 'Security review · Finder → Verifier', ids: ['security', 'verifier-security'] },
  ];
  const originFor = (id: string): StepOrigin => {
    if (codeFinderIndex(id) !== undefined) return settings.council ? 'council' : 'default';
    return settings.steps?.[id as ModelStep] ? 'custom' : 'default';
  };
  return [
    ...sections.flatMap(({ section, ids }) =>
      ids.flatMap((id) =>
        steps
          .filter((step) => step.id === id)
          .map((step) => ({ ...step, section, origin: originFor(step.id) })),
      ),
    ),
    ...codeModels(settings, defaultModel)
      .slice(codeFinderModelLimit)
      .map((model, i) => ({
        id: `code-${i + codeFinderModelLimit + 1}`,
        label: `Unused model ${i + codeFinderModelLimit + 1}`,
        model,
        section: 'Unused council entries · not run',
        condition:
          'Not run: the router uses only the first two Code Finder models. Edit or remove this entry.',
        editable: true,
        origin: 'unused' as StepOrigin,
      })),
  ];
}

export function draftChanges(saved: Settings, draft: Settings, defaultModel = ''): SettingChange[] {
  const changes: SettingChange[] = [];
  if (saved.harness !== draft.harness)
    changes.push({
      id: 'harness',
      label: 'Default CLI',
      before: saved.harness,
      after: draft.harness,
    });
  if (saved.model !== draft.model)
    changes.push({
      id: 'model',
      label: 'Default model',
      before: workflowModelName(saved, defaultModel),
      after: workflowModelName(draft, defaultModel),
    });
  if (saved.effort !== draft.effort)
    changes.push({ id: 'effort', label: 'Effort', before: saved.effort, after: draft.effort });
  const savedParallel = normalizedMaxParallel(saved);
  const draftParallel = normalizedMaxParallel(draft);
  if (savedParallel !== draftParallel)
    changes.push({
      id: 'parallel',
      label: 'Parallel reviews',
      before: savedParallel,
      after: draftParallel,
    });
  if (saved.council !== draft.council)
    changes.push({
      id: 'council',
      label: 'Code Finder council',
      before: saved.council || '(default)',
      after: draft.council || '(default)',
    });
  for (const step of Object.keys(stepModelKeys) as ModelStep[]) {
    const before = saved.steps?.[step] ?? '';
    const after = draft.steps?.[step] ?? '';
    if (before !== after)
      changes.push({
        id: step,
        label: agentLabel(step),
        before: before ? modelTarget(before, saved.harness) : '(default)',
        after: after ? modelTarget(after, draft.harness) : '(default)',
      });
  }
  for (const step of effortSteps) {
    const before = saved.stepEfforts?.[step] || '(inherit)';
    const after = draft.stepEfforts?.[step] || '(inherit)';
    if (before !== after)
      changes.push({
        id: `${step}-effort`,
        label: `${step === 'code' ? 'Code Finder 1' : agentLabel(step)} effort`,
        before,
        after,
      });
  }
  return changes;
}

export function stepDraftDiff(
  saved: Settings,
  draft: Settings,
  stepId: string,
  defaultModel = '',
): { before: string; after: string } | undefined {
  const before = workflowModelSettings(saved, defaultModel).find((s) => s.id === stepId)?.model;
  const after = workflowModelSettings(draft, defaultModel).find((s) => s.id === stepId)?.model;
  const prev = saved.stepEfforts?.[stepId as EffortStep] || '(inherit)';
  const next = draft.stepEfforts?.[stepId as EffortStep] || '(inherit)';
  if (prev !== next)
    return before === after
      ? { before: prev, after: next }
      : { before: `${before ?? '(none)'} [${prev}]`, after: `${after ?? '(removed)'} [${next}]` };
  if (before === after) return undefined;
  return { before: before ?? '(none)', after: after ?? '(removed)' };
}

export function uniqueEditableModels(
  steps: readonly { editable: boolean; model: string }[],
): string[] {
  return [...new Set(steps.filter((step) => step.editable).map((step) => step.model))];
}

export function cycleModelRing(
  saved: Settings,
  current: Settings,
  defaultModel = '',
  discovered: readonly string[] = [],
): string[] {
  const seen = new Set<string>();
  const add = (model: string) => {
    const trimmed = model.trim();
    if (trimmed && !trimmed.includes('(')) seen.add(trimmed);
  };
  for (const model of uniqueEditableModels(workflowModelSettings(saved, defaultModel))) add(model);
  for (const model of discovered) add(model);
  for (const model of uniqueEditableModels(workflowModelSettings(current, defaultModel)))
    add(model);
  return [...seen];
}

export function cycleStepModel(
  saved: Settings,
  current: Settings,
  id: string,
  delta: -1 | 1,
  defaultModel = '',
  discovered: readonly string[] = [],
): { settings: Settings; changed: boolean } {
  const ring = cycleModelRing(saved, current, defaultModel, discovered);
  const index = codeFinderIndex(id);
  const step = workflowModelSettings(current, defaultModel).find((entry) => entry.id === id);
  if (!step?.editable) return { settings: current, changed: false };
  if (index !== undefined) {
    const members = councilMembers(current);
    if (id === 'code' && members.length <= 1) {
      const fallback = modelTarget(workflowModelName(current, defaultModel), current.harness);
      const options = ['', ...ring.filter((model) => model !== fallback)];
      if (options.length < 2) return { settings: current, changed: false };
      const currentValue = members.length === 1 && members[0] !== fallback ? members[0] : '';
      const idx = options.indexOf(currentValue);
      const next = options[(idx === -1 ? 0 : idx + delta + options.length) % options.length];
      return {
        settings: next ? { ...current, council: next } : { ...current, council: '' },
        changed: true,
      };
    }
    const otherMembers = new Set(members.filter((_, i) => i !== index));
    const available = ring.filter((model) => !otherMembers.has(model));
    if (available.length < 2) return { settings: current, changed: false };
    const idx = available.indexOf(step.model);
    const next = available[(idx === -1 ? 0 : idx + delta + available.length) % available.length];
    return { settings: chooseStepModel(current, id, next, defaultModel), changed: true };
  }
  const fallback = workflowModelSettings(
    { ...current, steps: { ...current.steps, [id]: '' } },
    defaultModel,
  ).find((entry) => entry.id === id)?.model;
  const options = ['', ...ring.filter((model) => model !== fallback)];
  if (options.length < 2) return { settings: current, changed: false };
  const currentOverride = current.steps?.[id as ModelStep] ?? '';
  const currentValue = currentOverride && currentOverride !== fallback ? currentOverride : '';
  const idx = options.indexOf(currentValue);
  const next = options[(idx === -1 ? 0 : idx + delta + options.length) % options.length];
  return { settings: chooseStepModel(current, id, next, defaultModel), changed: true };
}

export function chooseStepModel(
  settings: Settings,
  id: string,
  target: string,
  defaultModel = '',
): Settings {
  const index = codeFinderIndex(id);
  if (index !== undefined) {
    const members = codeModels(settings, defaultModel);
    if (!settings.council && !target) return settings;
    if (!target) members.splice(index, 1);
    else members[index] = target;
    return { ...settings, council: members.join(',') };
  }
  if (id === 'router' || id === 'publish') return settings;
  return { ...settings, steps: { ...settings.steps, [id]: target } };
}

export function liveWorkflow(steps: WorkflowStep[], review: Review): WorkflowStep[] {
  const known = new Set(steps.map((step) => step.id));
  const extra: WorkflowStep[] = review.agents
    .filter((agent) => !known.has(agent.name))
    .map((agent) => ({
      id: known.has(agent.id) ? `${agent.name}:${agent.id}` : agent.id,
      label: agentLabel(agent.name),
      model: agent.retry ? `${agent.model} · ${agent.retry}` : agent.model,
      condition: '',
      editable: false,
      agent,
      error: agent.error,
      status: agent.status,
    }));
  const preparation: WorkflowStep[] = review.phases?.length
    ? preparationPhases.map(([id, label]) => {
        const phase = review.phases?.find((item) => item.id === id);
        return {
          id: `phase-${id}`,
          label,
          model: 'local · no model',
          condition: '',
          editable: false,
          phase,
          status: phase?.status ?? (review.status === 'running' ? 'pending' : 'not run'),
        };
      })
    : [];
  const multipleCode =
    steps.some((step) => /^code-\d+$/.test(step.id)) ||
    review.agents.some((agent) => /^code-\d+$/.test(agent.name));
  return [
    ...preparation,
    ...steps.map((step) => {
      const normalized =
        step.id === 'code' && multipleCode ? { ...step, label: 'Code Finder 1' } : step;
      const agent = review.agents.find((agent) => agent.name === normalized.id);
      if (agent)
        return {
          ...normalized,
          agent,
          model: agent.retry ? `${agent.model} · ${agent.retry}` : agent.model,
          status: agent.status,
          error: agent.error,
        };
      if (normalized.id === 'router')
        return {
          ...normalized,
          status: review.route ? 'done' : review.status === 'running' ? 'pending' : 'not run',
        };
      if (normalized.id === 'publish') {
        const phase = review.phases?.find((item) => item.id === 'publish');
        if (phase) return { ...normalized, phase, status: phase.status };
        return {
          ...normalized,
          status:
            review.status === 'done' ? 'done' : review.status === 'running' ? 'pending' : 'not run',
        };
      }
      const skipped =
        review.route &&
        (normalized.id === 'risk-check' ||
          (normalized.id === 'intent' && !review.route.run_intent_finder) ||
          (normalized.id === 'security' && !review.route.run_security_finder) ||
          (normalized.id === 'verifier-intent' && !review.route.run_intent_finder) ||
          (normalized.id === 'verifier-security' && !review.route.run_security_finder) ||
          (/^code-\d+$/.test(normalized.id) &&
            Number(normalized.id.slice(5)) > (review.route.code_finder_models ?? 1)));
      return {
        ...normalized,
        status: skipped ? 'skipped' : review.status === 'running' ? 'pending' : 'not run',
      };
    }),
    ...extra,
  ];
}
