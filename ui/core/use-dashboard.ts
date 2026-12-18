import { useEffect, useRef, useState } from 'react';
import { startBackend } from '../services/backend.js';
import {
  clean,
  emptyState,
  interruptReviews,
  reduceEvent,
  type DashboardState,
} from '../domain/review.js';
import { concurrentDemoFrames, demoIntervalMs } from '../domain/demo.js';
import { appendLog, type LogBuffer } from '../domain/logs.js';
import {
  readConfiguration,
  readReviewView,
  writeReviewView,
  type ReviewView,
} from '../services/settings.js';
import { defaultSettings, workflowSteps } from '../domain/workflow.js';

export type ReviewMode =
  | { kind: 'demo' }
  | { kind: 'watch'; dryRun: boolean }
  | { kind: 'review'; url: string; dryRun: boolean };

export function useDashboard(mode: ReviewMode) {
  const [view, setView] = useState<ReviewView>(readReviewView);
  const [viewNotice, setViewNotice] = useState('');
  const changeView = (next: ReviewView, remember: boolean) => {
    setView(next);
    setViewNotice('');
    if (!remember || mode.kind === 'demo') return;
    try {
      writeReviewView(next);
    } catch {
      setViewNotice('View changed; could not remember it for the next run.');
    }
  };
  const [steps] = useState(() => {
    if (mode.kind === 'demo')
      return workflowSteps(
        {
          ...defaultSettings,
          council: 'claude:example-model-a,codex:example-model-b',
          steps: { 'risk-check': 'claude:example-small' },
        },
        'example-model-a',
      );
    try {
      const configuration = readConfiguration(true);
      return workflowSteps(configuration.settings, configuration.defaultModel);
    } catch {
      return workflowSteps(defaultSettings);
    }
  });
  const [state, setState] = useState<DashboardState>(emptyState);
  const [logs, setLogs] = useState<LogBuffer>({ lines: [], first: 0 });
  const [exitCode, setExitCode] = useState<number>();
  const [stopping, setStopping] = useState(false);
  const [now, setNow] = useState(Date.now() / 1000);
  const backend = useRef<ReturnType<typeof startBackend> | undefined>(undefined);
  const demoTimer = useRef<ReturnType<typeof setInterval> | undefined>(undefined);
  const { kind } = mode;
  const url = mode.kind === 'review' ? mode.url : '';
  const dryRun = mode.kind !== 'demo' && mode.dryRun;
  useEffect(() => {
    const clock = setInterval(() => setNow(Date.now() / 1000), 1000);
    const event = (e: Parameters<typeof reduceEvent>[1]) => setState((s) => reduceEvent(s, e));
    if (kind === 'demo') {
      const frames = concurrentDemoFrames(Date.now() / 1000 + demoIntervalMs / 1000);
      let cursor = 0;
      demoTimer.current = setInterval(() => {
        const frame = frames[cursor++];
        setState((s) => frame.reduce(reduceEvent, s));
        if (cursor === frames.length) {
          clearInterval(demoTimer.current);
          setExitCode(0);
        }
      }, demoIntervalMs);
    } else {
      backend.current = startBackend(
        kind === 'watch' ? 'daemon/run.sh' : 'daemon/review-pr.sh',
        [...(dryRun ? ['--dry-run'] : []), ...(kind === 'review' ? [url] : [])],
        {
          event,
          log: (line) => setLogs((buffer) => appendLog(buffer, clean(line))),
          close: (code) => {
            setExitCode(code);
            setState((s) => interruptReviews(s, Date.now() / 1000));
          },
        },
      );
    }
    return () => {
      clearInterval(clock);
      clearInterval(demoTimer.current);
      void backend.current?.stop();
    };
  }, [kind, url, dryRun]);
  const stop = async () => {
    setStopping(true);
    clearInterval(demoTimer.current);
    await backend.current?.stop();
  };
  return { state, logs, exitCode, now, stopping, stop, steps, view, changeView, viewNotice };
}
