import { useState } from 'react';
import { Box, Text, useInput, useIsScreenReaderEnabled } from 'ink';
import {
  Field,
  Menu,
  Panel,
  useTerminalSize,
  type BadgeColor,
  type MenuItem,
} from '../components/primitives.js';
import { useFrame } from '../core/use-frame.js';
import { useSetup } from '../core/use-setup.js';
import {
  efforts,
  harnesses,
  maxParallelMax,
  maxParallelMin,
  maxParallelPresets,
  normalizedMaxParallel,
  type CatalogModel,
} from '../domain/setup.js';
import {
  codeFinderModelLimit,
  councilMembers,
  stepDraftDiff,
  uniqueEditableModels,
  type StepOrigin,
} from '../domain/workflow.js';
import { ModelDiagram } from './model-diagram.js';
import { SetupNavigation } from './setup-navigation.js';

const SPINNER_FRAMES = ['⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏'] as const;

function catalogMenuItem({ label, value, hint }: CatalogModel): MenuItem<string> {
  return { label, value, detail: hint && `· Supported efforts: ${hint.replaceAll(',', ', ')}` };
}

function originBadge(origin: StepOrigin): { text: string; color: BadgeColor } {
  switch (origin) {
    case 'custom':
      return { text: 'custom', color: 'magenta' };
    case 'council':
      return { text: 'council', color: 'cyan' };
    case 'unused':
      return { text: 'unused', color: 'yellow' };
    default:
      return { text: 'default', color: 'gray' };
  }
}

