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
  addCouncilMember,
  chooseStepModel,
  codeFinderIndex,
  councilMembers,
  cycleModelRing,
  cycleStepModel,
  draftChanges,
  modelTarget,
  moveCouncilMember,
  removeCouncilMember,
  replaceCouncilMember,
  stepEffort,
  trimUnusedCouncilMembers,
  uniqueEditableModels,
  workflowModelSettings,
  workflowModelName,
} from '../domain/workflow.js';
import {
  changeHarness,
  efforts,
  isHarness,
  isValidMaxParallel,
  maxParallelMax,
  maxParallelMin,
  maxParallelPresets,
  normalizedMaxParallel,
  parseMaxParallel,
  saveArguments,
  type CatalogModel,
  type Effort,
  type EffortStep,
  stepEffortKeys,
  type Harness,
  type Settings,
  type ModelStep,
} from '../domain/setup.js';
import { useModelCatalogs } from './use-model-catalogs.js';

export type SetupScreen =
  | 'summary'
  | 'harness'
  | 'effort'
  | 'stepEffort'
  | 'parallel'
  | 'parallelCustom'
  | 'model'
  | 'council'
  | 'councilItem'
  | 'models'
  | 'confirm'
  | 'saving'
  | 'done'
  | 'picker'
  | 'stepHarness'
  | 'stepModel';

export type BusyOperation =
  { kind: 'saving'; probe: boolean; models: string[] } | { kind: 'discover'; harness: string };

export type PickerTarget =
  | { kind: 'step'; id: string }
  | { kind: 'code-finder'; id: string; index: number }
  | { kind: 'add-council-member' }
  | { kind: 'replace-council-member'; index: number };

const noAlternative = 'No other model available. Press Enter to pick or enter a model.';
const waitingForCatalog =
  'Still discovering CLI models in the background. Press Enter to pick a model.';

function changedEfforts(settings: Settings, saved: Settings) {
  return Object.fromEntries(
    Object.entries(settings.stepEfforts ?? {}).filter(
      ([step, level]) => level !== (saved.stepEfforts?.[step as EffortStep] ?? ''),
    ),
  );
}

