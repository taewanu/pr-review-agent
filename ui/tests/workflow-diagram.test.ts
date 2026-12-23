import assert from 'node:assert/strict';
import { test } from 'node:test';
import stringWidth from 'string-width';
import { demoEvents } from '../domain/demo.js';
import { emptyState, reduceEvent, type Review } from '../domain/review.js';
import { defaultSettings, liveWorkflow, workflowSteps } from '../domain/workflow.js';
import { buildWorkflowDiagram, rowText, type DiagramRow } from '../domain/workflow-diagram.js';

function indicesOf(line: string, char: string): number[] {
  const found: number[] = [];
  for (let i = 0; i < line.length; i++) if (line[i] === char) found.push(i);
  return found;
}

function rowByKey(rows: DiagramRow[], key: string): DiagramRow {
  const row = rows.find((item) => item.key === key);
  assert.ok(row, `expected row with key ${key}`);
  return row;
}

function completedDemoReview(): Review {
  const state = demoEvents(100).reduce(reduceEvent, emptyState());
  return state.reviews[0];
}

test('wide diagram aligns every connector, box border, and lane center across widths', () => {
  const review = completedDemoReview();
  const steps = liveWorkflow(
    workflowSteps({ ...defaultSettings, council: 'claude:a,codex:b' }),
    review,
  );
  for (const columns of [100, 105, 112, 120, 136, 160, 200]) {
    const innerWidth = Math.max(20, columns - 6);
    const rows = buildWorkflowDiagram(steps, columns, 200, stringWidth, review.route);
    for (const row of rows) {
      const text = rowText(row);
      assert.ok(
        text.length <= innerWidth,
        `columns=${columns} row=${row.key} length ${text.length} > ${innerWidth}: ${text}`,
      );
    }

    const prepStem = rowText(rowByKey(rows, 'prep-stem')).indexOf('│');
    const preTop = rowText(rowByKey(rows, 'pre-top')).indexOf('▼');
    const preDiv = rowText(rowByKey(rows, 'pre-div-router')).indexOf('▼');
    const preBottom = rowText(rowByKey(rows, 'pre-bottom')).indexOf('┬');
    const branches = rowText(rowByKey(rows, 'branches'));
    const c0 = branches.indexOf('┌');
    const c1 = branches.indexOf('┼');
    const c2 = branches.indexOf('┐');

    assert.equal(prepStem, c1, `columns=${columns}: prep stem must align with center branch`);
    assert.equal(preTop, c1, `columns=${columns}: risk-check entry must align with center branch`);
    assert.equal(preDiv, c1, `columns=${columns}: risk-to-router arrow must align with center`);
    assert.equal(preBottom, c1, `columns=${columns}: router exit must align with center branch`);

    const laneCenters = [c0, c1, c2];
    assert.deepEqual(
      indicesOf(rowText(rowByKey(rows, 'finder-top')), '▼'),
      laneCenters,
      `columns=${columns}: finder top arrows must align with branch columns`,
    );
    assert.deepEqual(
      indicesOf(rowText(rowByKey(rows, 'finder-bottom')), '┬'),
      laneCenters,
      `columns=${columns}: finder exits must align with branch columns`,
    );
    assert.deepEqual(
      indicesOf(rowText(rowByKey(rows, 'verifier-top')), '▼'),
      laneCenters,
      `columns=${columns}: verifier entries must align with branch columns`,
    );
    assert.deepEqual(
      indicesOf(rowText(rowByKey(rows, 'verifier-bottom')), '┬'),
      laneCenters,
      `columns=${columns}: verifier exits must align with branch columns`,
    );

    const merge = rowText(rowByKey(rows, 'publish-merge'));
    assert.equal(merge.indexOf('└'), c0, `columns=${columns}: left merge must align with c0`);
    assert.equal(merge.indexOf('┼'), c1, `columns=${columns}: center merge must align with c1`);
    assert.equal(merge.indexOf('┘'), c2, `columns=${columns}: right merge must align with c2`);
    assert.equal(
      rowText(rowByKey(rows, 'publish-top')).indexOf('▼'),
      c1,
      `columns=${columns}: publish entry must align with center merge`,
    );
    assert.match(rowText(rowByKey(rows, 'publish')), /✓ Publish · done/);

    const gridRowKeys = [
      'finder-top',
      'finder-header',
      'finder-row-0',
      'finder-row-1',
      'finder-bottom',
      'verifier-top',
      'verifier-body',
      'verifier-bottom',
    ];
    const expectedWidth = rowText(rowByKey(rows, 'finder-top')).length;
    for (const key of gridRowKeys) {
      assert.equal(
        rowText(rowByKey(rows, key)).length,
        expectedWidth,
        `columns=${columns}: ${key} width must match lane grid width`,
      );
    }

    assert.equal(
      rows.filter((row) => /^\s*↓/.test(rowText(row))).length,
      0,
      'wide diagram uses box-integrated connectors with no stacked floating arrows',
    );
  }
});

