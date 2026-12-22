import React, { act } from 'react';
import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { stripVTControlCharacters } from 'node:util';
import { cleanup, render } from 'ink-testing-library';
import { BANNER_FRAME_COUNT, BANNER_INTERVAL_MS } from '../components/banner.js';
import { Menu, Field, useTerminalSize } from '../components/primitives.js';
import { Box, Text } from 'ink';
import { Home } from '../screens/home.js';
import { Dashboard, DashboardView } from '../screens/dashboard.js';
import { ReviewRail } from '../screens/review-rail.js';
import { diagramRows } from '../screens/workflow-diagram.js';
import { workflowSteps, liveWorkflow, defaultSettings } from '../domain/workflow.js';
import { concurrentDemoFrames, demoEvents, demoIntervalMs } from '../domain/demo.js';
import { emptyState, parseEvent, reduceEvent, type ProgressEvent } from '../domain/review.js';

Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

afterEach(async () => {
  await act(async () => cleanup());
});

async function mount(tree: React.ReactElement) {
  let app!: ReturnType<typeof render>;
  await act(async () => {
    app = render(tree);
  });
  return app;
}

async function press(app: ReturnType<typeof render>, input: string) {
  await act(async () => app.stdin.write(input));
}

test('menu arrows wrap and Enter submits exactly the visible selection', async () => {
  let selected = '';
  const app = await mount(
    <Menu
      items={[
        { label: 'First', value: 'a' },
        { label: 'Second', value: 'b' },
      ]}
      onSelect={(value) => {
        selected = value;
      }}
    />,
  );
  await press(app, '\x1b[A');
  assert.match(app.lastFrame() ?? '', /› Second/);
  await press(app, '\r');
  assert.equal(selected, 'b');
});

test('catalog results inserted above a focused model preserve the Enter target', async () => {
  let selected = '';
  const menu = (names: string[]) => (
    <Menu
      items={names.map((value) => ({ label: value, value }))}
      onSelect={(value) => {
        selected = value;
      }}
    />
  );
  const app = await mount(menu(['assigned', 'focused']));
  await press(app, '\x1b[B');
  await act(async () => app.rerender(menu(['assigned', 'discovered', 'focused'])));
  assert.match(app.lastFrame() ?? '', /› focused/);
  await press(app, '\r');
  assert.equal(selected, 'focused');
});

test('editing preserves Unicode and Ctrl+U clears without submitting', async () => {
  let submitted = '';
  const app = await mount(
    <Field
      label="Model"
      value="이름"
      onSubmit={(value) => {
        submitted = value;
      }}
    />,
  );
  await press(app, '\x7f');
  await press(app, '모델');
  await press(app, '\r');
  assert.equal(submitted, '이모델');
  await press(app, '\x15');
  await press(app, 'new');
  await press(app, '\r');
  assert.equal(submitted, 'new');
});

test('home shows the banner above the menu and hides it when it cannot fit', async () => {
  const app = await mount(<Home onRun={() => {}} onSetup={() => {}} onQuit={() => {}} />);
  assert.doesNotMatch(app.lastFrame() ?? '', /[▀▄█]/);
  await act(async () => {
    Object.defineProperties(app.stdout, {
      columns: { value: 78, configurable: true },
      rows: { value: 31, configurable: true },
    });
    app.stdout.emit('resize');
  });
  assert.match(app.lastFrame() ?? '', /[▀▄█][\s\S]+Try the demo/);
  await act(async () => {
    Object.defineProperties(app.stdout, {
      columns: { value: 77, configurable: true },
      rows: { value: 31, configurable: true },
    });
    app.stdout.emit('resize');
  });
  assert.doesNotMatch(app.lastFrame() ?? '', /[▀▄█]/);
  assert.match(app.lastFrame() ?? '', /Try the demo/);
  await act(async () => {
    Object.defineProperties(app.stdout, {
      columns: { value: 80, configurable: true },
      rows: { value: 30, configurable: true },
    });
    app.stdout.emit('resize');
  });
  assert.doesNotMatch(app.lastFrame() ?? '', /[▀▄█]/);
  assert.match(app.lastFrame() ?? '', /Try the demo/);
});

