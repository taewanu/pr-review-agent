import { Text } from 'ink';
import type { ReactNode } from 'react';
import { elapsed, type WorkflowStep } from '../domain/workflow.js';

function symbol(step?: WorkflowStep) {
  return step?.status === 'done'
    ? '✓'
    : step?.status === 'running'
      ? '●'
      : step?.status === 'failed'
        ? '×'
        : '·';
}

function inactive(step?: WorkflowStep) {
  return step?.status === 'skipped' || step?.status === 'not run';
}

function label(step: WorkflowStep, now: number) {
  const time = step.agent ? ` ${elapsed(step.agent, now)}s` : '';
  return `${symbol(step)} ${step.label} · ${step.status ?? 'pending'}${time}`;
}

export function diagramRows(steps: WorkflowStep[], columns: number, now: number): ReactNode[] {
  const width = Math.max(1, Math.floor((columns - 8) / 3));
  const rootIndent = columns >= 100 ? ' '.repeat(width + 2) : '';
  const byId = (id: string) => steps.find((step) => step.id === id);
  const rows: ReactNode[] = [];
  const preparation = steps.filter((step) => step.id.startsWith('phase-'));
  if (preparation.length)
    rows.push(
      <Text key="preparation" dimColor wrap="truncate-end">
        {preparation
          .map((step, i) => `${['Access', 'PR', 'Clone', 'Checkout', 'Diff'][i]} ${symbol(step)}`)
          .join(' → ')}
      </Text>,
    );
  for (const id of ['risk-check', 'router']) {
    const step = byId(id);
    if (!step) continue;
    rows.push(
      <Text
        key={id}
        dimColor={inactive(step)}
        color={inactive(step) ? 'gray' : step.status === 'running' ? 'cyan' : undefined}
        wrap="truncate-end"
      >
        {rootIndent}
        {label(step, now)} · {step.model}
      </Text>,
    );
    if (id === 'risk-check')
      rows.push(
        <Text key="risk-arrow" dimColor>
          {rootIndent}↓
        </Text>,
      );
  }
  const lanes = [
    {
      name: 'Code',
      finders: steps.filter((step) => /^code(?:-\d+)?$/.test(step.id)),
      verifier: byId('verifier-code'),
    },
    {
      name: 'Intent',
      finders: [byId('intent')].filter((step): step is WorkflowStep => !!step),
      verifier: byId('verifier-intent'),
    },
    {
      name: 'Security',
      finders: [byId('security')].filter((step): step is WorkflowStep => !!step),
      verifier: byId('verifier-security'),
    },
  ];
  if (columns < 100) {
    for (const lane of lanes) {
      rows.push(<Text key={`${lane.name}-branch`} dimColor>{`  ├─ ${lane.name} review`}</Text>);
      for (const step of [...lane.finders, ...(lane.verifier ? [lane.verifier] : [])])
        rows.push(
          <Text
            key={step.id}
            dimColor={inactive(step)}
            color={inactive(step) ? 'gray' : step.status === 'running' ? 'cyan' : undefined}
            wrap="truncate-end"
          >
            {'    '}
            {step.id.startsWith('verifier-') ? '↓ ' : ''}
            {label(step, now)}
          </Text>,
        );
    }
  } else {
    rows.push(
      <Text key="branches" dimColor>
        {'  ┌'.padEnd(width, '─')}
        {'┴'.padEnd(width, '─')}
        {'┐'}
      </Text>,
    );
    const maxFinders = Math.max(...lanes.map((lane) => lane.finders.length));
    for (let i = 0; i < maxFinders + 2; i++)
      rows.push(
        <Text key={`lane-${i}`} wrap="truncate-end">
          {lanes.map((lane) => {
            const step =
              i < maxFinders ? lane.finders[i] : i === maxFinders + 1 ? lane.verifier : undefined;
            const text = step ? label(step, now) : '  ↓';
            const dim = inactive(step) || lane.finders.every(inactive);
            return (
              <Text
                key={lane.name}
                dimColor={dim}
                color={dim ? 'gray' : step?.status === 'running' ? 'cyan' : undefined}
              >
                {(text.length > width ? `${text.slice(0, width - 1)}…` : text).padEnd(width)}
              </Text>
            );
          })}
        </Text>,
      );
  }
  return rows;
}
