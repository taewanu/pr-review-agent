import { agentLabel, type Agent, type Review } from './review.js';
import { type ModelStep, type Settings } from './setup.js';

export type WorkflowStep = {
  id: string;
  label: string;
  model: string;
  condition: string;
  editable: boolean;
  status?: string;
  agent?: Agent;
};

export const defaultSettings: Settings = {
  harness: 'claude',
  model: '',
  effort: 'high',
  council: '',
};

export function modelTarget(value: string, harness: string): string {
  return value.includes(':') ? value : `${harness}:${value}`;
}

export function codeModels(settings: Settings, defaultModel: string): string[] {
  return settings.council
    ? settings.council.split(',').map((value) => modelTarget(value.trim(), settings.harness))
    : [modelTarget(settings.model || defaultModel || '(default)', settings.harness)];
}

export function workflowSteps(settings: Settings, defaultModel = ''): WorkflowStep[] {
  const reviewModel = modelTarget(settings.model || defaultModel || '(default)', settings.harness);
  const step = (id: ModelStep, condition: string, fallback = reviewModel): WorkflowStep => ({
    id,
    label: agentLabel(id),
    condition,
    editable: true,
    model: settings.steps?.[id] ? modelTarget(settings.steps[id], settings.harness) : fallback,
  });
  return [
    step(
      'risk-check',
      'when path/Semgrep risk is absent; not tidying',
      settings.harness === 'claude' ? 'claude:haiku' : reviewModel,
    ),
    {
      id: 'router',
      label: 'Router',
      model: 'rules · no model',
      condition: 'routes the diff',
      editable: false,
    },
    ...codeModels(settings, defaultModel).map((model, i) => ({
      id: i ? `code-${i + 1}` : 'code',
      label: `Code Finder${i ? ` ${i + 1}` : ''}`,
      model,
      condition: i ? 'when router requests council members' : 'every PR',
      editable: true,
    })),
    step('intent', 'when description or linked issue exists'),
    step('security', 'when risk is detected'),
    step('verifier-code', 'when Code Finder has findings'),
    step('verifier-intent', 'when Intent Finder has findings'),
    step('verifier-security', 'when Security Finder has findings'),
  ];
}

export function chooseStepModel(
  settings: Settings,
  id: string,
  target: string,
  defaultModel = '',
): Settings {
  if (id === 'code' || /^code-\d+$/.test(id)) {
    const members = codeModels(settings, defaultModel);
    const index = id === 'code' ? 0 : Number(id.slice(5)) - 1;
    if (!settings.council && !target) return settings;
    if (!target) members.splice(index, 1);
    else members[index] = target;
    return { ...settings, council: members.join(',') };
  }
  if (id === 'router') return settings;
  return { ...settings, steps: { ...settings.steps, [id]: target } };
}

export function liveWorkflow(steps: WorkflowStep[], review: Review): WorkflowStep[] {
  const known = new Set(steps.map((step) => step.id));
  const extra = review.agents
    .filter((agent) => !known.has(agent.name))
    .map((agent) => ({
      id: agent.name,
      label: agentLabel(agent.name),
      model: agent.model,
      condition: '',
      editable: false,
    }));
  return [...steps, ...extra].map((step) => {
    const agent = review.agents.find((agent) => agent.name === step.id);
    if (agent) return { ...step, agent, model: agent.model, status: agent.status };
    if (step.id === 'router')
      return {
        ...step,
        status: review.route ? 'done' : review.status === 'running' ? 'pending' : 'not run',
      };
    const skipped =
      review.route &&
      (step.id === 'risk-check' ||
        (step.id === 'intent' && !review.route.run_intent_finder) ||
        (step.id === 'security' && !review.route.run_security_finder) ||
        (/^code-\d+$/.test(step.id) &&
          Number(step.id.slice(5)) > (review.route.code_finder_models ?? 1)));
    return {
      ...step,
      status: skipped ? 'skipped' : review.status === 'running' ? 'pending' : 'not run',
    };
  });
}
