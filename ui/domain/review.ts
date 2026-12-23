export type ProgressEvent = {
  version: 1;
  time: number;
  event: string;
  review: string;
  run?: string;
  name?: string;
  id?: string;
  model?: string;
  harness?: string;
  code?: number;
  error?: string;
  tokens?: number;
  cost?: number;
  message?: string;
  route?: {
    pr_kind?: string;
    risky?: boolean;
    code_finder_models?: number;
    run_intent_finder?: boolean;
    run_security_finder?: boolean;
  };
};
export type ContextOutcome =
  'serena' | 'partial' | 'fallback' | 'local' | 'skipped' | 'unavailable';
export type Agent = {
  id: string;
  name: string;
  model: string;
  status: string;
  started: number;
  ended?: number;
  error?: string;
  tokens?: number;
  cost?: number;
  retry?: string;
};
export type Phase = Omit<Agent, 'model' | 'tokens' | 'cost' | 'error'>;
export type Review = {
  id: string;
  label: string;
  status: string;
  started: number;
  ended?: number;
  route?: ProgressEvent['route'];
  agents: Agent[];
  phases?: Phase[];
  message?: string;
  dryRunResultsPath?: string;
  contextOutcome?: ContextOutcome;
};
export type DashboardState = { reviews: Review[]; messages: string[] };
export const emptyState = (): DashboardState => ({ reviews: [], messages: [] });

export function costSummary(agents: Agent[]): string {
  if (!agents.length) return '—';
  const reported = agents.reduce((sum, agent) => sum + (agent.cost ?? 0), 0);
  if (agents.some((agent) => agent.cost === undefined))
    return reported > 0 ? `unknown ($${reported.toFixed(3)} reported)` : 'unknown';
  return `$${reported.toFixed(3)}`;
}

export function clean(text: string): string {
  return text
    .replace(/\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))/g, '')
    .replace(/[\x00-\x1f\x7f-\x9f]/g, ' ')
    .slice(0, 400);
}

export function parseEvent(line: string): ProgressEvent | undefined {
  try {
    const e = JSON.parse(line) as Record<string, unknown> | null;
    if (
      e?.version !== 1 ||
      typeof e.event !== 'string' ||
      typeof e.review !== 'string' ||
      !Number.isFinite(e.time)
    )
      return;
    for (const key of ['run', 'name', 'id', 'model', 'harness', 'message', 'error']) {
      if (e[key] !== undefined && typeof e[key] !== 'string') return;
    }
    for (const key of ['code', 'tokens', 'cost']) {
      if (
        e[key] !== undefined &&
        (typeof e[key] !== 'number' || !Number.isFinite(e[key]) || e[key] < 0)
      )
        return;
    }
    if (e.route !== undefined && (e.route === null || typeof e.route !== 'object')) return;
    if (e.route) {
      const route = e.route as Record<string, unknown>;
      if (route.pr_kind !== undefined && typeof route.pr_kind !== 'string') return;
      if (
        route.code_finder_models !== undefined &&
        (!Number.isInteger(route.code_finder_models) || (route.code_finder_models as number) < 0)
      )
        return;
      for (const key of ['risky', 'run_intent_finder', 'run_security_finder']) {
        if (route[key] !== undefined && typeof route[key] !== 'boolean') return;
      }
    }
    if (
      ![
        'message',
        'error',
        'review-start',
        'review-end',
        'agent-start',
        'agent-end',
        'phase-start',
        'phase-end',
        'route',
        'dry-run-results',
        'context',
      ].includes(e.event)
    )
      return;
    const contextName = typeof e.name === 'string' ? e.name : '';
    if (
      e.event === 'context' &&
      !['serena', 'partial', 'fallback', 'local', 'skipped', 'unavailable'].includes(contextName)
    )
      return;
    return e as ProgressEvent;
  } catch {
    return;
  }
}

const reviewHistoryLimit = 9;
const isCompleted = (review: Review) => review.status !== 'running' && review.status !== 'skipped';
const isSavedResult = (review: Review) => review.status === 'skipped';

function retainHistory(
  reviews: Review[],
  inHistory: (review: Review) => boolean,
  limit: number,
): Review[] {
  const retained = new Set(
    reviews
      .filter(inHistory)
      .sort((a, b) => (a.ended ?? a.started) - (b.ended ?? b.started))
      .slice(-limit),
  );
  return reviews.filter((review) => !inHistory(review) || retained.has(review));
}

