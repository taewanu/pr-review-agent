import type { Review } from './review.js';
import { elapsed, type WorkflowStep } from './workflow.js';

export type DiagramTone =
  'done' | 'running' | 'failed' | 'inactive' | 'muted' | 'header' | 'default';

export type DiagramSegment = {
  text: string;
  tone?: DiagramTone;
  bold?: boolean;
  node?: boolean;
};

export type DiagramRow = {
  key: string;
  segments: DiagramSegment[];
  groupEnd?: boolean;
};

export function diagramPage(rows: DiagramRow[], offset: number, capacity: number) {
  const boundaries = [
    0,
    ...rows.flatMap((row, index) => (row.groupEnd || index === rows.length - 1 ? [index + 1] : [])),
  ];
  if (rows.length <= capacity) return { start: 0, end: rows.length, maxOffset: 0 };
  const room = Math.max(1, capacity - 1);
  const pages: { start: number; end: number }[] = [];
  for (let group = 0; group < boundaries.length - 1;) {
    const start = boundaries[group];
    const groupEnd = boundaries[group + 1];
    if (groupEnd - start > room) {
      for (let row = start; row < groupEnd; row += room)
        pages.push({ start: row, end: Math.min(row + room, groupEnd) });
      group += 1;
      continue;
    }
    let end = groupEnd;
    group += 1;
    while (group < boundaries.length - 1 && boundaries[group + 1] <= start + room) {
      end = boundaries[group + 1];
      group += 1;
    }
    pages.push({ start, end });
  }
  const maxOffset = pages.length - 1;
  return { ...pages[Math.min(offset, maxOffset)], maxOffset };
}

const prepLabels = ['Access', 'PR', 'Clone', 'Checkout', 'Diff'] as const;

export function rowText(row: DiagramRow): string {
  return row.segments.map((segment) => segment.text).join('');
}

function symbol(step?: WorkflowStep): string {
  return step?.status === 'done'
    ? '✓'
    : step?.status === 'running'
      ? '●'
      : step?.status === 'failed'
        ? '×'
        : '·';
}

function isInactive(step?: WorkflowStep): boolean {
  return step?.status === 'skipped' || step?.status === 'not run';
}

function stepTone(step?: WorkflowStep): DiagramTone {
  if (!step) return 'muted';
  if (isInactive(step)) return 'inactive';
  if (step.status === 'failed') return 'failed';
  if (step.status === 'running') return 'running';
  if (step.status === 'done') return 'done';
  return 'default';
}

function boxTone(steps: WorkflowStep[]): DiagramTone {
  if (!steps.length) return 'muted';
  if (steps.some((step) => step.status === 'failed')) return 'failed';
  if (steps.some((step) => step.status === 'running')) return 'running';
  const active = steps.filter((step) => !isInactive(step));
  if (!active.length) return 'inactive';
  if (active.every((step) => step.status === 'done')) return 'done';
  return 'muted';
}

function stepLabel(step: WorkflowStep, now: number): string {
  const activity = step.agent ?? step.phase;
  const time = activity ? ` ${elapsed(activity, now)}s` : '';
  return `${symbol(step)} ${step.label} · ${step.status ?? 'pending'}${time}`;
}

function publishLabel(step: WorkflowStep, now: number, publishDetail?: string): string {
  const detail = publishDetail ?? 'combine findings & post review';
  return `${stepLabel(step, now)} · ${detail}`;
}

function routerLabel(step: WorkflowStep, now: number, route?: Review['route']): string {
  if (route) {
    const kind = route.pr_kind ?? 'code';
    const risk = route.risky ? 'risky' : 'standard';
    return `${symbol(step)} ${step.label} · ${kind} · ${risk} · rules`;
  }
  return `${stepLabel(step, now)} · ${step.model}`;
}

function fit(text: string, width: number): string {
  if (width <= 0) return '';
  const trimmed =
    text.length > width ? (width === 1 ? text.slice(0, 1) : `${text.slice(0, width - 1)}…`) : text;
  return trimmed.padEnd(width);
}

