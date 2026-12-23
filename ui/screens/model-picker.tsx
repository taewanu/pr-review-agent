import { Text } from 'ink';
import { Menu, type MenuItem } from '../components/primitives.js';
import type { useSetup } from '../core/use-setup.js';
import { councilMembers, workflowModelSettings } from '../domain/workflow.js';

export function ModelPicker({
  setup,
  label,
  current,
  workflowDefault,
}: {
  setup: ReturnType<typeof useSetup>;
  label: string;
  current?: string;
  workflowDefault: string;
}) {
  const { settings, defaultModel, steps, pickerTarget, pickerHarness, setScreen } = setup;
  const council = councilMembers(settings);
  const adding = pickerTarget?.kind === 'add-council-member';
  const councilIndex = pickerTarget && 'index' in pickerTarget ? pickerTarget.index : undefined;
  const stepId = pickerTarget && 'id' in pickerTarget ? pickerTarget.id : undefined;
  const member = councilIndex !== undefined && !!council[councilIndex];
  const otherMembers = adding || member ? council.filter((_, i) => i !== councilIndex) : [];
  const step = steps.find((item) => item.id === stepId);
  const fallback =
    member || adding
      ? undefined
      : workflowModelSettings({ ...settings, steps: {} }, defaultModel).find(
          (item) => item.id === stepId,
        )?.model;
  const catalog = new Map(setup.catalogModels.map((model) => [model.value, model]));
  const active = steps.filter((item) => item.origin !== 'unused');
  const pinned = [current, fallback, workflowDefault, ...steps.map((item) => item.model)];
  const choices = new Set([...pinned, ...catalog.keys()]);
  const items: MenuItem<string>[] = [];
  for (const model of choices) {
    if (!model || model.includes('(') || otherMembers.includes(model)) continue;
    const used = active.filter((item) => item.model === model).length;
    const badge = [
      model === workflowDefault ? 'workflow default' : model === fallback ? 'step default' : '',
      used > 0 && (model !== current || used > 1) ? `in use ×${used}` : '',
    ]
      .filter(Boolean)
      .join(' · ');
    const efforts = catalog.get(model)?.hint;
    items.push({
      label: model,
      value: model,
      section: pinned.includes(model) ? 'Workflow' : model.split(':')[0],
      current: model === current,
      badge,
      badgeColor: 'cyan',
      hint: efforts ? `Supported efforts: ${efforts.replaceAll(',', ', ')}` : undefined,
    });
  }
  const count = items.length;
  if (current && !items.some((item) => item.current)) {
    items.unshift({
      label: step?.origin === 'default' ? 'Follow workflow default (not set)' : current,
      value: current,
      current: true,
      section: 'Workflow',
    });
  }
  if (member)
    items.push({ label: 'Remove this council member', value: 'remove', section: 'Actions' });
  else if (step?.origin === 'custom')
    items.push({
      label: `Reset to ${fallback}`,
      value: 'inherit',
      section: 'Actions',
    });
  items.push({ label: 'Choose CLI', value: 'cli', detail: pickerHarness, section: 'Actions' });
  if (pickerHarness !== 'claude')
    items.push({ label: `Refresh ${pickerHarness} models`, value: 'discover', section: 'Actions' });
  items.push({ label: 'Enter model name…', value: 'custom', section: 'Actions' });

  return (
    <>
      <Text bold color="cyan" wrap="truncate-end">
        {adding ? 'Add model to Code Finder council' : `Editing ${label}`} · {count} models
      </Text>
      <Text dimColor wrap="truncate-end">
        Catalogs · {setup.catalogStatus}
        {otherMembers.length > 0 ? ' · other council members excluded' : ''}
      </Text>
      <Menu
        items={items}
        onSelect={(value) => {
          if (value === current)
            setScreen(
              adding || pickerTarget?.kind === 'replace-council-member' ? 'council' : 'summary',
            );
          else if (value === 'inherit' || value === 'remove') setup.chooseModel('');
          else if (value === 'cli') setScreen('stepHarness');
          else if (value === 'custom') setScreen('stepModel');
          else if (value === 'discover') void setup.discover();
          else setup.chooseModel(value);
        }}
      />
    </>
  );
}
