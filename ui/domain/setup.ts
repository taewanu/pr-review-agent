export const stepModelKeys = {
  'risk-check': 'RISK_CHECK_MODEL',
  intent: 'INTENT_FINDER_MODEL',
  security: 'SECURITY_FINDER_MODEL',
  'verifier-code': 'CODE_VERIFIER_MODEL',
  'verifier-intent': 'INTENT_VERIFIER_MODEL',
  'verifier-security': 'SECURITY_VERIFIER_MODEL',
} as const;
export type ModelStep = keyof typeof stepModelKeys;
export const stepEffortKeys = {
  'risk-check': 'RISK_CHECK_EFFORT',
  code: 'CODE_FINDER_EFFORT',
  'code-2': 'CODE_FINDER_2_EFFORT',
  intent: 'INTENT_FINDER_EFFORT',
  security: 'SECURITY_FINDER_EFFORT',
  'verifier-code': 'CODE_VERIFIER_EFFORT',
  'verifier-intent': 'INTENT_VERIFIER_EFFORT',
  'verifier-security': 'SECURITY_VERIFIER_EFFORT',
} as const;
export type EffortStep = keyof typeof stepEffortKeys;
export const effortSteps = Object.keys(stepEffortKeys) as EffortStep[];
export type Settings = {
  harness: string;
  model: string;
  effort: string;
  council: string;
  maxParallel?: string;
  stepEfforts?: Partial<Record<EffortStep, string>>;
  steps?: Partial<Record<ModelStep, string>>;
};
export type SettingsPatch = Partial<Settings>;
export type SetupDraft = { baseHarness?: string; patch: SettingsPatch };
export const settingKeys = {
  harness: 'REVIEW_HARNESS',
  model: 'REVIEW_MODEL',
  effort: 'REVIEW_EFFORT',
  council: 'CODE_FINDER_COUNCIL_MODELS',
} as const;
const fields = Object.keys(settingKeys) as (keyof typeof settingKeys)[];
export const harnesses = ['claude', 'codex', 'agy'] as const;
export const efforts = ['low', 'medium', 'high', 'xhigh', 'max'] as const;
export const maxParallelMin = 1;
export const maxParallelMax = 16;
export const maxParallelPresets = ['1', '2', '3', '4', '6', '8', '12', '16'] as const;
export type Harness = (typeof harnesses)[number];
export type Effort = (typeof efforts)[number];
export type CatalogModel = { label: string; value: string; hint?: string };

export const isHarness = (value: string): value is Harness =>
  harnesses.some((harness) => harness === value);

export function parseModelCatalog(output: string): CatalogModel[] {
  const models = new Map<string, CatalogModel>();
  for (const line of output.split(/\r?\n/)) {
    const [name, levels] = line.split('\t');
    if (!/^[\w][\w./:-]*$/.test(name) || models.has(name)) continue;
    const hint = levels?.split(',').filter((level) => efforts.some((effort) => effort === level));
    models.set(name, { label: name, value: name, hint: hint?.length ? hint.join(',') : undefined });
  }
  return [...models.values()];
}

export function parseMaxParallel(value: string): string | undefined {
  const trimmed = value.trim();
  if (!/^\d+$/.test(trimmed)) return undefined;
  const numeric = Number(trimmed);
  if (!Number.isInteger(numeric) || numeric < maxParallelMin || numeric > maxParallelMax)
    return undefined;
  return String(numeric);
}

export function isValidMaxParallel(value: string): boolean {
  return parseMaxParallel(value) !== undefined;
}

export function normalizedMaxParallel(settings: Settings): string {
  const parsed = parseMaxParallel(settings.maxParallel ?? '');
  if (parsed) return parsed;
  const value = settings.maxParallel?.trim();
  return value || '1';
}

export function changeHarness(settings: Settings, harness: Harness): Settings {
  return { ...settings, harness, model: harness === settings.harness ? settings.model : '' };
}