test('home animates the banner across distinct frames when visible', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const app = await mount(<Home onRun={() => {}} onSetup={() => {}} onQuit={() => {}} />);
  await act(async () => {
    Object.defineProperties(app.stdout, {
      columns: { value: 78, configurable: true },
      rows: { value: 31, configurable: true },
    });
    app.stdout.emit('resize');
  });
  const seen: string[] = [app.lastFrame() ?? ''];
  for (let i = 1; i <= BANNER_FRAME_COUNT; i += 1) {
    await act(async () => {
      t.mock.timers.tick(BANNER_INTERVAL_MS);
    });
    seen.push(app.lastFrame() ?? '');
  }
  assert.equal(new Set(seen.slice(0, BANNER_FRAME_COUNT)).size, BANNER_FRAME_COUNT);
  assert.equal(seen[BANNER_FRAME_COUNT], seen[0]);
  await press(app, '\x1b[B');
  await press(app, '\r');
  assert.doesNotMatch(app.lastFrame() ?? '', /[▀▄█]/);
});

test('live polling cannot start from the home screen without confirmation', async () => {
  let started = false;
  const app = await mount(
    <Home
      onRun={() => {
        started = true;
      }}
      onSetup={() => {}}
      onQuit={() => {}}
    />,
  );
  await press(app, '\x1b[B');
  await press(app, '\r');
  assert.equal(started, false);
  assert.match(app.lastFrame() ?? '', /reviews every open non-draft PR/);
  await press(app, '\x1b[B');
  await press(app, '\x1b[B');
  await press(app, '\r');
  assert.equal(started, true);
});

test('live polling can be started in dry-run mode', async (t) => {
  const onRun = t.mock.fn();
  const app = await mount(<Home onRun={onRun} onSetup={() => {}} onQuit={() => {}} />);
  await press(app, '\x1b[B');
  await press(app, '\r');
  assert.match(app.lastFrame() ?? '', /Dry run · do not post/);
  await press(app, '\x1b[B');
  await press(app, '\r');
  assert.deepEqual(
    onRun.mock.calls.map((call) => call.arguments),
    [[{ kind: 'watch', dryRun: true }]],
  );
});

test('every home screen shows the way back and how to reach Workflow and models', async () => {
  const app = await mount(<Home onRun={() => {}} onSetup={() => {}} onQuit={() => {}} />);
  const frame = () => app.lastFrame() ?? '';
  const back = async () => {
    assert.match(frame(), /Esc returns home/);
    assert.match(frame(), /Home → Workflow and models to edit models and the Code Finder council/);
    await press(app, '\x1b');
    assert.match(frame(), /Home \(no previous screen\).*Ctrl\+C quit/);
    assert.match(frame(), /Choose Workflow and models to edit models and the Code Finder council/);
  };

  await press(app, '\x1b[A');
  await press(app, '\x1b[A');
  assert.match(frame(), /› Workflow and models/);
  assert.match(frame(), /Change review models, CLI, effort, and Code Finder council members/);

  await press(app, '\x1b[A');
  await press(app, '\x1b[A');
  await press(app, '\r');
  assert.match(frame(), /reviews every open non-draft PR/);
  await back();

  async function openReview() {
    await press(app, '\x1b[B');
    await press(app, '\x1b[B');
    await press(app, '\r');
    assert.match(frame(), /GitHub pull request URL/);
  }
  await openReview();
  await back();
  await openReview();
  await press(app, 'https://github.com/owner/repo/pull/42');
  await press(app, '\r');
  assert.match(frame(), /Dry run · do not post/);
  await back();
});

