export type Settings = { harness: string; model: string; effort: string; council: string };
export const settingKeys = {
  harness: 'REVIEW_HARNESS',
  model: 'REVIEW_MODEL',
  effort: 'REVIEW_EFFORT',
  council: 'CODE_FINDER_COUNCIL_MODELS',
};
export const harnesses = ['claude', 'codex', 'agy'];
export const efforts = ['low', 'medium', 'high', 'xhigh', 'max'];

export function isSettingsRecord(value: unknown): value is Settings {
  if (!value || typeof value !== 'object') return false;
  const record = value as Record<string, unknown>;
  return Object.keys(settingKeys).every(
    (key) => typeof record[key] === 'string' && (record[key] as string).length <= 2000,
  );
}

export function isSettings(value: unknown): value is Settings {
  return isSettingsRecord(value) && harnesses.includes(value.harness);
}

export function saveArguments(settings: Settings, probe: boolean): string[] {
  if (!harnesses.includes(settings.harness)) throw new Error('Choose a supported CLI.');
  if (!settings.model && settings.harness !== 'claude')
    throw new Error('Choose a model for Codex or Antigravity before saving.');
  if (!efforts.includes(settings.effort)) throw new Error('Choose a supported effort level.');
  const args = [
    '--harness',
    settings.harness,
    '--effort',
    settings.effort,
    '--council-models',
    settings.council,
  ];
  if (settings.model) args.push('--model', settings.model);
  if (!probe) args.push('--no-test-call');
  return args;
}