export function isSettingsRecord(value: unknown): value is Settings {
  if (!value || typeof value !== 'object') return false;
  const record = value as Record<string, unknown>;
  if (
    record.maxParallel !== undefined &&
    (typeof record.maxParallel !== 'string' || record.maxParallel.length > 16)
  )
    return false;
  if (record.steps !== undefined) {
    if (!record.steps || typeof record.steps !== 'object' || Array.isArray(record.steps))
      return false;
    if (
      Object.entries(record.steps).some(
        ([key, value]) =>
          !Object.hasOwn(stepModelKeys, key) || typeof value !== 'string' || value.length > 2000,
      )
    )
      return false;
  }
  if (record.stepEfforts !== undefined) {
    const levels = record.stepEfforts;
    if (!levels || typeof levels !== 'object' || Array.isArray(levels)) return false;
    if (
      Object.entries(levels).some(
        ([key, value]) =>
          !Object.hasOwn(stepEffortKeys, key) || typeof value !== 'string' || value.length > 32,
      )
    )
      return false;
  }
  return fields.every((key) => {
    const field = record[key];
    return typeof field === 'string' && field.length <= 2000;
  });
}

export function isSettingsPatch(value: unknown): value is SettingsPatch {
  return (
    !!value &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    Object.keys(value).every(
      (key) =>
        Object.hasOwn(settingKeys, key) ||
        key === 'maxParallel' ||
        key === 'steps' ||
        key === 'stepEfforts',
    ) &&
    isSettingsRecord({ harness: '', model: '', effort: '', council: '', ...value })
  );
}

export function mergeSettings(saved: Settings, { baseHarness, patch }: SetupDraft): Settings {
  const { model, effort, ...otherSettings } = patch;
  const sameHarness = patch.harness !== undefined || baseHarness === saved.harness;
  return {
    ...saved,
    ...otherSettings,
    model: (sameHarness ? model : undefined) ?? saved.model,
    effort: (sameHarness ? effort : undefined) ?? saved.effort,
    steps: patch.steps ? { ...saved.steps, ...patch.steps } : saved.steps,
    stepEfforts: patch.stepEfforts
      ? { ...saved.stepEfforts, ...patch.stepEfforts }
      : saved.stepEfforts,
  };
}

export function settingsPatch(saved: Settings, draft: Settings): SettingsPatch {
  const patch: SettingsPatch = {};
  for (const key of fields) {
    if (draft[key] !== saved[key]) patch[key] = draft[key];
  }
  if (patch.harness !== undefined) patch.model = draft.model;
  if (normalizedMaxParallel(saved) !== normalizedMaxParallel(draft))
    patch.maxParallel = draft.maxParallel ?? '';
  const steps = Object.fromEntries(
    Object.entries(draft.steps ?? {}).filter(
      ([key, value]) => value !== (saved.steps?.[key as ModelStep] ?? ''),
    ),
  );
  if (Object.keys(steps).length) patch.steps = steps;
  const stepEfforts = Object.fromEntries(
    Object.entries(draft.stepEfforts ?? {}).filter(
      ([key, value]) => value !== (saved.stepEfforts?.[key as EffortStep] ?? ''),
    ),
  );
  if (Object.keys(stepEfforts).length) patch.stepEfforts = stepEfforts;
  return patch;
}

export function saveArguments(settings: Settings, probe: boolean): string[] {
  if (!isHarness(settings.harness)) throw new Error('Choose a supported CLI.');
  if (!settings.model && settings.harness !== 'claude')
    throw new Error('Choose a model for Codex or Antigravity before saving.');
  if (!efforts.some((effort) => effort === settings.effort))
    throw new Error('Choose a supported effort level.');
  const rawMaxParallel = settings.maxParallel?.trim();
  const parsedMaxParallel = rawMaxParallel ? parseMaxParallel(rawMaxParallel) : undefined;
  if (rawMaxParallel && !parsedMaxParallel)
    throw new Error(`Choose a parallel review count from ${maxParallelMin} to ${maxParallelMax}.`);
  const args = [
    '--harness',
    settings.harness,
    '--effort',
    settings.effort,
    '--council-models',
    settings.council,
  ];
  if (parsedMaxParallel) args.push('--max-parallel', parsedMaxParallel);
  if (settings.model) args.push('--model', settings.model);
  for (const step of Object.keys(stepModelKeys) as ModelStep[])
    if (settings.steps?.[step] !== undefined)
      args.push('--step-model', step, settings.steps[step] ?? '');
  for (const step of effortSteps) {
    const level = settings.stepEfforts?.[step];
    if (level === undefined) continue;
    if (level && !efforts.some((effort) => effort === level))
      throw new Error(`Choose a supported effort for ${step}.`);
    args.push('--step-effort', step, level);
  }
  if (!probe) args.push('--no-test-call');
  return args;
}