export function Setup({ onBack }: { onBack: () => void }) {
  const setup = useSetup();
  const { settings, savedSettings, defaultModel, changes, screen, setScreen, notice, busy } = setup;
  const [list, setList] = useState(false);
  const { columns, rows } = useTerminalSize();
  const reader = useIsScreenReaderEnabled();
  const canDiagram = !reader && columns >= 78 && rows >= 24;
  const diagram = canDiagram && !list && screen === 'summary' && !busy;
  useInput((input, key) => {
    if (screen !== 'summary' || busy || key.ctrl || key.meta) return;
    if (input === 'v' && canDiagram) setList(!list);
    if (input === 's') setScreen('confirm');
    if (input === 'c') setScreen('council');
    if (input === 'd' && diagram) {
      setup.setLastMenuId('harness');
      setList(true);
    }
  });
  const editing = setup.steps.find((step) => step.id === setup.editingStep);
  const spinnerFrame = useFrame(SPINNER_FRAMES.length, 100, busy);
  const spinner = SPINNER_FRAMES[spinnerFrame];
  const parallel = normalizedMaxParallel(settings);
  const savedParallel = normalizedMaxParallel(savedSettings);
  const defaultDisplay = `${settings.harness}:${settings.model || defaultModel || '(daemon default)'}`;
  const councilList = councilMembers(settings);
  const unusedCount = Math.max(0, councilList.length - codeFinderModelLimit);
  const councilAdd = setup.editingStep === 'council-add';
  const councilReplaceMatch = /^council-(\d+)$/.exec(setup.editingStep);
  const councilReplaceIndex = councilReplaceMatch ? Number(councilReplaceMatch[1]) : undefined;
  const pickerLabel = councilAdd
    ? 'Add council member'
    : councilReplaceIndex !== undefined
      ? `Council member #${councilReplaceIndex + 1}`
      : (editing?.label ?? 'Step');
  const pickerCurrentModel = councilAdd
    ? undefined
    : councilReplaceIndex !== undefined
      ? councilList[councilReplaceIndex]
      : editing?.model;
  const pickerCouncilIndex =
    councilReplaceIndex ??
    (setup.editingStep === 'code'
      ? 0
      : /^code-\d+$/.test(setup.editingStep)
        ? Number(setup.editingStep.slice(5)) - 1
        : undefined);
  const includePickerModel = (model: string) =>
    !model.includes('(') &&
    (!councilAdd || !councilList.includes(model)) &&
    (pickerCouncilIndex === undefined ||
      !councilList.some((member, i) => i !== pickerCouncilIndex && member === model));
  const configuredModels = uniqueEditableModels(setup.steps);
  const pickerSubtitle = councilAdd
    ? `CLI ${setup.pickerHarness} · appended to Code Finder council`
    : councilReplaceIndex !== undefined
      ? `CLI ${setup.pickerHarness} · slot #${councilReplaceIndex + 1} (${councilReplaceIndex < codeFinderModelLimit ? 'active' : 'unused'})`
      : `CLI ${setup.pickerHarness} · ${editing?.condition ?? ''}`;
  const councilSummary =
    councilList.length === 0
      ? 'default (1 model)'
      : unusedCount > 0
        ? `${Math.min(councilList.length, codeFinderModelLimit)} active, ${unusedCount} unused`
        : `${councilList.length} active`;
  const changeById = new Map(changes.map((change) => [change.id, change]));

  const stepDiffs = new Map(
    setup.steps.map((step) => [
      step.id,
      stepDraftDiff(savedSettings, settings, step.id, defaultModel),
    ]),
  );
  const summaryItems: MenuItem<string>[] = [
    ...setup.steps.map((step) => {
      const diff = stepDiffs.get(step.id);
      const origin = originBadge(step.origin);
      const shortLabel = step.id.startsWith('verifier-') ? 'Verifier' : step.label;
      return {
        label: shortLabel.padEnd(18),
        value: step.id,
        section: step.section,
        detail: step.model.padEnd(22),
        badge: diff ? `${origin.text} · edited` : origin.text,
        badgeColor: diff ? ('yellow' as const) : origin.color,
        hint: step.condition,
      };
    }),
    {
      label: 'Default CLI'.padEnd(18),
      value: 'harness',
      section: 'Defaults & concurrency',
      detail: settings.harness.padEnd(22),
      badge: changeById.has('harness') ? 'edited' : undefined,
      badgeColor: 'yellow',
      hint: 'Agent CLI used by steps without an explicit CLI prefix (claude, codex, or agy).',
    },
    {
      label: 'Default model'.padEnd(18),
      value: 'model',
      section: 'Defaults & concurrency',
      detail: (settings.model || defaultModel || '(daemon default)').padEnd(22),
      badge: changeById.has('model') ? 'edited' : undefined,
      badgeColor: 'yellow',
      hint: 'Model inherited by workflow steps that do not have a custom override.',
    },
    ...(settings.harness !== 'claude'
      ? [
          {
            label: 'Discover models'.padEnd(18),
            value: 'discover-default',
            section: 'Defaults & concurrency',
            detail: `query ${settings.harness} CLI`,
            hint: `Fetch available models from the ${settings.harness} CLI to pick a default model.`,
          },
        ]
      : []),
    {
      label: 'Effort'.padEnd(18),
      value: 'effort',
      section: 'Defaults & concurrency',
      detail: settings.effort.padEnd(22),
      badge: changeById.has('effort') ? 'edited' : undefined,
      badgeColor: 'yellow',
      hint: 'Reasoning effort level passed to review calls (low, medium, high, xhigh, max).',
    },
    {
      label: 'Parallel reviews'.padEnd(18),
      value: 'parallel',
      section: 'Defaults & concurrency',
      detail: `${parallel} ${parallel === '1' ? 'PR' : 'PRs'}`.padEnd(22),
      badge: changeById.has('parallel') ? 'edited' : undefined,
      badgeColor: 'yellow',
      hint: `MAX_PARALLEL (${maxParallelMin}–${maxParallelMax}): PRs reviewed concurrently per polling cycle.`,
    },
    {
      label: 'Code council'.padEnd(18),
      value: 'council',
      section: 'Defaults & concurrency',
      detail: councilSummary.padEnd(22),
      badge: changeById.has('council') ? 'edited' : unusedCount > 0 ? 'has unused' : undefined,
      badgeColor: 'yellow',
      hint: 'The first model reviews every PR. The second joins when the router detects risk.',
    },
    {
      label: 'Save settings…'.padEnd(18),
      value: 'confirm',
      section: 'Save & exit',
      detail: (changes.length > 0
        ? `${changes.length} unsaved ${changes.length === 1 ? 'change' : 'changes'}`
        : 'up to date'
      ).padEnd(22),
      badge: changes.length > 0 ? 'action needed' : undefined,
      badgeColor: 'green',
      hint: 'Review draft changes and write settings to .env via setup-model.sh.',
    },
    {
      label: 'Back'.padEnd(18),
      value: 'back',
      section: 'Save & exit',
      detail: changes.length > 0 ? 'keep draft & return' : 'return to home',
      hint:
        changes.length > 0
          ? 'Returns to home without writing .env; your draft is kept for next time.'
          : 'Returns to the home screen.',
    },
  ];

  const initialSummaryIndex = Math.max(
    0,
    summaryItems.findIndex((item) => item.value === setup.lastMenuId),
  );

  const renderSummaryFooter = (item: MenuItem<string>) => {
    const stepDiff = stepDiffs.get(item.value);
    const fieldDiff = changeById.get(item.value);
    const diffLine = stepDiff
      ? `Draft change: ${stepDiff.before} → ${stepDiff.after}`
      : fieldDiff
        ? `Draft change: ${fieldDiff.before} → ${fieldDiff.after}`
        : '';
    const canCycle =
      ['effort', 'parallel'].includes(item.value) ||
      setup.steps.some((step) => step.id === item.value && step.editable);
    const actionLabel =
      item.value === 'confirm'
        ? 'Enter review & save'
        : item.value === 'back'
          ? 'Enter return home'
          : item.value === 'discover-default'
            ? 'Enter discover models'
            : canCycle
              ? '←→ cycle · Enter edit'
              : 'Enter edit';
    return (
      <Box
        flexDirection="column"
        borderStyle="single"
        borderColor="gray"
        paddingX={1}
        marginTop={1}
      >
        <Text wrap="truncate-end">
          <Text bold color="cyan">
            Selected:{' '}
          </Text>
          <Text bold>{item.label.trim()}</Text>
          {item.detail?.trim() ? ` · ${item.detail.trim()}` : ''}
          <Text dimColor> · {actionLabel}</Text>
        </Text>
        {diffLine && (
          <Text color="yellow" wrap="truncate-end">
            {diffLine}
          </Text>
        )}
        {item.hint && (
          <Text dimColor wrap="truncate-end">
            {item.hint}
          </Text>
        )}
      </Box>
    );
  };

  const statusTag =
    screen === 'done'
      ? 'Saved (.env)'
      : changes.length > 0
        ? `${changes.length} unsaved draft ${changes.length === 1 ? 'change' : 'changes'}`
        : 'Saved (.env)';

  return (
    <Box flexDirection="column">
      {diagram ? (
        <Box flexDirection="column">
          <Text bold color={changes.length ? 'yellow' : 'cyan'} wrap="truncate-end">
            Workflow & models · {statusTag}
          </Text>
          <Text dimColor wrap="truncate-end">
            Default {defaultDisplay} · Effort {settings.effort} · Parallel {parallel}
          </Text>
        </Box>
      ) : (
        <Panel
          title={`Workflow & models · ${statusTag}`}
          borderColor={changes.length > 0 && screen !== 'done' ? 'yellow' : 'gray'}
          titleColor={changes.length > 0 && screen !== 'done' ? 'yellow' : 'cyan'}
        >
          <Text wrap="truncate-end">
            <Text dimColor>Default </Text>
            <Text bold>{defaultDisplay}</Text>
            <Text dimColor> · Effort </Text>
            <Text bold>{settings.effort}</Text>
            <Text dimColor> · Parallel </Text>
            <Text bold>{parallel}</Text>
          </Text>
          <Text dimColor wrap="truncate-end">
            Pipeline: Risk Check → Router (rules · no model) → parallel Finders → parallel Verifiers
          </Text>
        </Panel>
      )}

      {!busy && notice && screen !== 'done' && (
        <Text color="yellow" wrap="truncate-end">
          {notice}
        </Text>
      )}
      {setup.overrides.length > 0 && (
        <Text color="yellow" wrap="truncate-end">
          Exported {setup.overrides.join(', ')} override .env. Unset them to use saved settings.
        </Text>
      )}

      {busy && setup.busyOperation && (
        <Box marginY={1}>
          <Panel
            title={
              setup.busyOperation.kind === 'saving'
                ? `${spinner} ${
                    setup.busyOperation.probe
                      ? 'Testing models & saving to .env…'
                      : 'Validating & saving settings to .env…'
                  } (${setup.busyElapsed}s)`
                : `${spinner} Discovering models for ${setup.busyOperation.harness}… (${setup.busyElapsed}s)`
            }
            borderColor="yellow"
            titleColor="yellow"
          >
            {setup.busyOperation.kind === 'saving' ? (
              setup.busyOperation.probe ? (
                <>
                  <Text>
                    Sending “Reply with OK” (no repository code) to verify each model before writing
                    .env:
                  </Text>
                  {setup.busyOperation.models.map((model) => (
                    <Text key={model} color="cyan" wrap="truncate-end">
                      {'  '}· {model}
                    </Text>
                  ))}
                  <Text dimColor>
                    This can take several seconds per model. Please wait, or press Esc to cancel
                    (your draft is kept).
                  </Text>
                </>
              ) : (
                <>
                  <Text>Writing settings to .env via bin/setup-model.sh without test calls…</Text>
                  <Text dimColor>Press Esc to cancel (your draft is kept).</Text>
                </>
              )
            ) : (
              <>
                <Text>Querying the {setup.busyOperation.harness} CLI for supported models…</Text>
                <Text dimColor>Press Esc to cancel.</Text>
              </>
            )}
          </Panel>
        </Box>
      )}

      {diagram && <ModelDiagram setup={setup} stepDiffs={stepDiffs} columns={columns} />}
      {!diagram && !busy && screen === 'summary' && (
        <Menu
          initial={initialSummaryIndex}
          onHighlight={setup.setLastMenuId}
          reservedRows={18}
          renderFooter={renderSummaryFooter}
          onCycle={setup.cycleSummaryItem}
          onSelect={(value) => {
            setup.setLastMenuId(value);
            if (value === 'back') onBack();
            else if (value === 'model') setup.editDefault();
            else if (value === 'discover-default') void setup.discoverDefault();
            else if (['harness', 'effort', 'parallel', 'council', 'confirm'].includes(value))
              setScreen(value as 'harness' | 'effort' | 'parallel' | 'council' | 'confirm');
            else setup.pickStep(value);
          }}
          items={summaryItems}
        />
      )}

      {!busy && screen === 'picker' && (
        <>
          <Box marginTop={1} flexDirection="column">
            <Text bold color="cyan">
              {councilAdd
                ? 'Add model to Code Finder council'
                : `Editing ${pickerLabel} · current: ${pickerCurrentModel}`}
            </Text>
            <Text dimColor>{pickerSubtitle}</Text>
            {setup.catalogLoading && <Text dimColor>Discovering CLI models…</Text>}
          </Box>
          <Menu
            onSelect={(value) => {
              if (value === 'inherit') setup.chooseModel('');
              else if (value === 'cli') setScreen('stepHarness');
              else if (value === 'custom') setScreen('stepModel');
              else if (value === 'discover') void setup.discover();
              else setup.chooseModel(value);
            }}
            items={[
              ...(!councilAdd
                ? [
                    {
                      label:
                        councilReplaceIndex !== undefined ||
                        (settings.council && setup.editingStep.startsWith('code'))
                          ? 'Remove this council member'
                          : 'Use workflow default',
                      value: 'inherit',
                      current: councilReplaceIndex === undefined && editing?.origin === 'default',
                    },
                  ]
                : []),
              ...configuredModels.filter(includePickerModel).map((model) => ({
                label: model,
                value: model,
                current: pickerCurrentModel === model,
              })),
              { label: 'Choose CLI', value: 'cli', detail: `currently ${setup.pickerHarness}` },
              ...(setup.pickerHarness !== 'claude'
                ? [{ label: 'Discover available models', value: 'discover' }]
                : []),
              { label: 'Enter model name…', value: 'custom' },
              ...setup.catalogModels
                .filter(
                  (model) =>
                    !configuredModels.includes(model.value) && includePickerModel(model.value),
                )
                .map((model) => ({
                  ...catalogMenuItem(model),
                  section: 'CLI models',
                  current: pickerCurrentModel === model.value,
                })),
            ]}
          />
        </>
      )}

      {!busy && screen === 'stepHarness' && (
        <>
          <Box marginTop={1}>
            <Text bold color="cyan">
              CLI for {pickerLabel} · current: {setup.pickerHarness}
            </Text>
          </Box>
          <Menu
            items={harnesses.map((value) => ({
              label: value,
              value,
              current: value === setup.pickerHarness,
            }))}
            initial={Math.max(0, harnesses.indexOf(setup.pickerHarness))}
            onSelect={setup.selectPickerHarness}
          />
        </>
      )}

      {!busy && screen === 'stepModel' && (
        <Field
          label={
            councilAdd
              ? `Add council member · model for ${setup.pickerHarness}`
              : `${pickerLabel} · model for ${setup.pickerHarness} (empty resets override)`
          }
          value=""
          onSubmit={setup.submitStepModel}
        />
      )}

      {!busy && screen === 'harness' && (
        <>
          <Box marginTop={1}>
            <Text bold color="cyan">
              Editing Default CLI · current: {settings.harness}
            </Text>
          </Box>
          <Menu
            items={harnesses.map((value) => ({
              label: value,
              value,
              current: value === settings.harness,
            }))}
            initial={Math.max(
              0,
              harnesses.findIndex((value) => value === settings.harness),
            )}
            onSelect={setup.selectHarness}
          />
        </>
      )}

      {!busy && screen === 'effort' && (
        <>
          <Box marginTop={1}>
            <Text bold color="cyan">
              Editing Effort · current: {settings.effort}
            </Text>
          </Box>
          <Menu
            items={efforts.map((value) => ({
              label: value,
              value,
              current: value === settings.effort,
            }))}
            initial={Math.max(
              0,
              efforts.findIndex((value) => value === settings.effort),
            )}
            onSelect={setup.selectEffort}
          />
        </>
      )}

      {!busy && screen === 'parallel' && (
        <>
          <Box marginTop={1} flexDirection="column">
            <Text bold color="cyan">
              Editing Parallel reviews (MAX_PARALLEL) · current: {parallel}{' '}
              {parallel === '1' ? 'PR' : 'PRs'}
            </Text>
            <Text dimColor>
              Concurrent PR reviews per polling cycle ({maxParallelMin}–{maxParallelMax}; saved
              value: {savedParallel}).
            </Text>
          </Box>
          <Menu
            items={[
              ...maxParallelPresets.map((value) => ({
                label: `${value} ${value === '1' ? 'PR at a time' : 'PRs in parallel'}`,
                value,
                current: value === parallel,
              })),
              {
                label: `Enter custom number (${maxParallelMin}–${maxParallelMax})…`,
                value: 'custom',
                current: !maxParallelPresets.some((preset) => preset === parallel),
                detail: !maxParallelPresets.some((preset) => preset === parallel)
                  ? `currently ${parallel}`
                  : undefined,
              },
            ]}
            initial={Math.max(
              0,
              maxParallelPresets.findIndex((value) => value === parallel),
            )}
            onSelect={(value) =>
              value === 'custom' ? setScreen('parallelCustom') : setup.selectMaxParallel(value)
            }
          />
        </>
      )}

      {!busy && screen === 'parallelCustom' && (
        <Field
          label={`Parallel reviews (integer ${maxParallelMin}–${maxParallelMax})`}
          value={parallel}
          onSubmit={setup.selectMaxParallel}
        />
      )}

      {!busy && screen === 'model' && (
        <Field
          label={`Default model name for ${settings.harness}`}
          value={settings.model}
          onSubmit={(value) => setup.update('model', value)}
        />
      )}

      {!busy && screen === 'council' && (
        <>
          <Box marginTop={1} flexDirection="column">
            <Text bold color="cyan">
              Code Finder council · {councilSummary}
            </Text>
            <Text dimColor>
              {councilList.length === 0
                ? `Using workflow default (${defaultDisplay}). Add models to run up to ${codeFinderModelLimit} Code Finders in parallel.`
                : `Runs up to ${codeFinderModelLimit} Code Finder models in parallel in this order; entries after #${codeFinderModelLimit} are unused.`}
            </Text>
          </Box>
          <Menu
            items={[
              ...councilList.map((model, index) => ({
                label: `#${index + 1}`.padEnd(4),
                value: `member:${index}`,
                section: 'Council members (select to change, reorder, or remove)',
                detail: model.padEnd(24),
                badge: index < codeFinderModelLimit ? 'active' : 'unused',
                badgeColor: (index < codeFinderModelLimit ? 'cyan' : 'yellow') as BadgeColor,
              })),
              {
                label: '+ Add model to council…',
                value: 'add',
                section: 'Actions',
              },
              ...(unusedCount > 0
                ? [
                    {
                      label: `Remove unused entries (${unusedCount})`,
                      value: 'trim',
                      section: 'Actions',
                      badge: 'cleanup',
                      badgeColor: 'yellow' as BadgeColor,
                    },
                  ]
                : []),
              ...(councilList.length > 0
                ? [
                    {
                      label: 'Use workflow default (single model)',
                      value: 'clear',
                      section: 'Actions',
                    },
                  ]
                : []),
              { label: 'Done (back to summary)', value: 'done', section: 'Actions' },
            ]}
            initial={
              setup.councilIndex !== undefined && setup.councilIndex < councilList.length
                ? setup.councilIndex
                : 0
            }
            onCycle={(value, delta) => {
              if (value.startsWith('member:'))
                setup.cycleCouncilSlot(Number(value.slice(7)), delta);
            }}
            onSelect={(value) => {
              if (value.startsWith('member:')) setup.openCouncilItem(Number(value.slice(7)));
              else if (value === 'add') setup.startAddCouncilMember();
              else if (value === 'trim') setup.trimUnusedCouncil();
              else if (value === 'clear') setup.clearCouncil();
              else {
                setup.setLastMenuId('council');
                setScreen('summary');
              }
            }}
          />
        </>
      )}

      {!busy &&
        screen === 'councilItem' &&
        setup.councilIndex !== undefined &&
        councilList[setup.councilIndex] && (
          <>
            <Box marginTop={1} flexDirection="column">
              <Text bold color="cyan">
                Council member #{setup.councilIndex + 1} · {councilList[setup.councilIndex]}
              </Text>
              <Text dimColor>
                {setup.councilIndex < codeFinderModelLimit
                  ? 'Active Code Finder slot (runs in parallel).'
                  : `Unused slot (only the first ${codeFinderModelLimit} entries run). Move up to activate or remove.`}
              </Text>
            </Box>
            <Menu
              items={[
                { label: 'Change model…', value: 'replace' },
                ...(setup.councilIndex > 0
                  ? [{ label: `Move up (to #${setup.councilIndex})`, value: 'up' }]
                  : []),
                ...(setup.councilIndex < councilList.length - 1
                  ? [{ label: `Move down (to #${setup.councilIndex + 2})`, value: 'down' }]
                  : []),
                {
                  label: 'Remove from council',
                  value: 'remove',
                  badge: 'remove',
                  badgeColor: 'yellow' as BadgeColor,
                },
                { label: 'Back to council', value: 'back' },
              ]}
              onSelect={(value) => {
                const index = setup.councilIndex;
                if (index === undefined) return;
                if (value === 'replace') setup.startReplaceCouncilMember(index);
                else if (value === 'up') setup.moveCouncil(index, -1);
                else if (value === 'down') setup.moveCouncil(index, 1);
                else if (value === 'remove') setup.removeCouncil(index);
                else setScreen('council');
              }}
            />
          </>
        )}

      {!busy && screen === 'models' && (
        <>
          <Box marginTop={1}>
            <Text bold color="cyan">
              Choose discovered model
              {setup.editingStep ? ` for ${pickerLabel}` : ' (default)'}
            </Text>
          </Box>
          <Menu
            items={setup.models.map((item) => ({
              ...catalogMenuItem(item),
              current: setup.editingStep
                ? pickerCurrentModel === `${setup.pickerHarness}:${item.value}` ||
                  pickerCurrentModel === item.value
                : settings.model === item.value,
            }))}
            onSelect={setup.selectCatalogModel}
          />
        </>
      )}

      {!busy && screen === 'confirm' && (
        <>
          <Box marginTop={1}>
            <Panel
              title={
                changes.length > 0
                  ? `Review ${changes.length} pending ${changes.length === 1 ? 'change' : 'changes'} to .env`
                  : 'Save current settings to .env'
              }
              borderColor={changes.length > 0 ? 'yellow' : 'gray'}
              titleColor={changes.length > 0 ? 'yellow' : 'cyan'}
            >
              {changes.length > 0 ? (
                changes.map((change) => (
                  <Text key={change.id} wrap="truncate-end">
                    <Text bold>{change.label}: </Text>
                    <Text dimColor>{change.before}</Text>
                    <Text color="yellow"> → </Text>
                    <Text bold color="cyan">
                      {change.after}
                    </Text>
                  </Text>
                ))
              ) : (
                <Text dimColor>No draft differences from saved .env.</Text>
              )}
              <Text dimColor>
                Test calls send only “Reply with OK” (no repo code) to:{' '}
                {configuredModels.join(', ')}
              </Text>
              <Text dimColor>
                Claude: claude.ai/settings/data-privacy-controls · Codex: ChatGPT Data controls ·
                Antigravity: Google terms & data settings
              </Text>
            </Panel>
          </Box>
          <Menu
            items={[
              {
                label: 'Save without test calls',
                value: 'skip',
                hint: 'Validates and writes .env immediately.',
              },
              {
                label: 'Send test calls, then save',
                value: 'probe',
                hint: 'Verifies each model with "Reply with OK" before writing .env.',
              },
              { label: 'Back to settings', value: 'back' },
            ]}
            onSelect={(value) =>
              value === 'back' ? setScreen('summary') : void setup.save(value === 'probe')
            }
          />
        </>
      )}

      {!busy && screen === 'done' && (
        <>
          <Box marginTop={1}>
            <Panel title="✓ Settings saved to .env" borderColor="green" titleColor="green">
              <Text>
                Default {defaultDisplay} · Effort {settings.effort} · Parallel {parallel}{' '}
                {parallel === '1' ? 'PR' : 'PRs'} · Council {councilSummary}
              </Text>
              <Text dimColor>
                New reviews use these settings; active calls keep their original model.
              </Text>
            </Panel>
          </Box>
          <Menu
            items={[
              { label: 'Back to home', value: 'back' },
              { label: 'Edit more settings', value: 'more' },
            ]}
            onSelect={(value) => (value === 'back' ? onBack() : setup.editMore())}
          />
        </>
      )}

      <SetupNavigation setup={setup} onBack={onBack} diagram={diagram} canDiagram={canDiagram} />
    </Box>
  );
}