test('dashboard navigation stays visible before, during, and after a review', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const onBack = t.mock.fn();
  const app = await mount(<Dashboard mode={{ kind: 'demo' }} onBack={onBack} />);
  const checkHints = (multiple = false) => {
    const frame = app.lastFrame() ?? '';
    assert.match(
      frame,
      multiple
        ? /Esc returns to pull requests\. q stops reviews and returns home/
        : /q\/Esc stops the review and returns home/,
    );
    assert.match(frame, /Home → Workflow and models to edit models and the Code Finder council/);
    assert.match(frame, /Open directly: npm start -- setup/);
  };
  assert.match(app.lastFrame() ?? '', /Waiting for review activity/);
  checkHints();
  await act(async () => t.mock.timers.tick(1200));
  assert.match(app.lastFrame() ?? '', /Now: Check access/);
  checkHints();
  await press(app, 'l');
  assert.match(app.lastFrame() ?? '', /Daemon output/);
  assert.match(app.lastFrame() ?? '', /l\/Esc back · q stop/);
  await press(app, 'l');
  checkHints();
  await press(app, 'v');
  checkHints();
  await press(app, 'v');
  await act(async () => t.mock.timers.tick(demoIntervalMs * concurrentDemoFrames(0).length));
  await press(app, '\r');
  assert.match(app.lastFrame() ?? '', /Stopped · exit 0/);
  checkHints(true);
  await press(app, 'q');
  assert.equal(onBack.mock.callCount(), 1);
  await act(async () => app.unmount());

  const replay = await mount(<Dashboard mode={{ kind: 'demo' }} onBack={onBack} />);
  await press(replay, '\x1b');
  assert.equal(onBack.mock.callCount(), 2);
});

test('terminal dimensions react to resize without keyboard input and release listeners', async () => {
  function Size() {
    const { columns, rows } = useTerminalSize();
    return (
      <Text>
        {columns}x{rows}
      </Text>
    );
  }
  const app = await mount(<Size />);
  assert.match(app.lastFrame() ?? '', /100x24/);
  await act(async () => {
    Object.defineProperties(app.stdout, { columns: { value: 40 }, rows: { value: 24 } });
    app.stdout.emit('resize');
  });
  assert.match(app.lastFrame() ?? '', /40x24/);
  await act(async () => app.unmount());
  assert.equal(app.stdout.listenerCount('resize'), 0);
});

test('short dashboard viewports keep review activity and navigation visible', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const app = await mount(<Dashboard mode={{ kind: 'demo' }} onBack={() => {}} />);
  const routeIndex = demoEvents(0).findIndex(({ event }) => event === 'route');
  await act(async () => t.mock.timers.tick(600 * (routeIndex + 1)));
  await press(app, '\r');
  const originalView = app.lastFrame()?.includes('Workflow · list') ? 'list' : 'diagram';
  for (const view of ['list', 'diagram'] as const) {
    if (!app.lastFrame()?.includes(`Workflow · ${view}`)) await press(app, 'v');
    for (const showLogs of [false, true]) {
      if (showLogs) await press(app, 'l');
      for (const rows of [15, 16]) {
        await act(async () => {
          Object.defineProperties(app.stdout, {
            columns: { value: 80, configurable: true },
            rows: { value: rows, configurable: true },
          });
          app.stdout.emit('resize');
        });
        const viewport = (app.lastFrame() ?? '').split('\n').slice(-rows).join('\n');
        const context = `80×${rows}, ${view}, output ${showLogs ? 'open' : 'closed'}\n${viewport}`;
        assert.equal(viewport.includes('Daemon output'), showLogs, context);
        if (showLogs) {
          assert.match(viewport, /No daemon output yet\./, context);
          assert.match(viewport, /l\/Esc back · q stop/, context);
        } else {
          assert.match(viewport, /example\/payments#42\s+·\s+running/, context);
          assert.match(viewport, /Now: Preparing next step/, context);
          assert.ok(viewport.includes(`Workflow · ${view}`), context);
          assert.match(viewport, /Esc PRs · q stop → home/i, context);
          assert.match(viewport, /Workflow and models/, context);
        }
      }
    }
    await press(app, 'l');
  }
  if (originalView !== 'diagram') await press(app, 'v');
});