function borderLine(
  left: string,
  right: string,
  width: number,
  markerIndex?: number,
  marker?: string,
): string {
  const inner = Math.max(0, width - 2);
  if (markerIndex !== undefined && marker && markerIndex >= 1 && markerIndex <= width - 2) {
    const before = markerIndex - 1;
    const after = inner - before - 1;
    return `${left}${'─'.repeat(before)}${marker}${'─'.repeat(after)}${right}`;
  }
  return `${left}${'─'.repeat(inner)}${right}`;
}

type Lane = {
  id: string;
  title: string;
  finders: WorkflowStep[];
  verifier?: WorkflowStep;
};

function buildLanes(steps: WorkflowStep[]): {
  preparation: WorkflowStep[];
  preReview: WorkflowStep[];
  lanes: Lane[];
  publish?: WorkflowStep;
  extra: WorkflowStep[];
} {
  const byId = (id: string) => steps.find((step) => step.id === id);
  const preparation = steps.filter((step) => step.id.startsWith('phase-'));
  const preReview = ['risk-check', 'router']
    .map(byId)
    .filter((step): step is WorkflowStep => !!step);
  const lanes: Lane[] = [
    {
      id: 'code',
      title: 'CODE',
      finders: steps.filter((step) => /^code(?:-\d+)?$/.test(step.agent?.name ?? step.id)),
      verifier: byId('verifier-code'),
    },
    {
      id: 'intent',
      title: 'INTENT',
      finders: [byId('intent')].filter((step): step is WorkflowStep => !!step),
      verifier: byId('verifier-intent'),
    },
    {
      id: 'security',
      title: 'SECURITY',
      finders: [byId('security')].filter((step): step is WorkflowStep => !!step),
      verifier: byId('verifier-security'),
    },
  ];
  const publish = byId('publish');
  const covered = new Set<string>([
    ...preparation.map((step) => step.id),
    ...preReview.map((step) => step.id),
    ...lanes.flatMap((lane) => [
      ...lane.finders.map((step) => step.id),
      ...(lane.verifier ? [lane.verifier.id] : []),
    ]),
    ...(publish ? [publish.id] : []),
  ]);
  const extra = steps.filter((step) => !covered.has(step.id));
  return { preparation, preReview, lanes, publish, extra };
}

export type ThumbnailCell = { upper?: DiagramTone; lower?: DiagramTone };

export function downsampleDiagram(
  rows: DiagramRow[],
  width: number,
  height: number,
): ThumbnailCell[][] {
  const source = rows.map(({ segments }) =>
    segments.flatMap(({ text, tone, node }) => {
      const color =
        node && (tone === 'done' || tone === 'running' || tone === 'failed' || tone === 'default')
          ? tone
          : undefined;
      return Array.from(text, (character) => (/\s/u.test(character) ? undefined : color));
    }),
  );
  const sourceWidth = source.reduce((max, row) => Math.max(max, row.length), 0);
  const pixel = (x: number, y: number) => {
    const left = Math.floor((x * sourceWidth) / width);
    const right = Math.max(left + 1, Math.floor(((x + 1) * sourceWidth) / width));
    const top = Math.floor((y * source.length) / (height * 2));
    const bottom = Math.max(top + 1, Math.floor(((y + 1) * source.length) / (height * 2)));
    const counts = new Map<DiagramTone, number>();
    for (let row = top; row < bottom; row++) {
      for (let column = left; column < right; column++) {
        const tone = source[row]?.[column];
        if (tone) counts.set(tone, (counts.get(tone) ?? 0) + 1);
      }
    }
    let dominant: DiagramTone | undefined;
    let count = 0;
    for (const [tone, occurrences] of counts)
      if (occurrences > count) {
        dominant = tone;
        count = occurrences;
      }
    return dominant;
  };
  return Array.from({ length: height }, (_, y) =>
    Array.from({ length: width }, (_, x) => ({
      upper: pixel(x, y * 2),
      lower: pixel(x, y * 2 + 1),
    })),
  );
}