test('parallel council members are grouped in the Code Finder box, never shown as sequential steps', () => {
  const review = completedDemoReview();
  const steps = liveWorkflow(
    workflowSteps({ ...defaultSettings, council: 'claude:a,codex:b' }),
    review,
  );
  for (const columns of [80, 128]) {
    const rows = buildWorkflowDiagram(steps, columns, 200, stringWidth, review.route);
    const full = rows.map(rowText).join('\n');
    assert.match(full, /CODE · 2 parallel/);
    assert.match(full, /║ ✓ Code Finder 1 · done/);
    assert.match(full, /║ ✓ Code Finder 2 · done/);
  }
});

test('running Code Finders with opaque event IDs stay inside the CODE lane at every width', () => {
  const events = demoEvents(100);
  const lastFinderStart = events.findIndex(
    (event) => event.event === 'agent-start' && event.name === 'security',
  );
  const review = events.slice(0, lastFinderStart + 1).reduce(reduceEvent, emptyState()).reviews[0];
  for (const settings of [defaultSettings, { ...defaultSettings, council: 'claude:a,codex:b' }]) {
    const steps = liveWorkflow(workflowSteps(settings), review);
    for (const columns of [40, 60, 80, 99, 100, 118, 160]) {
      const rows = buildWorkflowDiagram(steps, columns, 120, stringWidth, review.route);
      const wide = columns >= 100;
      const codeStart = rows.indexOf(rowByKey(rows, wide ? 'finder-header' : 'lane-code-head'));
      const codeEnd = rows.indexOf(rowByKey(rows, wide ? 'finder-bottom' : 'lane-intent-head'));
      const codeRight = wide ? rowText(rowByKey(rows, 'finder-top')).indexOf('╮') : Infinity;
      for (const finder of ['Code Finder 1', 'Code Finder 2']) {
        const matches = rows.flatMap((row, index) => {
          const column = rowText(row).indexOf(`● ${finder}`);
          return column < 0 ? [] : [{ index, column, key: row.key }];
        });
        const detail = `${columns} cols, council ${settings.council || '(default)'}, ${finder}`;
        assert.equal(matches.length, 1, detail);
        const [match] = matches;
        assert.ok(
          match.index > codeStart && match.index < codeEnd && match.column < codeRight,
          `${detail}: rendered outside the CODE lane in ${match.key}`,
        );
      }
    }
  }
});

test('all route combinations render skipped lanes as inactive and stay within width bounds', () => {
  for (const codeModels of [1, 2]) {
    for (const intent of [true, false]) {
      for (const security of [true, false]) {
        for (const risky of [true, false]) {
          const route: Review['route'] = {
            pr_kind: 'code',
            risky,
            code_finder_models: codeModels,
            run_intent_finder: intent,
            run_security_finder: security,
          };
          const review: Review = {
            id: 'r',
            label: 'r',
            status: 'running',
            started: 0,
            agents: [],
            route,
          };
          const steps = liveWorkflow(
            workflowSteps({ ...defaultSettings, council: 'claude:a,codex:b' }),
            review,
          );
          for (const columns of [50, 80, 99, 100, 130]) {
            const innerWidth = Math.max(20, columns - 6);
            const rows = buildWorkflowDiagram(steps, columns, 10, stringWidth, route);
            for (const row of rows) {
              assert.ok(
                rowText(row).length <= innerWidth,
                `overflow at columns=${columns} key=${row.key}`,
              );
            }
            const full = rows.map(rowText).join('\n');
            assert.match(full, risky ? /Router · code · risky/ : /Router · code · standard/);
            if (codeModels === 1) {
              assert.doesNotMatch(full, /CODE · 2 parallel/);
              assert.match(full, /Code Finder 2 · skipped/);
            }
            if (!intent) assert.match(full, /INTENT · skipped/);
            if (!security) assert.match(full, /SECURITY · skipped/);
            if (columns >= 100) {
              const branches = rowByKey(rows, 'branches');
              const rightArm = branches.segments.at(-1);
              assert.equal(rightArm?.tone === 'inactive', !security);
            }
          }
        }
      }
    }
  }
});