test('daemon output uses the available height, scrolls independently, and follows new output', async () => {
  const lines = [
    ...Array.from(
      { length: 27 },
      (_, index) => `Poll message ${String(index + 1).padStart(2, '0')}`,
    ),
    'Polling started',
    'GitHub App could not read the repository',
    'Poll cycle failed',
  ];
  const state = demoEvents(0).reduce(reduceEvent, emptyState());
  const dashboard = (output = lines, exitCode?: number) => (
    <DashboardView
      mode={{ kind: 'watch', dryRun: true }}
      onBack={() => {}}
      dashboard={{
        state,
        logs: { lines: output, first: 0 },
        exitCode,
        now: 30,
        stopping: false,
        stop: async () => {},
        steps: workflowSteps(defaultSettings),
        view: 'list',
        changeView: () => {},
        viewNotice: '',
      }}
    />
  );
  const app = await mount(dashboard());
  await press(app, 'l');
  for (const rows of [9, 10, 15, 21, 22, 23, 26, 27]) {
    await act(async () => {
      Object.defineProperties(app.stdout, {
        columns: { value: 80, configurable: true },
        rows: { value: rows, configurable: true },
      });
      app.stdout.emit('resize');
    });
    const viewport = app.lastFrame() ?? '';
    assert.ok(viewport.split('\n').length <= rows - 4, `rows=${rows}\n${viewport}`);
    assert.ok(viewport.includes('Daemon output'), `rows=${rows}\n${viewport}`);
    assert.deepEqual(
      lines.filter((line) => viewport.includes(line)),
      lines.slice(-(rows - (rows >= 10 ? 9 : 7))),
      `rows=${rows}\n${viewport}`,
    );
    assert.match(viewport, /l\/Esc back · q stop/);
  }
  await press(app, '\x1b[A');
  assert.match(app.lastFrame() ?? '', /Paused/);
  assert.doesNotMatch(app.lastFrame() ?? '', /Poll cycle failed/);
  const updated = [...lines, 'New daemon output'];
  await act(async () => app.rerender(dashboard(updated)));
  assert.doesNotMatch(app.lastFrame() ?? '', /Poll cycle failed|New daemon output/);
  await press(app, '\x1b[B');
  assert.match(app.lastFrame() ?? '', /Poll cycle failed/);
  assert.doesNotMatch(app.lastFrame() ?? '', /New daemon output/);
  await press(app, '\x1b[F');
  assert.match(app.lastFrame() ?? '', /Following/);
  assert.match(app.lastFrame() ?? '', /New daemon output/);
  await act(async () => app.rerender(dashboard([...updated, 'Another daemon line'])));
  assert.match(app.lastFrame() ?? '', /Another daemon line/);
  await press(app, '\x1b');
  assert.match(app.lastFrame() ?? '', /Live polling loop · dry run · nothing posted to GitHub/);
  assert.match(app.lastFrame() ?? '', /Workflow and models/);
  await act(async () => app.rerender(dashboard(updated, 1)));
  assert.match(app.lastFrame() ?? '', /Stopped · exit 1/);
  assert.match(app.lastFrame() ?? '', /New daemon output/);
  await press(app, 'l');
  assert.match(app.lastFrame() ?? '', /Workflow · list/);
});

