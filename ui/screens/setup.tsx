import React from 'react';
import { Box, Text, useInput } from 'ink';
import { Field, Menu, Panel } from '../components/primitives.js';
import { useSetup } from '../core/use-setup.js';

export function Setup({ onBack }: { onBack: () => void }) {
  const {
    settings,
    setSettings,
    screen,
    setScreen,
    notice,
    setNotice,
    models,
    busy,
    update,
    discover,
    save,
    overrides,
    cancel,
  } = useSetup();
  useInput((input, key) => {
    if (key.escape) {
      if (busy) cancel();
      else if (screen !== 'summary') setScreen('summary');
      else onBack();
    }
  });
  return (
    <Box flexDirection="column">
      <Panel title="Setup prompts">
        <Text>CLI {settings.harness}</Text>
        <Text>
          Model{' '}
          {settings.model || (settings.harness === 'claude' ? '(Claude default)' : '(required)')}
        </Text>
        <Text>Effort {settings.effort || '(daemon default)'}</Text>
        <Text>Council {settings.council || '(use only the review model)'}</Text>
      </Panel>
      <Text color={screen === 'done' ? 'green' : 'yellow'}>{notice}</Text>
      {overrides.length > 0 && (
        <Text color="yellow">
          Exported {overrides.join(', ')} override .env. Unset them before starting reviews to use
          your saved settings.
        </Text>
      )}
      {!busy && screen === 'summary' && (
        <Menu
          onSelect={(value) => {
            setNotice('Changes stay in a draft until you save.');
            if (value === 'back') onBack();
            else if (value === 'discover') void discover();
            else setScreen(value);
          }}
          items={[
            { label: 'Change CLI', value: 'harness' },
            { label: 'Change model', value: 'model' },
            ...(settings.harness !== 'claude'
              ? [{ label: 'Discover available models', value: 'discover' }]
              : []),
            { label: 'Change effort', value: 'effort' },
            { label: 'Change Code Finder council', value: 'council' },
            { label: 'Save settings…', value: 'confirm' },
            { label: 'Back · keep draft', value: 'back' },
          ]}
        />
      )}
      {!busy && screen === 'harness' && (
        <Menu
          items={['claude', 'codex', 'agy'].map((value) => ({ label: value, value }))}
          initial={['claude', 'codex', 'agy'].indexOf(settings.harness)}
          onSelect={(value) => {
            setSettings((s) => ({
              ...s,
              harness: value,
              model: value === s.harness ? s.model : '',
            }));
            setScreen('summary');
          }}
        />
      )}
      {!busy && screen === 'effort' && (
        <Menu
          items={['low', 'medium', 'high', 'xhigh', 'max'].map((value) => ({
            label: value,
            value,
          }))}
          initial={['low', 'medium', 'high', 'xhigh', 'max'].indexOf(settings.effort)}
          onSelect={(value) => update('effort', value)}
        />
      )}
      {!busy && screen === 'model' && (
        <Field
          label={`Model name · ${settings.harness === 'claude' ? 'empty uses Claude default' : 'required for this CLI'}`}
          value={settings.model}
          onSubmit={(value) => update('model', value)}
        />
      )}
      {!busy && screen === 'council' && (
        <Field
          label="Comma-separated model or harness:model entries · empty uses only review model"
          value={settings.council}
          onSubmit={(value) => update('council', value)}
        />
      )}
      {!busy && screen === 'models' && (
        <Menu items={models} onSelect={(value) => update('model', value)} />
      )}
      {!busy && screen === 'confirm' && (
        <>
          <Text>Optional test calls send only “Reply with OK”, without repository code, to:</Text>
          <Text>
            {settings.harness}:
            {settings.model || (settings.harness === 'claude' ? '(default model)' : '(required)')}
            {settings.council ? `, ${settings.council}` : ''}
          </Text>
          <Text dimColor>
            Claude Code consumer training depends on claude.ai/settings/data-privacy-controls.
          </Text>
          <Text dimColor>
            Codex personal plans may train by default: check ChatGPT Data controls and Codex
            “Include environments”.
          </Text>
          <Text dimColor>
            Antigravity records service interactions; check Google’s terms and your data settings.
          </Text>
          <Menu
            items={[
              { label: 'Save without test calls', value: 'skip' },
              { label: 'Send test calls, then save', value: 'probe' },
              { label: 'Back', value: 'back' },
            ]}
            onSelect={(value) =>
              value === 'back' ? setScreen('summary') : void save(value === 'probe')
            }
          />
        </>
      )}
      {screen === 'done' && (
        <Menu items={[{ label: 'Back to home', value: 'back' }]} onSelect={onBack} />
      )}
      <Text dimColor>
        {busy ? 'Esc cancels the operation' : '↑↓ choose · Enter continue · Esc back · Ctrl+C quit'}
      </Text>
    </Box>
  );
}
