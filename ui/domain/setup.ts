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
  if (!probe) args.push('--no-test-call');
  return args;
}
