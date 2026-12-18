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
import { chooseStepModel, modelTarget, workflowModelSettings } from '../domain/workflow.js';
import {
  changeHarness,
  isHarness,
  saveArguments,
  type Effort,
  type Harness,
  type Settings,
  type ModelStep,
} from '../domain/setup.js';

type SetupScreen =
  | 'summary'
  | 'harness'
  | 'effort'
  | 'model'
  | 'council'
  | 'models'
  | 'confirm'
  | 'saving'
  | 'done'
  | 'picker'
  | 'stepHarness'
  | 'stepModel';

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
  const [draft] = useState(() => readDraft());
  const [settings, setSettings] = useState<Settings>(() =>
    draft
      ? {
          ...configuration.settings,
          ...draft,
          steps: { ...configuration.settings.steps, ...draft.steps },
        }
      : configuration.settings,
  );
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
  const [editingStep, setEditingStep] = useState('');
  const [pickerHarness, setPickerHarness] = useState<Harness>('claude');
  const [busy, setBusy] = useState(false);
  const operation = useRef<AbortController | undefined>(undefined);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (!saved)
      try {
        if (JSON.stringify(settings) !== JSON.stringify(configuration.settings))
          writeDraft({
            ...settings,
            steps: Object.fromEntries(
              Object.entries(settings.steps ?? {}).filter(
                ([step, model]) => model !== configuration.settings.steps?.[step as ModelStep],
              ),
            ),
          });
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
  const steps = workflowModelSettings(settings, configuration.defaultModel);
  const pickStep = (id: string) => {
    const step = steps.find((step) => step.id === id);
    if (!step?.editable) {
      setNotice('Router uses rules, not a model. Choose a Finder, Verifier, or Risk Check.');
      return;
    }
    setEditingStep(id);
    const harness = step.model.split(':')[0];
    setPickerHarness(isHarness(harness) ? harness : 'claude');
    setScreen('picker');
  };
  const chooseModel = (target: string) => {
    setSettings((settings) =>
      chooseStepModel(settings, editingStep, target, configuration.defaultModel),
    );
    setScreen('summary');
    setNotice('Model changed in the draft. Save settings to apply it.');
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
  const discover = async (step = editingStep) => {
    const harness = step ? pickerHarness : settings.harness;
    const controller = begin();
    setNotice('Asking the selected CLI for its model list…');
    const result = await capture(
      'bin/setup-model.sh',
      ['--list-models', '--harness', harness],
      controller.signal,
    );
    end();
    if (controller.signal.aborted) {
      setScreen('summary');
      return;
    }
    if (result.code !== 0) {
      setNotice(clean(result.output) || 'Could not list models. Enter a model name instead.');
      setScreen(step ? 'stepModel' : 'model');
      return;
    }
    const options = result.output
      .trim()
      .split('\n')
      .map((line) => line.split('\t'))
      .filter(([name]) => /^[\w][\w./:-]*$/.test(name))
      .map(([name, efforts]) => ({ label: name, value: name, hint: efforts }));
    setModels(options);
    setScreen(options.length ? 'models' : step ? 'stepModel' : 'model');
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
    if (controller.signal.aborted) {
      setScreen('summary');
      return;
    }
    if (result.code === 0) {
      setSaved(true);
      clearDraft();
      setNotice(
        'Saved to .env. New reviews use these settings; active calls keep their original model.',
      );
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
    steps,
    editingStep,
    pickerHarness,
    pickStep,
    chooseModel,
    selectPickerHarness: (harness: Harness) => {
      setPickerHarness(harness);
      setScreen('picker');
    },
    submitStepModel: (model: string) => chooseModel(model ? modelTarget(model, pickerHarness) : ''),
    selectCatalogModel: (model: string) =>
      editingStep ? chooseModel(modelTarget(model, pickerHarness)) : update('model', model),
    editDefault: () => {
      setEditingStep('');
      setScreen('model');
    },
    discover,
    discoverDefault: () => {
      setEditingStep('');
      return discover('');
    },
    save,
    overrides: environmentOverrides(),
    cancel: () => {
      operation.current?.abort();
      setNotice('Stopping…');
    },
  };
}