function laneTitle(lane: Lane): string {
  const activeFinders = lane.finders.filter((step) => !isInactive(step));
  const laneSkipped =
    lane.finders.length > 0 &&
    activeFinders.length === 0 &&
    (!lane.verifier || isInactive(lane.verifier));
  if (laneSkipped) return `${lane.title} · skipped`;
  if (activeFinders.length > 1) return `${lane.title} · ${activeFinders.length} parallel`;
  return lane.title;
}

function prepSegments(preparation: WorkflowStep[], maxWidth: number): DiagramSegment[] {
  const raw: DiagramSegment[] = [{ text: 'Prep  ', tone: 'muted' }];
  preparation.forEach((step, index) => {
    if (index > 0) raw.push({ text: ' → ', tone: 'muted' });
    const name = prepLabels[index] ?? step.label;
    raw.push({ text: `${symbol(step)} ${name}`, tone: stepTone(step), node: true });
  });
  return truncateSegments(raw, maxWidth);
}

function truncateSegments(segments: DiagramSegment[], maxWidth: number): DiagramSegment[] {
  if (maxWidth <= 0) return [];
  const total = segments.reduce((sum, segment) => sum + segment.text.length, 0);
  if (total <= maxWidth) return segments;
  const limit = Math.max(0, maxWidth - 1);
  const out: DiagramSegment[] = [];
  let used = 0;
  for (const segment of segments) {
    if (used >= limit) break;
    const remaining = limit - used;
    if (segment.text.length <= remaining) {
      out.push(segment);
      used += segment.text.length;
    } else {
      out.push({ ...segment, text: segment.text.slice(0, remaining) });
      used = limit;
    }
  }
  out.push({ text: '…', tone: 'muted' });
  return out;
}

function buildNarrowDiagram(
  steps: WorkflowStep[],
  innerWidth: number,
  now: number,
  route?: Review['route'],
  publishDetail?: string,
): DiagramRow[] {
  const { preparation, preReview, lanes, publish, extra } = buildLanes(steps);
  const rows: DiagramRow[] = [];
  if (preparation.length) {
    rows.push({ key: 'prep', segments: prepSegments(preparation, innerWidth), groupEnd: true });
  }
  for (const step of preReview) {
    if (rows.length)
      rows.push({ key: `${step.id}-stem`, segments: [{ text: '  │', tone: 'muted' }] });
    const text =
      step.id === 'router'
        ? routerLabel(step, now, route)
        : `${stepLabel(step, now)} · ${step.model}`;
    rows.push({
      key: step.id,
      groupEnd: true,
      segments: truncateSegments(
        [
          { text: '  ▼ ', tone: 'muted' },
          { text, tone: stepTone(step), bold: step.status === 'running', node: true },
        ],
        innerWidth,
      ),
    });
  }
  if (preReview.length)
    rows.push({ key: 'lanes-stem', segments: [{ text: '  │', tone: 'muted' }] });
  lanes.forEach((lane, laneIndex) => {
    const isLast = laneIndex === lanes.length - 1;
    const branch = isLast ? '  └─ ' : '  ├─ ';
    const rail = isLast ? '     ' : '  │  ';
    const laneAllSteps = [...lane.finders, ...(lane.verifier ? [lane.verifier] : [])];
    const laneInactive = laneAllSteps.length > 0 && laneAllSteps.every(isInactive);
    const activeFinders = lane.finders.filter((step) => !isInactive(step));
    const parallel = activeFinders.length > 1;
    rows.push({
      key: `lane-${lane.id}-head`,
      segments: truncateSegments(
        [
          { text: branch, tone: laneInactive ? 'inactive' : 'muted' },
          {
            text: laneTitle(lane),
            tone: laneInactive ? 'inactive' : 'header',
            bold: !laneInactive,
          },
        ],
        innerWidth,
      ),
    });
    for (const finder of lane.finders) {
      const prefix = parallel && !isInactive(finder) ? '║ ' : '  ';
      rows.push({
        key: finder.id,
        segments: truncateSegments(
          [
            { text: rail, tone: 'muted' },
            { text: prefix, tone: parallel ? 'header' : 'muted' },
            {
              text: stepLabel(finder, now),
              tone: stepTone(finder),
              bold: finder.status === 'running',
              node: true,
            },
          ],
          innerWidth,
        ),
      });
    }
    if (lane.verifier) {
      const verifierInactive = isInactive(lane.verifier) || laneInactive;
      rows.push({
        key: lane.verifier.id,
        segments: truncateSegments(
          [
            { text: rail, tone: 'muted' },
            { text: '└─▼ ', tone: verifierInactive ? 'inactive' : 'muted' },
            {
              text: stepLabel(lane.verifier, now),
              tone: verifierInactive ? 'inactive' : stepTone(lane.verifier),
              bold: lane.verifier.status === 'running',
              node: true,
            },
          ],
          innerWidth,
        ),
      });
    }
    rows[rows.length - 1].groupEnd = true;
  });
  if (publish) {
    rows.push({ key: 'publish-stem', segments: [{ text: '  │', tone: 'muted' }] });
    rows.push({
      key: publish.id,
      groupEnd: true,
      segments: truncateSegments(
        [
          { text: '  ▼ ', tone: 'muted' },
          {
            text: publishLabel(publish, now, publishDetail),
            tone: stepTone(publish),
            bold: publish.status === 'running',
            node: true,
          },
        ],
        innerWidth,
      ),
    });
  }
  extra.forEach((step, index) => {
    rows.push({
      key: `extra-${index}-${step.id}`,
      groupEnd: true,
      segments: truncateSegments(
        [{ text: `  ${stepLabel(step, now)} · ${step.model}`, tone: stepTone(step), node: true }],
        innerWidth,
      ),
    });
  });
  return rows;
}