export function useSetup() {
  const [configuration] = useState(() => {
    try {
      return { ...readConfiguration(), error: '' };
    } catch (error) {
      return {
        settings: { harness: 'claude', model: '', effort: 'high', council: '', maxParallel: '1' },
        defaultModel: '',
        error: clean((error as Error).message),
      };
    }
  });
  const [savedSettings, setSavedSettings] = useState<Settings>(configuration.settings);
  const [draft] = useState(() => readDraft());
  const [settings, setSettings] = useState<Settings>(() =>
    draft
      ? {
          ...configuration.settings,
          ...draft,
          stepEfforts: { ...configuration.settings.stepEfforts, ...draft.stepEfforts },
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
        ? 'Resumed unsaved draft. Nothing has been written to .env yet.'
        : 'Changes stay in a draft until you save.'),
  );
  const [models, setModels] = useState<CatalogModel[]>([]);
  const [rememberedModels, setRememberedModels] = useState<string[]>([]);
  const [pickerTarget, setPickerTarget] = useState<PickerTarget>();
  const [councilIndex, setCouncilIndex] = useState<number | undefined>(undefined);
  const [lastMenuId, setLastMenuId] = useState('risk-check');
  const [pickerHarness, setPickerHarness] = useState<Harness>('claude');
  const [busyOperation, setBusyOperation] = useState<BusyOperation | undefined>(undefined);
  const [busyElapsed, setBusyElapsed] = useState(0);
  const operation = useRef<AbortController | undefined>(undefined);
  const [saved, setSaved] = useState(false);

  const busy = busyOperation !== undefined;
  const changes = draftChanges(savedSettings, settings, configuration.defaultModel);
  const steps = workflowModelSettings(settings, configuration.defaultModel);
  const probeTargets = [
    ...new Set([
      `${settings.harness}:${workflowModelName(settings, configuration.defaultModel)} [${settings.effort}]`,
      ...steps
        .filter((step) => step.origin !== 'unused')
        .map((step) => `${step.model} [${stepEffort(settings, step)}]`),
    ]),
  ];
  const catalogs = useModelCatalogs();

  useEffect(() => {
    if (!busyOperation) return;
    const startedAt = Date.now();
    const timer = setInterval(() => {
      setBusyElapsed(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
    }, 1000);
    return () => clearInterval(timer);
  }, [busyOperation]);

  useEffect(() => {
    if (!saved)
      try {
        if (JSON.stringify(settings) !== JSON.stringify(savedSettings)) {
          const { maxParallel, ...rest } = settings;
          const draftParallel =
            normalizedMaxParallel(settings) !== normalizedMaxParallel(savedSettings)
              ? { maxParallel }
              : {};
          writeDraft({
            ...rest,
            ...draftParallel,
            stepEfforts: changedEfforts(settings, savedSettings),
            steps: Object.fromEntries(
              Object.entries(settings.steps ?? {}).filter(
                ([step, model]) => model !== savedSettings.steps?.[step as ModelStep],
              ),
            ),
          });
        } else clearDraft();
      } catch {
        setNotice('Could not save the draft; keep this terminal open until you save.');
      }
  }, [settings, saved, savedSettings]);
  useEffect(() => () => operation.current?.abort(), []);

  const selectHarness = (harness: Harness) => {
    setSaved(false);
    setSettings((s) => changeHarness(s, harness));
    setLastMenuId('harness');
    setScreen('summary');
    setNotice(`Default CLI set to ${harness} in draft. Save settings to apply.`);
  };
  const editStepEffort = (id: string) => {
    if (!Object.hasOwn(stepEffortKeys, id)) return;
    setLastMenuId(id);
    setScreen('stepEffort');
  };
  const selectStepEffort = (level: string) => {
    const id = lastMenuId as EffortStep;
    setScreen('summary');
    if ((settings.stepEfforts?.[id] ?? '') === level) return;
    setSaved(false);
    setSettings((s) => ({ ...s, stepEfforts: { ...s.stepEfforts, [id]: level } }));
    setNotice('Effort changed in the draft. Save settings to apply it.');
  };
  const selectEffort = (effort: Effort) => {
    setSaved(false);
    setSettings((s) => ({ ...s, effort }));
    setLastMenuId('effort');
    setScreen('summary');
    setNotice(`Effort set to ${effort} in draft. Save settings to apply.`);
  };
  const selectMaxParallel = (value: string) => {
    const parsed = parseMaxParallel(value);
    if (!parsed) {
      setNotice(`Enter a whole number from ${maxParallelMin} to ${maxParallelMax}.`);
      return;
    }
    setSaved(false);
    setSettings((s) => ({ ...s, maxParallel: parsed }));
    setLastMenuId('parallel');
    setScreen('summary');
    setNotice(`Parallel reviews set to ${parsed} in draft. Save settings to apply.`);
  };
  const update = (field: 'model' | 'council', value: string) => {
    setSaved(false);
    setSettings((s) => ({ ...s, [field]: value }));
    setLastMenuId(field);
    setScreen('summary');
    setNotice(
      field === 'model'
        ? 'Default model updated in draft. Save settings to apply.'
        : 'Code Finder council updated in draft. Save settings to apply.',
    );
  };
  const pickStep = (id: string) => {
    const step = steps.find((step) => step.id === id);
    if (!step?.editable) {
      setNotice('Router uses rules, not a model. Choose a Finder, Verifier, or Risk Check.');
      return;
    }
    const index = codeFinderIndex(id);
    setPickerTarget(
      index === undefined ? { kind: 'step', id } : { kind: 'code-finder', id, index },
    );
    setLastMenuId(id);
    const harness = step.model.split(':')[0];
    setPickerHarness(isHarness(harness) ? harness : 'claude');
    setScreen('picker');
  };
  const chooseModel = (target: string) => {
    if (!pickerTarget) return;
    if (pickerTarget.kind === 'add-council-member') {
      setPickerTarget(undefined);
      setScreen('council');
      const trimmed = target.trim();
      if (!trimmed) {
        setNotice('No model added to Code Finder council.');
        return;
      }
      const normalized = modelTarget(trimmed, settings.harness);
      if (councilMembers(settings).includes(normalized)) {
        setNotice(
          `${normalized} is already in the Code Finder council (entries must be distinct).`,
        );
        return;
      }
      setSaved(false);
      setSettings((current) => addCouncilMember(current, normalized));
      setNotice(`Added ${normalized} to Code Finder council in draft. Save settings to apply.`);
      return;
    }
    if (pickerTarget.kind === 'replace-council-member') {
      const { index } = pickerTarget;
      setPickerTarget(undefined);
      setScreen('council');
      const trimmed = target.trim();
      if (trimmed) {
        const normalized = modelTarget(trimmed, settings.harness);
        if (councilMembers(settings).some((member, i) => i !== index && member === normalized)) {
          setNotice(`${normalized} is already in another council slot (entries must be distinct).`);
          return;
        }
      }
      setSaved(false);
      setSettings((current) => replaceCouncilMember(current, index, target));
      setNotice(
        trimmed
          ? `Council member #${index + 1} set to ${modelTarget(trimmed, settings.harness)} in draft. Save settings to apply.`
          : `Removed council member #${index + 1} in draft. Save settings to apply.`,
      );
      return;
    }
    if (target.trim() && pickerTarget.kind === 'code-finder') {
      const { index } = pickerTarget;
      const normalized = modelTarget(target.trim(), settings.harness);
      if (councilMembers(settings).some((member, i) => i !== index && member === normalized)) {
        setScreen('summary');
        setNotice(`${normalized} is already in another council slot (entries must be distinct).`);
        return;
      }
    }
    setSaved(false);
    setSettings((settings) =>
      chooseStepModel(settings, pickerTarget.id, target, configuration.defaultModel),
    );
    setScreen('summary');
    setNotice('Model changed in the draft. Save settings to apply it.');
  };
  const openCouncilItem = (index: number) => {
    setCouncilIndex(index);
    setLastMenuId('council');
    setScreen('councilItem');
  };
  const startAddCouncilMember = () => {
    setPickerTarget({ kind: 'add-council-member' });
    setLastMenuId('council');
    setPickerHarness(isHarness(settings.harness) ? settings.harness : 'claude');
    setScreen('picker');
  };
  const startReplaceCouncilMember = (index: number) => {
    const member = councilMembers(settings)[index] ?? '';
    const harness = member.split(':')[0];
    setPickerTarget({ kind: 'replace-council-member', index });
    setCouncilIndex(index);
    setLastMenuId('council');
    setPickerHarness(
      isHarness(harness) ? harness : isHarness(settings.harness) ? settings.harness : 'claude',
    );
    setScreen('picker');
  };
  const moveCouncil = (index: number, delta: -1 | 1) => {
    setSaved(false);
    setSettings((current) => moveCouncilMember(current, index, delta));
    setCouncilIndex(index + delta);
    setLastMenuId('council');
    setScreen('council');
    setNotice(`Moved council member to #${index + delta + 1} in draft. Save settings to apply.`);
  };
  const removeCouncil = (index: number) => {
    setSaved(false);
    setSettings((current) => removeCouncilMember(current, index));
    setCouncilIndex(undefined);
    setLastMenuId('council');
    setScreen('council');
    setNotice(`Removed council member #${index + 1} in draft. Save settings to apply.`);
  };
  const trimUnusedCouncil = () => {
    setSaved(false);
    setSettings((current) => trimUnusedCouncilMembers(current));
    setLastMenuId('council');
    setScreen('council');
    setNotice('Removed unused council entries in draft. Save settings to apply.');
  };
  const clearCouncil = () => {
    setSaved(false);
    setSettings((current) => ({ ...current, council: '' }));
    setCouncilIndex(undefined);
    setLastMenuId('council');
    setScreen('council');
    setNotice('Code Finder council cleared in draft (using workflow default). Save to apply.');
  };
  const rememberCurrentModels = () => {
    const active = uniqueEditableModels(steps).filter((model) => !model.includes('('));
    const merged = [...new Set([...rememberedModels, ...active])];
    if (merged.length !== rememberedModels.length) setRememberedModels(merged);
    return [...catalogs.models.map((model) => model.value), ...merged];
  };
  const cycleSummaryItem = (id: string, delta: -1 | 1) => {
    if (id === 'effort') {
      const idx = efforts.indexOf(settings.effort as Effort);
      const next = efforts[(idx === -1 ? 0 : idx + delta + efforts.length) % efforts.length];
      selectEffort(next);
      return;
    }
    if (id === 'parallel') {
      const current = normalizedMaxParallel(settings);
      const idx = maxParallelPresets.indexOf(current as (typeof maxParallelPresets)[number]);
      const next =
        maxParallelPresets[
          (idx === -1 ? 0 : idx + delta + maxParallelPresets.length) % maxParallelPresets.length
        ];
      selectMaxParallel(next);
      return;
    }
    const extraModels = rememberCurrentModels();
    const result = cycleStepModel(
      savedSettings,
      settings,
      id,
      delta,
      configuration.defaultModel,
      extraModels,
    );
    if (!result.changed) {
      if (steps.some((step) => step.id === id && step.editable)) {
        setNotice(catalogs.loading ? waitingForCatalog : noAlternative);
      }
      return;
    }
    setSaved(false);
    setSettings(result.settings);
    setLastMenuId(id);
    setNotice('Model cycled in draft. Save settings to apply.');
  };
  const cycleCouncilSlot = (index: number, delta: -1 | 1) => {
    const members = councilMembers(settings);
    const current = members[index];
    if (!current) return;
    const otherMembers = new Set(members.filter((_, i) => i !== index));
    const extraModels = rememberCurrentModels();
    const ring = cycleModelRing(
      savedSettings,
      settings,
      configuration.defaultModel,
      extraModels,
    ).filter((model) => !otherMembers.has(model));
    if (ring.length < 2) {
      setNotice(catalogs.loading ? waitingForCatalog : noAlternative);
      return;
    }
    const idx = ring.indexOf(current);
    const next = ring[(idx === -1 ? 0 : idx + delta + ring.length) % ring.length];
    setSaved(false);
    setSettings((s) => replaceCouncilMember(s, index, next));
    setCouncilIndex(index);
    setNotice(`Council member #${index + 1} set to ${next} in draft. Save settings to apply.`);
  };
  const begin = (op: BusyOperation, controller = new AbortController()) => {
    operation.current = controller;
    setBusyElapsed(0);
    setBusyOperation(op);
    return controller;
  };
  const end = () => {
    operation.current = undefined;
    setBusyOperation(undefined);
    setBusyElapsed(0);
  };
  const discover = async (step: boolean) => {
    const harness = step ? pickerHarness : settings.harness;
    const { controller, result } = catalogs.discover(harness);
    begin({ kind: 'discover', harness }, controller);
    setNotice(`Asking ${harness} for its available models…`);
    const catalog = await result;
    end();
    if (controller.signal.aborted) {
      setNotice('Model discovery cancelled.');
      setScreen('summary');
      return;
    }
    if ('error' in catalog) {
      setNotice(clean(catalog.error) || 'Could not list models. Enter a model name instead.');
      setScreen(step ? 'stepModel' : 'model');
      return;
    }
    const { options } = catalog;
    if (!step) setModels(options);
    setScreen(options.length ? (step ? 'picker' : 'models') : step ? 'stepModel' : 'model');
    setNotice('Choose a model, or Esc to go back.');
  };
  const save = async (probe: boolean) => {
    let args: string[];
    try {
      if (configuration.error) throw new Error(configuration.error);
      const parallelChanged =
        normalizedMaxParallel(settings) !== normalizedMaxParallel(savedSettings);
      const parallelInvalid = !isValidMaxParallel(normalizedMaxParallel(settings));
      args = saveArguments(
        {
          ...settings,
          stepEfforts: changedEfforts(settings, savedSettings),
          maxParallel: parallelChanged || parallelInvalid ? settings.maxParallel : undefined,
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
    const controller = begin({ kind: 'saving', probe, models: probeTargets });
    setScreen('saving');
    setNotice(
      probe ? 'Testing models before writing .env…' : 'Validating and writing settings to .env…',
    );
    const result = await capture('bin/setup-model.sh', args, controller.signal);
    end();
    if (controller.signal.aborted) {
      setNotice('Save cancelled. Your draft is still kept.');
      setScreen('summary');
      return;
    }
    if (result.code === 0) {
      const normalizedCouncil = settings.council
        .split(',')
        .map((entry) => entry.trim())
        .filter(Boolean)
        .map((entry) => modelTarget(entry, settings.harness))
        .join(',');
      const nextSaved: Settings = {
        ...settings,
        model:
          settings.harness === 'claude' && !settings.model
            ? configuration.defaultModel
            : settings.model,
        council: normalizedCouncil,
      };
      setSavedSettings(nextSaved);
      setSettings(nextSaved);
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
    savedSettings,
    defaultModel: configuration.defaultModel,
    changes,
    screen,
    setScreen,
    notice:
      notice === waitingForCatalog && !catalogs.loading
        ? 'Press ←→ to try cycling again, or Enter to pick or enter a model.'
        : notice,
    setNotice,
    models,
    catalogModels: catalogs.models,
    catalogStatus: catalogs.status,
    catalogLoading: catalogs.loading,
    probeTargets,
    busy,
    busyOperation,
    busyElapsed,
    selectHarness,
    selectEffort,
    editStepEffort,
    selectStepEffort,
    selectMaxParallel,
    update,
    steps,
    pickerTarget,
    councilIndex,
    lastMenuId,
    setLastMenuId,
    pickerHarness,
    pickStep,
    chooseModel,
    openCouncilItem,
    startAddCouncilMember,
    startReplaceCouncilMember,
    moveCouncil,
    removeCouncil,
    trimUnusedCouncil,
    clearCouncil,
    cycleSummaryItem,
    cycleCouncilSlot,
    selectPickerHarness: (harness: Harness) => {
      setPickerHarness(harness);
      setScreen('picker');
    },
    submitStepModel: (model: string) => chooseModel(model ? modelTarget(model, pickerHarness) : ''),
    selectCatalogModel: (model: string) => update('model', model),
    editDefault: () => {
      setPickerTarget(undefined);
      setLastMenuId('model');
      setScreen('model');
    },
    discover: () => discover(pickerTarget !== undefined),
    discoverDefault: () => {
      setPickerTarget(undefined);
      setLastMenuId('discover-default');
      return discover(false);
    },
    save,
    editMore: () => {
      setSaved(false);
      setScreen('summary');
      setNotice('All changes saved. Edit any setting below.');
    },
    overrides: environmentOverrides(),
    cancel: () => {
      operation.current?.abort();
      setNotice('Cancelling…');
    },
  };
}
