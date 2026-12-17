import { useEffect, useRef, useState } from 'react';
import { capture } from '../services/backend.js';
import {
  clearDraft,
  environmentOverrides,
  readDraft,
  readConfiguration,
  writeDraft,
} from '../services/settings.js';
import { clean } from '../domain/review.js';
import {
  changeHarness,
  isHarness,
  saveArguments,
  type Effort,
  type Harness,
  type Settings,
} from '../domain/setup.js';

type SetupScreen =
  'summary' | 'harness' | 'effort' | 'model' | 'council' | 'models' | 'confirm' | 'saving' | 'done';

export function useSetup() {
  const [configuration] = useState(() => {
    try {
      return { ...readConfiguration(), error: '' };
    } catch (error) {
      return {
        settings: { harness: 'claude', model: '', effort: 'high', council: '' },
        defaultModel: '',
        error: clean((error as Error).message),
      };
    }
  });
  const [draft] = useState(readDraft);
  const [settings, setSettings] = useState<Settings>(draft ?? configuration.settings);
  const [screen, setScreen] = useState<SetupScreen>('summary');
  const [notice, setNotice] = useState(
    configuration.error ||
      (!isHarness(configuration.settings.harness)
        ? 'The saved CLI is invalid. Choose a supported CLI to repair it.'
        : '') ||
      (draft
        ? 'Resumed saved setup prompts. Nothing has been written to .env.'
        : 'Changes stay in a draft until you save.'),
  );
  const [models, setModels] = useState<{ label: string; value: string; hint?: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const operation = useRef<AbortController | undefined>(undefined);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (!saved)
      try {
        if (
          Object.keys(settings).some(
            (key) =>
              settings[key as keyof Settings] !== configuration.settings[key as keyof Settings],
          )
        )
          writeDraft(settings);
        else clearDraft();
      } catch {
        setNotice('Could not save the draft; keep this terminal open until you save.');
      }
  }, [settings, saved, configuration.settings]);
  useEffect(() => () => operation.current?.abort(), []);
  const selectHarness = (harness: Harness) => {
    setSettings((s) => changeHarness(s, harness));
    setScreen('summary');
  };
  const selectEffort = (effort: Effort) => {
    setSettings((s) => ({ ...s, effort }));
    setScreen('summary');
  };
  const update = (field: 'model' | 'council', value: string) => {
    setSettings((s) => ({ ...s, [field]: value }));
    setScreen('summary');
  };
  const begin = () => {
    const controller = new AbortController();
    operation.current = controller;
    setBusy(true);
    return controller;
  };
  const end = () => {
    operation.current = undefined;
    setBusy(false);
  };
  const discover = async () => {
    const controller = begin();
    setNotice('Asking the selected CLI for its model list…');
    const result = await capture(
      'bin/setup-model.sh',
      ['--list-models', '--harness', settings.harness],
      controller.signal,
    );
    end();
    if (result.code !== 0) {
      setNotice(clean(result.output) || 'Could not list models. Enter a model name instead.');
      setScreen('model');
      return;
    }
    const options = result.output
      .trim()
      .split('\n')
      .map((line) => line.split('\t'))
      .filter(([name]) => /^[\w][\w./:-]*$/.test(name))
      .map(([name, efforts]) => ({ label: name, value: name, hint: efforts }));
    setModels(options);
    setScreen(options.length ? 'models' : 'model');
    setNotice('Choose a model, or Esc to go back.');
  };
  const save = async (probe: boolean) => {
    let args: string[];
    try {
      if (configuration.error) throw new Error(configuration.error);
      args = saveArguments(
        {
          ...settings,
          model:
            settings.harness === 'claude' && !settings.model
              ? configuration.defaultModel
              : settings.model,
        },
        probe,
      );
    } catch (error) {
      setNotice((error as Error).message);
      setScreen('summary');
      return;
    }
    const controller = begin();
    setScreen('saving');
    setNotice(
      probe ? 'Checking the models before saving…' : 'Validating and saving without test calls…',
    );
    const result = await capture('bin/setup-model.sh', args, controller.signal);
    end();
    if (result.code === 0) {
      setSaved(true);
      clearDraft();
      setNotice('Saved to .env. Restart a running daemon to apply these settings.');
      setScreen('done');
    } else {
      setNotice(clean(result.output) || `Setup exited ${result.code}. Your draft is kept.`);
      setScreen('summary');
    }
  };
  return {
    settings,
    screen,
    setScreen,
    notice,
    setNotice,
    models,
    busy,
    selectHarness,
    selectEffort,
    update,
    discover,
    save,
    overrides: environmentOverrides(),
    cancel: () => {
      operation.current?.abort();
      setNotice('Stopping…');
    },
  };
}
