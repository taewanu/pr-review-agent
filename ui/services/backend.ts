import { spawn } from 'node:child_process';
import {
  mkdtempSync,
  writeFileSync,
  openSync,
  readSync,
  closeSync,
  rmSync,
  existsSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { StringDecoder } from 'node:string_decoder';
import { parseEvent, type ProgressEvent } from '../domain/review.js';

const sourceRoot = fileURLToPath(new URL('../../', import.meta.url));
export const root = resolve(
  existsSync(join(sourceRoot, 'daemon')) ? sourceRoot : dirname(sourceRoot),
);
const activeBackends = new Set<{ stop: () => Promise<void> }>();
export async function stopAllBackends() {
  await Promise.all([...activeBackends].map((backend) => backend.stop()));
}

export function capture(
  script: string,
  args: string[] = [],
  signal?: AbortSignal,
): Promise<{ code: number; output: string }> {
  return new Promise((resolve) => {
    let output = '';
    const backend = startBackend(script, args, {
      event: () => {},
      log: (line) => {
        output = (output + line + '\n').slice(-16000);
      },
      close: (code) => {
        signal?.removeEventListener('abort', abort);
        resolve({ code, output });
      },
    });
    const abort = () => {
      void backend.stop();
    };
    signal?.addEventListener('abort', abort, { once: true });
    if (signal?.aborted) abort();
  });
}

// Own exactly one foreground daemon (or review). Never stop a separately installed daemon.
export function startBackend(
  script: string,
  args: string[],
  callbacks: {
    event: (event: ProgressEvent) => void;
    log: (line: string) => void;
    close: (code: number) => void;
  },
): { stop: () => Promise<void> } {
  const dir = mkdtempSync(join(tmpdir(), 'pra-ui-'));
  const path = join(dir, 'events.jsonl');
  writeFileSync(path, '', { mode: 0o600 });
  const fd = openSync(path, 'r');
  const decoder = new StringDecoder('utf8');
  let pending = '',
    position = 0,
    finished = false;
  const readEvents = () => {
    const buffer = Buffer.alloc(65536);
    let count: number;
    while ((count = readSync(fd, buffer, 0, buffer.length, position)) > 0) {
      position += count;
      pending += decoder.write(buffer.subarray(0, count));
      const lines = pending.split('\n');
      pending = lines.pop() ?? '';
      for (const line of lines) {
        const event = parseEvent(line);
        if (event) callbacks.event(event);
      }
      if (pending.length > 65536) pending = '';
    }
  };
  const timer = setInterval(readEvents, 150);
  let finishStop: () => void;
  const stopped = new Promise<void>((resolve) => {
    finishStop = resolve;
  });
  let escalation: ReturnType<typeof setTimeout> | undefined;
  const finish = (code: number) => {
    if (finished) return;
    finished = true;
    clearInterval(timer);
    if (escalation) signal('SIGKILL');
    clearTimeout(escalation);
    activeBackends.delete(backend);
    readEvents();
    closeSync(fd);
    rmSync(dir, { recursive: true, force: true });
    callbacks.close(code);
    finishStop();
  };
  const child = spawn('bash', [join(root, script), ...args], {
    cwd: root,
    detached: true,
    env: { ...process.env, PRA_UI_EVENTS: path, PR_LOG_COLOR: 'never' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  for (const stream of [child.stdout, child.stderr]) {
    if (!stream) continue;
    const text = new StringDecoder('utf8');
    let rest = '';
    stream.on('data', (data: Buffer) => {
      rest += text.write(data);
      const lines = rest.split('\n');
      rest = lines.pop() ?? '';
      for (const line of lines) callbacks.log(line);
      if (rest.length > 16000) {
        callbacks.log(rest.slice(-16000));
        rest = '';
      }
    });
    stream.on('end', () => {
      if (rest) callbacks.log(rest + text.end());
    });
  }
  child.on('error', (error) => {
    callbacks.log(error.message);
    finish(1);
  });
  child.on('close', (code) => finish(code ?? 1));
  const signal = (name: NodeJS.Signals) => {
    try {
      if (child.pid) process.kill(-child.pid, name);
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === 'ESRCH') return;
      // On macOS, a short-lived group can report EPERM before Node observes the child's exit.
      if (process.platform === 'darwin' && code === 'EPERM') child.kill(name);
      else throw error;
    }
  };
  const backend = {
    stop: () => {
      if (!finished && !escalation) {
        signal('SIGTERM');
        escalation = setTimeout(() => signal('SIGKILL'), 5000);
      }
      return stopped;
    },
  };
  activeBackends.add(backend);
  return backend;
}
