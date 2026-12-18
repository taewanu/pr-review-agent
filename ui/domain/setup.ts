export const stepModelKeys = {
  'risk-check': 'RISK_CHECK_MODEL',
  intent: 'INTENT_FINDER_MODEL',
  security: 'SECURITY_FINDER_MODEL',
  'verifier-code': 'CODE_VERIFIER_MODEL',
  'verifier-intent': 'INTENT_VERIFIER_MODEL',
  'verifier-security': 'SECURITY_VERIFIER_MODEL',
} as const;
export type ModelStep = keyof typeof stepModelKeys;
export type Settings = {
  harness: string;
  model: string;
  effort: string;
  council: string;
  maxParallel?: string;
  steps?: Partial<Record<ModelStep, string>>;
};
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

export const isHarness = (value: string): value is Harness =>
  harnesses.some((harness) => harness === value);

export function isValidMaxParallel(value: string): boolean {
  return (
    /^[1-9]\d*$/.test(value) && Number(value) >= maxParallelMin && Number(value) <= maxParallelMax
  );
}

export function normalizedMaxParallel(settings: Settings): string {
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
  return fields.every((key) => {
    const field = record[key];
    return typeof field === 'string' && field.length <= 2000;
  });
}

export function saveArguments(settings: Settings, probe: boolean): string[] {
  if (!isHarness(settings.harness)) throw new Error('Choose a supported CLI.');
  if (!settings.model && settings.harness !== 'claude')
    throw new Error('Choose a model for Codex or Antigravity before saving.');
  if (!efforts.some((effort) => effort === settings.effort))
    throw new Error('Choose a supported effort level.');
  if (
    settings.maxParallel !== undefined &&
    settings.maxParallel !== '' &&
    !isValidMaxParallel(settings.maxParallel)
  )
    throw new Error(`Choose a parallel review count from ${maxParallelMin} to ${maxParallelMax}.`);
  const args = [
    '--harness',
    settings.harness,
    '--effort',
    settings.effort,
    '--council-models',
    settings.council,
  ];
  if (settings.maxParallel) args.push('--max-parallel', settings.maxParallel);
  if (settings.model) args.push('--model', settings.model);
  for (const step of Object.keys(stepModelKeys) as ModelStep[])
    if (settings.steps?.[step] !== undefined)
      args.push('--step-model', step, settings.steps[step] ?? '');
  if (!probe) args.push('--no-test-call');
  return args;
}