test('live dry-run workflow shows its saved results after review completion', async () => {
  const path = '/state/dry-run-results/example/payments/42/latest';
  const state = ['review-start', 'dry-run-results', 'message', 'review-end'].reduce(
    (current, event) => {
      const parsed = parseEvent(
        JSON.stringify({
          version: 1,
          time: 1,
          event,
          review: 'example/payments#42',
          run: 'saved',
          code: 0,
          message: event === 'dry-run-results' ? path : 'done',
        }),
      );
      assert.ok(parsed);
      return reduceEvent(current, parsed);
    },
    emptyState(),
  );
  const app = await mount(
    <DashboardView
      mode={{ kind: 'watch', dryRun: true }}
      onBack={() => {}}
      dashboard={{
        state,
        logs: { lines: [], first: 0 },
        exitCode: undefined,
        now: 2,
        stopping: false,
        stop: async () => {},
        steps: workflowSteps(defaultSettings),
        view: 'diagram',
        changeView: () => {},
        viewNotice: '',
      }}
    />,
  );
  const frame = app.lastFrame() ?? '';
  assert.ok(frame.includes(`Dry-run results: ${path}`));
  assert.match(frame, /example\/payments#42\s+·\s+done/);
});

test('workflow shows the error on a failed Finder while its peer completes', async () => {
  const events = [
    { event: 'review-start', time: 0 },
    { event: 'agent-start', time: 1, name: 'code' },
    { event: 'agent-start', time: 1, name: 'code-2' },
    { event: 'agent-end', time: 85, name: 'code', code: 1, error: 'Error: model unavailable' },
    { event: 'agent-end', time: 95, name: 'code-2', code: 0, error: 'should not be shown' },
    { event: 'review-end', time: 99, code: 0 },
  ];
  const state = events.reduce((current, event) => {
    const parsed = parseEvent(JSON.stringify({ version: 1, review: 'example/repo#42', ...event }));
    assert.ok(parsed);
    return reduceEvent(current, parsed);
  }, emptyState());
  for (const [view, columns] of [
    ['diagram', 126],
    ['diagram', 80],
    ['list', 80],
  ] as const) {
    const app = await mount(
      <DashboardView
        mode={{ kind: 'watch', dryRun: true }}
        onBack={() => {}}
        dashboard={{
          state,
          logs: { lines: [], first: 0 },
          exitCode: undefined,
          now: 100,
          stopping: false,
          stop: async () => {},
          steps: workflowSteps({ ...defaultSettings, council: 'agy:model-one,claude:model-two' }),
          view,
          changeView: () => {},
          viewNotice: '',
        }}
      />,
    );
    await act(async () => {
      Object.defineProperties(app.stdout, {
        columns: { value: columns, configurable: true },
        rows: { value: 40, configurable: true },
      });
      app.stdout.emit('resize');
    });
    const frame = app.lastFrame() ?? '';
    assert.match(frame, /Code Finder 1 · failed/);
    assert.match(frame, /Code Finder 2 · done/);
    assert.match(frame, /Error: model unavailable/);
    assert.doesNotMatch(frame, /should not be shown/);
    await act(async () => app.unmount());
  }
});

test('diagram and list keep the context lookup outcome visible at narrow widths', async () => {
  const state = [
    { event: 'review-start', time: 0 },
    { event: 'context', time: 1, name: 'partial' },
    { event: 'review-end', time: 2, code: 0 },
  ].reduce((current, item) => {
    const parsed = parseEvent(JSON.stringify({ version: 1, review: 'example/repo#42', ...item }));
    assert.ok(parsed);
    return reduceEvent(current, parsed);
  }, emptyState());

  for (const view of ['diagram', 'list'] as const) {
    const app = await mount(
      <DashboardView
        mode={{ kind: 'watch', dryRun: true }}
        onBack={() => {}}
        dashboard={{
          state,
          logs: { lines: [], first: 0 },
          exitCode: undefined,
          now: 3,
          stopping: false,
          stop: async () => {},
          steps: workflowSteps(defaultSettings),
          view,
          changeView: () => {},
          viewNotice: '',
        }}
      />,
    );
    await act(async () => {
      Object.defineProperties(app.stdout, {
        columns: { value: 46, configurable: true },
        rows: { value: 24, configurable: true },
      });
      app.stdout.emit('resize');
    });
    assert.match(app.lastFrame() ?? '', /Context: Serena partial/);
    assert.doesNotMatch(app.lastFrame() ?? '', /caller/);
    await act(async () => app.unmount());
  }
});

test('workflow scrolling reverses immediately at boundaries and after terminal resize', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const app = await mount(<Dashboard mode={{ kind: 'demo' }} onBack={() => {}} />);
  await act(async () => {
    t.mock.timers.tick(1200);
    Object.defineProperty(app.stdout, 'rows', { value: 23, configurable: true });
    app.stdout.emit('resize');
  });
  if (!app.lastFrame()?.includes('Workflow · list')) await press(app, 'v');
  assert.match(app.lastFrame() ?? '', /1–3\/15/);
  for (let i = 0; i < 20; i++) await press(app, '\x1b[B');
  assert.match(app.lastFrame() ?? '', /13–15\/15/);
  await press(app, '\x1b[A');
  assert.match(app.lastFrame() ?? '', /12–14\/15/);
  await act(async () => {
    Object.defineProperty(app.stdout, 'rows', { value: 27, configurable: true });
    app.stdout.emit('resize');
  });
  assert.match(app.lastFrame() ?? '', /9–15\/15/);
  await press(app, '\x1b[A');
  assert.match(app.lastFrame() ?? '', /8–14\/15/);
  for (let i = 0; i < 12; i++) await press(app, '\x1b[A');
  await press(app, '\x1b[B');
  assert.match(app.lastFrame() ?? '', /2–8\/15/);
  await press(app, 'v');
  assert.match(app.lastFrame() ?? '', /Workflow · diagram/);
  assert.match(app.lastFrame() ?? '', /Now: Check access/);
  assert.match(app.lastFrame() ?? '', /Latest: Checking review CLI/);
  await act(async () => app.unmount());
});