export function reduceEvent(state: DashboardState, e: ProgressEvent): DashboardState {
  const skippedResult =
    e.event === 'dry-run-results' && e.name === 'skipped' && e.message
      ? clean(e.message)
      : undefined;
  const label = clean(e.review);
  if (skippedResult) {
    const latest = state.reviews.filter((review) => review.label === label).at(-1);
    if (latest?.status === 'running' || latest?.dryRunResultsPath === skippedResult) return state;
  }

  const next: DashboardState = {
    reviews: state.reviews.map((r) => ({
      ...r,
      agents: r.agents.map((a) => ({ ...a })),
      phases: (r.phases ?? []).map((phase) => ({ ...phase })),
    })),
    messages: [...state.messages],
  };
  if (e.message) next.messages = [...next.messages, clean(e.message)].slice(-40);
  if (e.review === 'daemon') return next;
  const reviewId = skippedResult ? `saved:${label}` : `${e.review}${e.run ? `@${e.run}` : ''}`;
  let review = next.reviews.find((r) => r.id === reviewId);
  if (!review || e.event === 'review-start' || skippedResult) {
    review = {
      id: reviewId,
      label,
      status: 'running',
      started: e.time,
      agents: [],
      phases: [],
    };
    // Saved results and real attempts have separate limits so replay cannot evict a workflow.
    const history = next.reviews.filter(
      (r) => r.id !== reviewId && !(r.status === 'skipped' && r.label === label),
    );
    next.reviews = [
      ...retainHistory(
        history,
        skippedResult ? isSavedResult : isCompleted,
        reviewHistoryLimit - 1,
      ),
      review,
    ];
  }
  if (e.event === 'route') review.route = e.route;
  if (e.event === 'context') review.contextOutcome = e.name as ContextOutcome;
  if (e.event === 'dry-run-results' && e.message) review.dryRunResultsPath = clean(e.message);
  if (e.message) review.message = clean(e.message);
  if (skippedResult) {
    review.status = 'skipped';
    review.ended = e.time;
  }
  if (e.event === 'review-end') {
    review.status = e.code === 0 ? 'done' : 'failed';
    review.ended = e.time;
    for (const agent of review.agents)
      if (agent.status === 'running') {
        agent.status = 'interrupted';
        agent.ended = e.time;
      }
    for (const phase of review.phases ?? [])
      if (phase.status === 'running') {
        phase.status = e.code === 0 ? 'interrupted' : 'failed';
        phase.ended = e.time;
      }
    next.reviews = retainHistory(next.reviews, isCompleted, reviewHistoryLimit);
  }
  if (e.event === 'phase-start' || e.event === 'phase-end') {
    if (review.status !== 'running') return next;
    const phases = (review.phases ??= []);
    const id = e.name ?? 'preparation';
    let phase = phases.find((item) => item.id === id);
    if (!phase) {
      phase = { id, name: clean(id), status: 'running', started: e.time };
      phases.push(phase);
    }
    if (e.event === 'phase-end') {
      phase.status = e.code === 0 ? 'done' : 'failed';
      phase.ended = e.time;
    }
  }
  if (e.event === 'agent-start' || e.event === 'agent-end') {
    if (review.status !== 'running' && e.event === 'agent-start') return next;
    const id = e.id ?? e.name ?? 'agent';
    let agent = review.agents.find((a) => a.id === id);
    if (!agent) {
      agent = {
        id,
        name: clean(e.name ?? 'agent'),
        model: clean(`${e.harness ?? ''}:${e.model ?? ''}`),
        status: 'running',
        started: e.time,
      };
      review.agents.push(agent);
    }
    if (e.event === 'agent-start') {
      agent.name = clean(e.name ?? agent.name);
      agent.model = clean(`${e.harness ?? ''}:${e.model ?? ''}`);
      agent.status = 'running';
      agent.started = e.time;
      agent.ended = undefined;
      agent.error = undefined;
      agent.tokens = undefined;
      agent.cost = undefined;
      agent.retry = e.message ? clean(e.message) : undefined;
    }
    if (e.event === 'agent-end') {
      agent.status = e.code === 0 ? 'done' : 'failed';
      agent.error = e.code && e.error ? clean(e.error).trim() || undefined : undefined;
      agent.ended = e.time;
      agent.tokens = e.tokens;
      agent.cost = e.cost;
    }
  }
  return next;
}

export function interruptReviews(state: DashboardState, time: number): DashboardState {
  return {
    ...state,
    reviews: retainHistory(
      state.reviews.map((review) =>
        review.status !== 'running'
          ? review
          : {
              ...review,
              status: 'interrupted',
              ended: time,
              agents: review.agents.map((agent) =>
                agent.status !== 'running'
                  ? agent
                  : {
                      ...agent,
                      status: 'interrupted',
                      ended: time,
                    },
              ),
              phases: (review.phases ?? []).map((phase) =>
                phase.status !== 'running'
                  ? phase
                  : { ...phase, status: 'interrupted', ended: time },
              ),
            },
      ),
      isCompleted,
      reviewHistoryLimit,
    ),
  };
}

export function agentLabel(name: string): string {
  if (name === 'risk-check') return 'Risk Check';
  if (name === 'editor') return 'Verifier';
  if (name.startsWith('verifier-')) return `Verifier · ${name.slice(9)}`;
  if (name === 'code') return 'Code Finder';
  if (/^code-\d+$/.test(name)) return `Code Finder ${name.slice(5)}`;
  if (name === 'intent') return 'Intent Finder';
  if (name === 'security') return 'Security Finder';
  return name;
}