function buildWideDiagram(
  steps: WorkflowStep[],
  innerWidth: number,
  now: number,
  route?: Review['route'],
  publishDetail?: string,
): DiagramRow[] {
  const { preparation, preReview, lanes, publish, extra } = buildLanes(steps);
  const gap = innerWidth >= 108 ? 2 : 1;
  const colWidth = Math.min(40, Math.floor((innerWidth - gap * 2) / 3));
  const diagramWidth = colWidth * 3 + gap * 2;
  const localCenter = Math.floor((colWidth - 1) / 2);
  const c0 = localCenter;
  const c1 = colWidth + gap + localCenter;
  const c2 = (colWidth + gap) * 2 + localCenter;
  const topWidth = Math.min(diagramWidth, Math.max(colWidth + 20, 62));
  const topLeft = Math.max(0, Math.min(diagramWidth - topWidth, c1 - Math.floor(topWidth / 2)));
  const topCenterLocal = c1 - topLeft;
  const topPad = ' '.repeat(topLeft);
  const topInner = topWidth - 4;
  const rows: DiagramRow[] = [];

  if (preparation.length) {
    const prep = prepSegments(preparation, innerWidth);
    const prepLen = prep.reduce((sum, segment) => sum + segment.text.length, 0);
    const prepPad = Math.max(0, Math.min(innerWidth - prepLen, c1 - Math.floor(prepLen / 2)));
    rows.push({
      key: 'prep',
      groupEnd: true,
      segments: prepPad > 0 ? [{ text: ' '.repeat(prepPad) }, ...prep] : prep,
    });
    if (preReview.length) {
      rows.push({
        key: 'prep-stem',
        segments: [{ text: `${' '.repeat(c1)}│`, tone: boxTone(preparation) }],
      });
    }
  }

  if (preReview.length) {
    const topBorderTone = boxTone(preReview);
    rows.push({
      key: 'pre-top',
      segments: [
        { text: topPad },
        {
          text: borderLine(
            '╭',
            '╮',
            topWidth,
            preparation.length ? topCenterLocal : undefined,
            '▼',
          ),
          tone: topBorderTone,
        },
      ],
    });
    preReview.forEach((step, index) => {
      if (index > 0) {
        rows.push({
          key: `pre-div-${step.id}`,
          segments: [
            { text: topPad },
            { text: borderLine('├', '┤', topWidth, topCenterLocal, '▼'), tone: topBorderTone },
          ],
        });
      }
      const text =
        step.id === 'router'
          ? routerLabel(step, now, route)
          : `${stepLabel(step, now)} · ${step.model}`;
      rows.push({
        key: step.id,
        segments: [
          { text: topPad },
          { text: '│ ', tone: topBorderTone },
          {
            text: fit(text, topInner),
            tone: stepTone(step),
            bold: step.status === 'running',
            node: true,
          },
          { text: ' │', tone: topBorderTone },
        ],
      });
    });
    rows.push({
      key: 'pre-bottom',
      groupEnd: true,
      segments: [
        { text: topPad },
        { text: borderLine('╰', '╯', topWidth, topCenterLocal, '┬'), tone: topBorderTone },
      ],
    });
  }

  const laneMeta = lanes.map((lane) => {
    const finderTone = boxTone(lane.finders);
    const verifierSteps = lane.verifier ? [lane.verifier] : [];
    const verifierTone = boxTone(verifierSteps);
    const laneSteps = [...lane.finders, ...verifierSteps];
    const laneTone = boxTone(laneSteps);
    const activeFinders = lane.finders.filter((step) => !isInactive(step));
    return {
      lane,
      finderTone,
      verifierTone,
      laneTone,
      parallel: activeFinders.length > 1,
      inactive: laneTone === 'inactive',
    };
  });

  const anyActive = laneMeta.some((meta) => !meta.inactive);
  const centerJunctionTone: DiagramTone = anyActive ? laneMeta[1].finderTone : 'inactive';
  rows.push({
    key: 'branches',
    segments: [
      { text: ' '.repeat(c0) },
      { text: `┌${'─'.repeat(c1 - c0 - 1)}`, tone: laneMeta[0].finderTone },
      {
        text: '┼',
        tone: centerJunctionTone === 'inactive' && anyActive ? 'muted' : centerJunctionTone,
      },
      { text: `${'─'.repeat(c2 - c1 - 1)}┐`, tone: laneMeta[2].finderTone },
    ],
  });

  const gapSeg: DiagramSegment = { text: ' '.repeat(gap) };
  const joinColumns = (
    key: string,
    renderCol: (meta: (typeof laneMeta)[number]) => DiagramSegment[],
    groupEnd = false,
  ): DiagramRow => {
    const segments: DiagramSegment[] = [];
    laneMeta.forEach((meta, index) => {
      if (index > 0) segments.push(gapSeg);
      segments.push(...renderCol(meta));
    });
    return { key, segments, groupEnd };
  };

  const boxInner = colWidth - 4;
  rows.push(
    joinColumns('finder-top', (meta) => [
      {
        text: borderLine('╭', '╮', colWidth, localCenter, '▼'),
        tone: meta.finderTone,
      },
    ]),
  );

  rows.push(
    joinColumns('finder-header', (meta) => [
      { text: '│ ', tone: meta.finderTone },
      {
        text: fit(laneTitle(meta.lane), boxInner),
        tone: meta.inactive ? 'inactive' : 'header',
        bold: !meta.inactive,
      },
      { text: ' │', tone: meta.finderTone },
    ]),
  );

  const maxFinders = Math.max(1, ...lanes.map((lane) => lane.finders.length));
  for (let i = 0; i < maxFinders; i++) {
    rows.push(
      joinColumns(`finder-row-${i}`, (meta) => {
        const finder = meta.lane.finders[i];
        if (!finder) {
          return [
            { text: '│ ', tone: meta.finderTone },
            { text: ' '.repeat(boxInner) },
            { text: ' │', tone: meta.finderTone },
          ];
        }
        const prefix = meta.parallel && !isInactive(finder) ? '║ ' : '';
        return [
          { text: '│ ', tone: meta.finderTone },
          ...(prefix
            ? [
                { text: prefix, tone: 'header' as DiagramTone },
                {
                  text: fit(stepLabel(finder, now), boxInner - prefix.length),
                  tone: stepTone(finder),
                  bold: finder.status === 'running',
                  node: true,
                },
              ]
            : [
                {
                  text: fit(stepLabel(finder, now), boxInner),
                  tone: stepTone(finder),
                  bold: finder.status === 'running',
                  node: true,
                },
              ]),
          { text: ' │', tone: meta.finderTone },
        ];
      }),
    );
  }

  rows.push(
    joinColumns(
      'finder-bottom',
      (meta) => [
        {
          text: borderLine('╰', '╯', colWidth, localCenter, '┬'),
          tone: meta.finderTone,
        },
      ],
      true,
    ),
  );

  rows.push(
    joinColumns('verifier-top', (meta) => [
      {
        text: borderLine('╭', '╮', colWidth, localCenter, '▼'),
        tone: meta.inactive ? 'inactive' : meta.verifierTone,
      },
    ]),
  );

  rows.push(
    joinColumns('verifier-body', (meta) => {
      const verifier = meta.lane.verifier;
      const tone = meta.inactive ? 'inactive' : meta.verifierTone;
      return [
        { text: '│ ', tone },
        {
          text: fit(verifier ? stepLabel(verifier, now) : '—', boxInner),
          tone: meta.inactive ? 'inactive' : stepTone(verifier),
          bold: verifier?.status === 'running',
          node: true,
        },
        { text: ' │', tone },
      ];
    }),
  );

  rows.push(
    joinColumns(
      'verifier-bottom',
      (meta) => [
        {
          text: borderLine('╰', '╯', colWidth, publish ? localCenter : undefined, '┬'),
          tone: meta.inactive ? 'inactive' : meta.verifierTone,
        },
      ],
      true,
    ),
  );

  if (publish) {
    const publishBorderTone = boxTone([publish]);
    const leftMergeTone: DiagramTone = laneMeta[0].inactive ? 'inactive' : laneMeta[0].verifierTone;
    const centerMergeTone: DiagramTone =
      laneMeta[1].inactive && anyActive
        ? 'muted'
        : laneMeta[1].inactive
          ? 'inactive'
          : laneMeta[1].verifierTone;
    const rightMergeTone: DiagramTone = laneMeta[2].inactive
      ? 'inactive'
      : laneMeta[2].verifierTone;
    rows.push({
      key: 'publish-merge',
      segments: [
        { text: ' '.repeat(c0) },
        { text: `└${'─'.repeat(c1 - c0 - 1)}`, tone: leftMergeTone },
        { text: '┼', tone: centerMergeTone },
        { text: `${'─'.repeat(c2 - c1 - 1)}┘`, tone: rightMergeTone },
      ],
    });
    rows.push({
      key: 'publish-top',
      segments: [
        { text: topPad },
        {
          text: borderLine('╭', '╮', topWidth, topCenterLocal, '▼'),
          tone: publishBorderTone,
        },
      ],
    });
    rows.push({
      key: publish.id,
      segments: [
        { text: topPad },
        { text: '│ ', tone: publishBorderTone },
        {
          text: fit(publishLabel(publish, now, publishDetail), topInner),
          tone: stepTone(publish),
          bold: publish.status === 'running',
          node: true,
        },
        { text: ' │', tone: publishBorderTone },
      ],
    });
    rows.push({
      key: 'publish-bottom',
      groupEnd: true,
      segments: [
        { text: topPad },
        { text: borderLine('╰', '╯', topWidth), tone: publishBorderTone },
      ],
    });
  }

  extra.forEach((step, index) => {
    rows.push({
      key: `extra-${index}-${step.id}`,
      groupEnd: true,
      segments: truncateSegments(
        [{ text: `${stepLabel(step, now)} · ${step.model}`, tone: stepTone(step), node: true }],
        innerWidth,
      ),
    });
  });

  return rows;
}

export function buildWorkflowDiagram(
  steps: WorkflowStep[],
  columns: number,
  now: number,
  route?: Review['route'],
  publishDetail?: string,
): DiagramRow[] {
  const innerWidth = Math.max(20, columns - 6);
  if (columns < 100) return buildNarrowDiagram(steps, innerWidth, now, route, publishDetail);
  return buildWideDiagram(steps, innerWidth, now, route, publishDetail);
}