test('diagram connects each Verifier to its own branch at wide and narrow sizes', async () => {
  const workflow = liveWorkflow(workflowSteps({ ...defaultSettings, council: 'a,b' }), {
    id: 'r',
    label: 'r',
    status: 'running',
    started: 1,
    agents: [],
    route: { code_finder_models: 1, run_intent_finder: true, run_security_finder: false },
  });
  for (const columns of [80, 140]) {
    const app = await mount(<Text />);
    await act(async () => {
      Object.defineProperty(app.stdout, 'columns', { value: columns, configurable: true });
      app.rerender(<>{diagramRows(workflow, columns, 10)}</>);
    });
    const frame = app.lastFrame() ?? '';
    assert.match(frame, /Risk Check/);
    assert.match(frame, /Router/);
    assert.match(frame, /Code Finder 2 · skipped/);
    assert.match(frame, /Verifier · code/);
    assert.match(frame, /Verifier · intent/);
    assert.match(frame, /Verifier · security · skipped/);
    await act(async () => app.unmount());
  }
});

test('dashboard never presents partial reported costs as the full review cost', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const app = await mount(<Dashboard mode={{ kind: 'demo' }} onBack={() => {}} />);
  await act(async () => t.mock.timers.tick(600 * demoEvents(0).length));
  await press(app, '\r');
  assert.match(app.lastFrame() ?? '', /Tokens 68,140 · Cost unknown \(\$0\.362 reported\)/);
});