test('running and failed steps propagate semantic tones to their lane boxes and handle extra agents', () => {
  const events = demoEvents(10);
  const parallelStart = events.findIndex(
    (event) => event.event === 'agent-start' && event.name === 'security',
  );
  const midState = events.slice(0, parallelStart + 1).reduce(reduceEvent, emptyState());
  const midReview = midState.reviews[0];
  const midSteps = liveWorkflow(
    workflowSteps({ ...defaultSettings, council: 'claude:a,codex:b' }),
    midReview,
  );
  const midRows = buildWorkflowDiagram(midSteps, 128, 100, stringWidth, midReview.route);
  const finderTop = rowByKey(midRows, 'finder-top');
  assert.ok(
    finderTop.segments.filter((s) => s.text.includes('╭')).every((s) => s.tone === 'running'),
    'all three active Finder boxes highlight cyan while running in parallel',
  );

  const failedReview: Review = {
    ...midReview,
    agents: [
      { id: 'code', name: 'code', model: 'claude:a', status: 'failed', started: 1, ended: 2 },
      {
        id: 'thread-1',
        name: 'judge-fix',
        model: 'claude:a',
        status: 'done',
        started: 2,
        ended: 3,
      },
      {
        id: 'thread-2',
        name: 'judge-fix',
        model: 'claude:a',
        status: 'failed',
        started: 3,
        ended: 4,
      },
    ],
  };
  const failedSteps = liveWorkflow(workflowSteps(defaultSettings), failedReview);
  const failedRows = buildWorkflowDiagram(failedSteps, 128, 10, stringWidth, failedReview.route);
  assert.equal(rowByKey(failedRows, 'finder-top').segments[0]?.tone, 'failed');
  const firstCheck = rowByKey(failedRows, 'extra-0-thread-1');
  const secondCheck = rowByKey(failedRows, 'extra-1-thread-2');
  assert.match(rowText(firstCheck), /✓ judge-fix · done 1s/);
  assert.match(rowText(secondCheck), /× judge-fix · failed 1s/);
  assert.equal(firstCheck.segments[0]?.tone, 'done');
  assert.equal(secondCheck.segments[0]?.tone, 'failed');
});

test('CJK and emoji fit by display cells without splitting graphemes', () => {
  const message = '失敗👩🏽‍💻'.repeat(45);
  const steps = workflowSteps(defaultSettings).map((step) =>
    step.id === 'code'
      ? { ...step, label: '審査👩🏽‍💻'.repeat(10), error: message, status: 'failed' }
      : step,
  );
  for (const columns of [40, 76, 100, 110, 130]) {
    const rows = buildWorkflowDiagram(steps, columns, 1, stringWidth);
    for (const row of rows)
      assert.ok(stringWidth(rowText(row)) <= columns - 6, `${columns}: ${row.key}`);
    const errorText = rowText(rowByKey(rows, 'finder-error-code'));
    assert.match(errorText, /審査👩🏽‍💻/u);
    assert.match(errorText, /…$/);
    const finder = rowByKey(rows, columns < 100 ? 'code' : 'finder-row-0');
    const finderText = rowText(finder);
    assert.match(finderText, /審査👩🏽‍💻/u);
    for (const content of [errorText, finderText])
      assert.doesNotMatch(content.replaceAll('👩🏽‍💻', ''), /👩|🏽|\u200D|💻|[\uD800-\uDFFF]/u);
    if (columns >= 100)
      assert.equal(stringWidth(finderText), stringWidth(rowText(rowByKey(rows, 'finder-top'))));
  }
  assert.ok(buildWorkflowDiagram([], 40, 1, stringWidth).length > 0);
});
