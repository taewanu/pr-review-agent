import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cpSync, mkdtempSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { root } from '../services/backend.js';

test('setup opening stays clean, accepted edits resume, and repaired settings can save', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'pra-setup-test-'));
  try {
    for (const path of ['ui', 'bin', 'daemon', 'package.json', 'tsconfig.json'])
      cpSync(join(root, path), join(scratch, path), {
        recursive: true,
        filter: (path) => !path.includes('/dist'),
      });
    symlinkSync(join(root, 'node_modules'), join(scratch, 'node_modules'), 'dir');
    const result = spawnSync(
      process.execPath,
      ['--import', 'tsx', 'ui/tests/fixtures/setup-lifecycle.tsx'],
      { cwd: scratch, env: { ...process.env, HOME: scratch }, encoding: 'utf8', timeout: 30000 },
    );
    const detail =
      result.stdout + result.stderr ||
      `signal=${result.signal ?? 'none'} error=${result.error?.message ?? 'none'}`;
    assert.equal(result.status, 0, detail);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});