test('overview opens the selected PR diagram and Escape returns without stopping the replay', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  let backs = 0;
  const app = await mount(<Dashboard mode={{ kind: 'demo' }} onBack={() => backs++} />);
  await act(async () => t.mock.timers.tick(19 * demoIntervalMs));
  let frame = app.lastFrame() ?? '';
  assert.match(frame, /3 active reviews/);
  assert.match(frame, /Pull request\s+Stage\s+Elapsed\s+Tokens/);
  assert.match(frame, /example\/payments#42\s+Finders\s+\d+s\s+840/);
  assert.match(frame, /example\/web#108\s+Preparing next step\s+\d+s\s+630/);
  assert.match(frame, /example\/platform#7\s+Checkout PR commit\s+\d+s\s+—/);
  await press(app, '\x1b[B');
  await press(app, '\r');
  frame = app.lastFrame() ?? '';
  assert.match(frame, /example\/web#108\s+·\s+running/);
  assert.match(frame, /Workflow · diagram/);
  assert.match(frame, /← .*payments#42.*web#108.*platform#7.* →/);
  await press(app, '\x1b[C');
  assert.match(app.lastFrame() ?? '', /example\/platform#7\s+·\s+running/);
  await press(app, '\x1b[C');
  assert.match(app.lastFrame() ?? '', /example\/platform#7\s+·\s+running/);
  await press(app, '\x1b');
  assert.match(app.lastFrame() ?? '', /› example\/platform#7/);
  assert.equal(backs, 0);
  await act(async () => t.mock.timers.tick(concurrentDemoFrames(0).length * demoIntervalMs));
  assert.match(app.lastFrame() ?? '', /0 active reviews/);
  assert.match(app.lastFrame() ?? '', /› example\/platform#7\s+done/);
  await press(app, 'q');
  assert.equal(backs, 1);
});

test('workflow arrows reach earlier retained attempts while the overview opens the latest', async () => {
  const pr = 'example/repo#1';
  const other = 'example/other#2';
  let state = emptyState();
  const record = (review: string, run: string, event: string, extra?: Partial<ProgressEvent>) => {
    state = reduceEvent(state, { version: 1, time: 1, review, run, event, ...extra });
  };
  record(pr, 'old', 'review-start');
  record(pr, 'old', 'agent-end', { name: 'code', tokens: 120, code: 0 });
  record(pr, 'old', 'review-end', { code: 0 });
  record(other, 'other', 'review-start');
  const steps = workflowSteps(defaultSettings);
  const snapshot = () => (
    <DashboardView
      mode={{ kind: 'demo' }}
      onBack={() => {}}
      dashboard={{
        state,
        logs: { lines: [], first: 0 },
        now: 10,
        exitCode: undefined,
        stopping: false,
        stop: async () => {},
        steps,
        view: 'list',
        changeView: () => {},
        viewNotice: '',
      }}
    />
  );
  const app = await mount(snapshot());
  const frame = () => stripVTControlCharacters(app.lastFrame() ?? '');
  await press(app, '\r');
  assert.match(frame(), /Tokens 120/);
  record(pr, 'new', 'review-start');
  record(pr, 'new', 'agent-end', { name: 'code', tokens: 340, code: 0 });
  await act(async () => app.rerender(snapshot()));
  assert.match(frame(), /Tokens 120/, 'an already opened attempt does not change on re-review');
  assert.match(frame(), /repo#1 \(1\).*other#2.*repo#1 \(2\)/);
  await press(app, '\x1b[C');
  assert.match(frame(), /example\/other#2\s+·\s+running/);
  await press(app, '\x1b[C');
  assert.match(frame(), /Tokens 340/);
  await press(app, '\x1b[D');
  await press(app, '\x1b[D');
  assert.match(frame(), /Tokens 120/);
  await press(app, '\x1b');
  assert.match(frame(), /Pull requests · 1–2\/2/);
  await press(app, '\r');
  assert.match(frame(), /Tokens 340/);
});

test('review rail keeps the selected PR visible and accounts for hidden neighbors', async () => {
  const demos = concurrentDemoFrames(0).slice(0, 19).flat().reduce(reduceEvent, emptyState());
  const steps = workflowSteps(defaultSettings);
  const reviews = Array.from({ length: 12 }, (_, index) => ({
    ...demos.reviews[0],
    id: `run-${index}`,
    label: `owner/repo#${100 + index}`,
  }));
  const view = (columns: number, index: number, entries = reviews) => (
    <ReviewRail reviews={entries} index={index} columns={columns} steps={steps} />
  );
  const app = await mount(view(60, 0));
  const renderAt = async (columns: number, index: number, entries = reviews) => {
    await act(async () => {
      Object.defineProperty(app.stdout, 'columns', { value: columns, configurable: true });
      app.stdout.emit('resize');
      app.rerender(view(columns, index, entries));
    });
  };
  for (const columns of [14, 34, 58, 78, 98]) {
    for (let index = 0; index < reviews.length; index++) {
      await renderAt(columns, index);
      const line = stripVTControlCharacters(app.lastFrame() ?? '');
      assert.match(line, /^←.* →$/);
      assert.ok(line.length <= columns, line);
      const prs = [...line.matchAll(/#(\d+)/g)].map((match) => Number(match[1]) - 100);
      assert.ok(prs.includes(index), line);
      if (columns >= 34) {
        const before = prs[0];
        const after = reviews.length - 1 - prs[prs.length - 1];
        if (before) assert.ok(line.startsWith(`← +${before} `), line);
        if (after) assert.ok(line.endsWith(` +${after} →`), line);
      }
    }
  }
  for (const columns of [116, 78, 59]) {
    for (const index of [0, 1, 2]) {
      await renderAt(columns, index, demos.reviews);
      assert.equal(
        stripVTControlCharacters(app.lastFrame() ?? ''),
        '← ● payments#42  46% │ ● web#108  42% │ ● platform#7  21% →',
      );
    }
  }
  for (const columns of [58, 49]) {
    await renderAt(columns, 1, demos.reviews);
    assert.equal(
      stripVTControlCharacters(app.lastFrame() ?? ''),
      '← ● #42  46% │ ● #108  42% │ ● #7  21% →',
    );
  }
});

test('review rail labels and column positions stay fixed as workflows progress', async () => {
  const frames = concurrentDemoFrames(0);
  const reviewsAt = frames
    .map(
      (_, i) =>
        frames
          .slice(0, i + 1)
          .flat()
          .reduce(reduceEvent, emptyState()).reviews,
    )
    .filter((reviews) => reviews.length === 3);
  for (const columns of [34, 45, 58, 78, 116]) {
    const steps = workflowSteps(defaultSettings);
    const view = (reviews: (typeof reviewsAt)[number]) => (
      <ReviewRail reviews={reviews} index={1} columns={columns} steps={steps} />
    );
    const initial = reviewsAt[0].map((review) => ({ ...review, agents: [], phases: [] }));
    const app = await mount(view(initial));
    const snapshot = () => stripVTControlCharacters(app.lastFrame() ?? '').split('\n');
    const [labels] = snapshot();
    const normalize = (line: string) => line.replace(/[ 0-9]{3}%/g, 'xxxx');
    const percentages = new Set<string>();
    for (const reviews of [initial, ...reviewsAt]) {
      await act(async () => app.rerender(view(reviews)));
      const [line, ...rest] = snapshot();
      assert.equal(rest.length, 0);
      assert.equal(normalize(line), normalize(labels), `${columns} cols: ${line}`);
      for (const percent of line.matchAll(/[ 0-9]{3}%/g)) percentages.add(percent[0]);
    }
    assert.ok(percentages.has('  0%'));
    assert.ok(percentages.has('100%'));
  }
});

test('review overview fits inside the terminal after shrinking width and height', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const app = await mount(
    <Box flexDirection="column" paddingX={1}>
      <Box marginY={1}>
        <Text>pr-review-agent / local review TUI</Text>
      </Box>
      <Dashboard mode={{ kind: 'demo' }} onBack={() => {}} />
    </Box>,
  );
  const resize = async (columns: number, rows: number) => {
    await act(async () => {
      Object.defineProperties(app.stdout, {
        columns: { value: columns, configurable: true },
        rows: { value: rows, configurable: true },
      });
      app.stdout.emit('resize');
    });
  };
  await resize(124, 39);
  await act(async () => t.mock.timers.tick(19 * demoIntervalMs));
  for (const logs of [false, true]) {
    if (logs) await press(app, 'l');
    for (const [columns, rows] of [
      [54, 39],
      [36, 14],
      [36, 12],
      [24, 10],
    ]) {
      await resize(columns, rows);
      const frame = stripVTControlCharacters(app.lastFrame() ?? '');
      const lines = frame.split('\n');
      if (logs) {
        assert.match(frame, /Daemon output/, `${columns}×${rows}`);
        assert.match(frame, /No daemon output yet\./);
      } else {
        assert.match(frame, /Pull requests/);
        assert.match(frame, /› e\S*/, `${columns}×${rows}: selected PR label`);
      }
      assert.ok(lines.length <= rows, `${columns}×${rows}: ${lines.length} rows`);
      for (const line of lines)
        assert.ok(line.length <= columns, `${columns}×${rows}: ${line.length} columns: ${line}`);
    }
  }
});
