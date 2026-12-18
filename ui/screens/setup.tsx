import { Box, Text, useInput } from 'ink';
import { Field, Menu, Panel } from '../components/primitives.js';
import { useSetup } from '../core/use-setup.js';
import { efforts, harnesses } from '../domain/setup.js';

export function Setup({ onBack }: { onBack: () => void }) {
  const setup = useSetup();
  const { settings, screen, setScreen, notice, busy } = setup;
  const editing = setup.steps.find((step) => step.id === setup.editingStep);
  useInput((input, key) => {
    if (key.escape) {
      if (busy) setup.cancel();
      else if (['stepHarness', 'stepModel', 'models'].includes(screen) && editing)
        setScreen('picker');
      else if (screen !== 'summary') setScreen('summary');
      else onBack();
    }
  });
  return (
    <Box flexDirection="column">
      <Panel title="Review models · Enter edits the selected model">
        <Text>
          Default {settings.harness}:{settings.model || '(daemon default)'} · effort{' '}
          {settings.effort}
        </Text>
        <Text dimColor wrap="truncate-end">
          Run order: Risk Check → Router → parallel Finders → Verifiers
        </Text>
        <Text dimColor wrap="truncate-end">
          Router · rules · no model · not editable
        </Text>
        <Text dimColor wrap="truncate-end">
          Code Finder council: first 1–2 models run; extra entries are unused.
        </Text>
      </Panel>
      <Text color={screen === 'done' ? 'green' : 'yellow'} wrap="truncate-end">
        {notice}
      </Text>
      {setup.overrides.length > 0 && (
        <Text color="yellow" wrap="truncate-end">
          Exported {setup.overrides.join(', ')} override .env. Unset them to use saved settings.
        </Text>
      )}
      {!busy && screen === 'summary' && (
        <Menu
          initial={Math.max(
            0,
            setup.steps.findIndex((step) => step.id === setup.editingStep),
          )}
          onSelect={(value) => {
            if (value === 'back') onBack();
            else if (value === 'model') setup.editDefault();
            else if (value === 'discover-default') void setup.discoverDefault();
            else if (['harness', 'effort', 'council', 'confirm'].includes(value))
              setScreen(value as 'harness' | 'effort' | 'council' | 'confirm');
            else setup.pickStep(value);
          }}
          items={[
            ...setup.steps.map((step) => ({
              label: `${(step.id.startsWith('verifier-') ? 'Verifier' : step.label).padEnd(19)} ${step.model}`,
              value: step.id,
              section: step.section,
              hint: step.condition,
            })),
            { label: 'Change default CLI', value: 'harness', section: 'Defaults and save' },
            { label: 'Change default model', value: 'model', section: 'Defaults and save' },
            ...(settings.harness !== 'claude'
              ? [
                  {
                    label: 'Discover default models',
                    value: 'discover-default',
                    section: 'Defaults and save',
                  },
                ]
              : []),
            { label: 'Change effort', value: 'effort', section: 'Defaults and save' },
            {
              label: 'Add/remove Code Finder council members',
              value: 'council',
              section: 'Defaults and save',
              hint: 'Ordered list: first model for tidying, first two for behavior changes or mixed PRs.',
            },
            { label: 'Save settings…', value: 'confirm', section: 'Defaults and save' },
            { label: 'Back · keep draft', value: 'back', section: 'Defaults and save' },
          ]}
        />
      )}
      {!busy && screen === 'picker' && (
        <>
          <Text bold>
            {editing?.label} · {editing?.model}
          </Text>
          <Text dimColor>
            CLI {setup.pickerHarness} · {editing?.condition}
          </Text>
          <Menu
            onSelect={(value) => {
              if (value === 'inherit') setup.chooseModel('');
              else if (value === 'cli') setScreen('stepHarness');
              else if (value === 'custom') setScreen('stepModel');
              else if (value === 'discover') void setup.discover();
              else setup.chooseModel(value);
            }}
            items={[
              {
                label:
                  settings.council && setup.editingStep.startsWith('code')
                    ? 'Remove this council member'
                    : 'Use workflow default',
                value: 'inherit',
              },
              ...[...new Set(setup.steps.filter((step) => step.editable).map((step) => step.model))]
                .filter((model) => !model.includes('('))
                .map((model) => ({ label: model, value: model })),
              { label: 'Choose CLI', value: 'cli' },
              ...(setup.pickerHarness !== 'claude'
                ? [{ label: 'Discover available models', value: 'discover' }]
                : []),
              { label: 'Enter model name…', value: 'custom' },
            ]}
          />
        </>
      )}
      {!busy && screen === 'stepHarness' && (
        <Menu
          items={harnesses.map((value) => ({ label: value, value }))}
          initial={harnesses.indexOf(setup.pickerHarness)}
          onSelect={setup.selectPickerHarness}
        />
      )}
      {!busy && screen === 'stepModel' && (
        <Field
          label={`${editing?.label} · model for ${setup.pickerHarness} (empty resets override)`}
          value=""
          onSubmit={setup.submitStepModel}
        />
      )}
      {!busy && screen === 'harness' && (
        <Menu
          items={harnesses.map((value) => ({ label: value, value }))}
          initial={harnesses.findIndex((value) => value === settings.harness)}
          onSelect={setup.selectHarness}
        />
      )}
      {!busy && screen === 'effort' && (
        <Menu
          items={efforts.map((value) => ({ label: value, value }))}
          initial={efforts.findIndex((value) => value === settings.effort)}
          onSelect={setup.selectEffort}
        />
      )}
      {!busy && screen === 'model' && (
        <Field
          label="Default model name"
          value={settings.model}
          onSubmit={(value) => setup.update('model', value)}
        />
      )}
      {!busy && screen === 'council' && (
        <Field
          label="Ordered model or harness:model entries, comma-separated · empty uses default"
          value={settings.council}
          onSubmit={(value) => setup.update('council', value)}
        />
      )}
      {!busy && screen === 'models' && (
        <Menu items={setup.models} onSelect={setup.selectCatalogModel} />
      )}
      {!busy && screen === 'confirm' && (
        <>
          <Text>Save every workflow model to .env through setup-model.sh.</Text>
          <Text>Optional test calls send only “Reply with OK”, without repository code, to:</Text>
          <Text wrap="truncate-end">
            {[
              ...new Set(setup.steps.filter((step) => step.editable).map((step) => step.model)),
            ].join(', ')}
          </Text>
          <Text dimColor>
            Claude: claude.ai/settings/data-privacy-controls. Codex: ChatGPT Data controls.
          </Text>
          <Text dimColor>
            Antigravity records service interactions; check Google’s terms and data settings.
          </Text>
          <Menu
            items={[
              { label: 'Save without test calls', value: 'skip' },
              { label: 'Send test calls, then save', value: 'probe' },
              { label: 'Back', value: 'back' },
            ]}
            onSelect={(value) =>
              value === 'back' ? setScreen('summary') : void setup.save(value === 'probe')
            }
          />
        </>
      )}
      {screen === 'done' && (
        <Menu items={[{ label: 'Back to home', value: 'back' }]} onSelect={onBack} />
      )}
      <Text dimColor>
        {busy ? 'Esc cancels the operation' : '↑↓ choose · Enter select · Esc back · Ctrl+C quit'}
      </Text>
    </Box>
  );
}
