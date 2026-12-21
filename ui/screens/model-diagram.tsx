import { Box, Text, useInput } from 'ink';
import type { useSetup } from '../core/use-setup.js';
import { stepEffort, type stepDraftDiff, type WorkflowStep } from '../domain/workflow.js';
import type { EffortStep } from '../domain/setup.js';
import { buildLanes } from '../domain/workflow-diagram.js';

export function ModelDiagram({
  setup,
  columns,
  stepDiffs,
}: {
  setup: ReturnType<typeof useSetup>;
  columns: number;
  stepDiffs: ReadonlyMap<string, ReturnType<typeof stepDraftDiff>>;
}) {
  const { steps, lastMenuId, setLastMenuId } = setup;
  const active = steps.filter((step) => step.origin !== 'unused');
  const { lanes } = buildLanes(active);
  const focus = lastMenuId === 'council' ? 'code' : lastMenuId;
  const selected = active.find((step) => step.id === focus) ?? active[0];
  const column = lanes.findIndex(
    (lane) =>
      lane.verifier?.id === selected.id || lane.finders.some((step) => step.id === selected.id),
  );
  const verifying = selected.id.startsWith('verifier-');
  const diff = stepDiffs.get(selected.id);
  useInput((input, key) => {
    if (key.ctrl || key.meta) return;
    if (input === 'e') setup.editStepEffort(selected.id);
    if (key.return) setup.pickStep(selected.id);
    if (input === '[' || input === ']') setup.cycleSummaryItem(selected.id, input === '[' ? -1 : 1);
    if (key.leftArrow || key.rightArrow) {
      const next = column < 0 ? (key.leftArrow ? 0 : 2) : (column + (key.leftArrow ? 2 : 1)) % 3;
      const lane = lanes[next];
      const target = verifying ? lane.verifier : lane.finders[0];
      if (target) setLastMenuId(target.id);
    }
    if (key.upArrow || key.downArrow) {
      const lane = lanes[Math.max(0, column)];
      const order = ['risk-check', ...lane.finders.map((step) => step.id), lane.verifier?.id];
      const target = order[order.indexOf(selected.id) + (key.downArrow ? 1 : -1)];
      if (target) setLastMenuId(target);
    }
  });

  const width = Math.min(42, Math.floor((columns - 6) / 3));
  const branch = '─'.repeat(width + 1);
  const line = (value: string) => (
    <Box justifyContent="center">
      <Text dimColor wrap="truncate-end">
        {value}
      </Text>
    </Box>
  );
  const model = (step: WorkflowStep) => {
    const focused = selected.id === step.id;
    const edited = stepDiffs.get(step.id);
    const origin = active.find((item) => item.id === step.id)?.origin;
    const badge = origin === 'council' ? step.label : origin;
    const assigned = !step.model.includes('(');
    const effort = ` [${stepEffort(setup.settings, step)}]`;
    const room = (step.id === 'risk-check' ? columns - 14 : width - 5) - effort.length;
    const name = step.model.length <= room ? step.model : step.model.replace(/^[^:]+:/, '');
    const display = name.length <= room ? name : name.slice(0, room - 6) + '…' + name.slice(-5);
    return (
      <Text
        key={step.id}
        wrap="truncate-end"
        inverse={focused}
        bold={focused}
        color={focused ? 'cyan' : edited ? 'yellow' : undefined}
      >
        {focused ? '›' : ' '}
        {edited ? '*' : assigned ? '✓' : ' '} {display}
        {effort}
        {assigned && badge && room >= step.model.length + badge.length + 3 ? ` [${badge}]` : ''}
      </Text>
    );
  };
  const risk = active[0];
  const second = lanes[0].finders.length > 1;
  return (
    <Box flexDirection="column">
      <Box justifyContent="center">
        <Text bold color="cyan">
          Risk Check{' '}
        </Text>
        {model(risk)}
      </Box>
      {line('↓ Router · rules · no model')}
      {line(`┌${branch}┴${branch}┐`)}
      <Box justifyContent="center" gap={2}>
        {lanes.map((lane, i) => (
          <Box
            key={lane.id}
            width={width}
            flexDirection="column"
            borderStyle="round"
            borderColor={i === column ? 'cyan' : 'gray'}
          >
            <Text bold color="cyan" wrap="truncate-end">
              {' '}
              {lane.title} · Finder{lane.finders.length > 1 ? 's' : ''}
            </Text>
            {lane.finders.map(model)}
            {second && lane.finders.length === 1 && <Text> </Text>}
            <Text dimColor> ↓</Text>
            <Text bold color="cyan">
              {' '}
              Verifier
            </Text>
            {lane.verifier && model(lane.verifier)}
          </Box>
        ))}
      </Box>
      {line(`└${branch}┬${branch}┘`)}
      {line('Publish · no model')}
      <Text wrap="truncate-end">
        <Text color="cyan" bold>
          Selected:{' '}
        </Text>
        {selected.label} · {selected.model} · {selected.origin} ·{' '}
        {stepEffort(setup.settings, selected)}{' '}
        {setup.settings.stepEfforts?.[selected.id as EffortStep] ? '(override)' : '(inherited)'}
      </Text>
      <Text color={diff ? 'yellow' : undefined} dimColor={!diff} wrap="truncate-end">
        {diff
          ? `Draft change: ${diff.before} → ${diff.after}`
          : `${selected.condition} · ${setup.catalogStatus}`}
      </Text>
    </Box>
  );
}
