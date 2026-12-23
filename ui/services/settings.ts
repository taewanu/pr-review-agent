import { readFileSync, mkdirSync, writeFileSync, renameSync, unlinkSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { root } from './backend.js';
import {
  settingKeys,
  stepEffortKeys,
  stepModelKeys,
  isSettingsRecord,
  isSettingsPatch,
  type Settings,
  type SetupDraft,
  type SettingsPatch,
} from '../domain/setup.js';

const stateDir = join(homedir(), '.pr-review-agent');
const viewPath = join(stateDir, 'ink-review-view');
export type ReviewView = 'diagram' | 'list';

export function readReviewView(): ReviewView {
  try {
    return readFileSync(viewPath, 'utf8').trim() === 'list' ? 'list' : 'diagram';
  } catch {
    return 'diagram';
  }
}

export function writeReviewView(view: ReviewView) {
  mkdirSync(stateDir, { recursive: true, mode: 0o700 });
  const tmp = `${viewPath}.${process.pid}.tmp`;
  writeFileSync(tmp, view, { mode: 0o600 });
  renameSync(tmp, viewPath);
}
const draftPath = join(
  stateDir,
  `ink-setup-${createHash('sha256').update(root).digest('hex').slice(0, 12)}.json`,
);

export function readConfiguration(effective = false): { settings: Settings; defaultModel: string } {
  const result = spawnSync('bash', [join(root, 'bin/tui-settings.sh')], {
    cwd: root,
    encoding: 'utf8',
    env: { ...process.env, PRA_TUI_EFFECTIVE: effective ? '1' : '0' },
  });
  if (result.status !== 0)
    throw new Error(
      result.stderr || 'Could not read settings. Check that bash and jq are installed.',
    );
  const configuration = JSON.parse(result.stdout) as { settings: unknown; defaultModel: unknown };
  if (!isSettingsRecord(configuration.settings) || typeof configuration.defaultModel !== 'string')
    throw new Error(
      'The saved configuration is invalid. Run bash bin/setup-model.sh to repair it.',
    );
  return { settings: configuration.settings, defaultModel: configuration.defaultModel };
}

export function readDraft(): SetupDraft | undefined {
  try {
    const draft = JSON.parse(readFileSync(draftPath, 'utf8')) as {
      version: unknown;
      patch: unknown;
      baseHarness: unknown;
    } | null;
    if (draft?.version === 1 && isSettingsPatch(draft.patch)) return { patch: draft.patch };
    if (
      draft?.version === 2 &&
      typeof draft.baseHarness === 'string' &&
      draft.baseHarness.length <= 2000 &&
      isSettingsPatch(draft.patch)
    )
      return { baseHarness: draft.baseHarness, patch: draft.patch };
  } catch {
    /* No saved setup prompts. */
  }
}

export function writeDraft(baseHarness: string, patch: SettingsPatch) {
  mkdirSync(stateDir, { recursive: true, mode: 0o700 });
  const tmp = `${draftPath}.${process.pid}.tmp`;
  writeFileSync(tmp, JSON.stringify({ version: 2, baseHarness, patch }), { mode: 0o600 });
  renameSync(tmp, draftPath);
}

export function clearDraft() {
  try {
    unlinkSync(draftPath);
  } catch {
    /* Already absent. */
  }
}

export const environmentOverrides = () =>
  [
    ...Object.values(settingKeys),
    ...Object.values(stepModelKeys),
    ...Object.values(stepEffortKeys),
  ].filter((key) => process.env[key]);
