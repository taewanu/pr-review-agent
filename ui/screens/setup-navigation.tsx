import { Text, useInput } from 'ink';
import type { useSetup } from '../core/use-setup.js';
import { NavigationHints, workflowAndModels } from './navigation-hints.js';

export function SetupNavigation({
  setup,
  onBack,
  diagram,
  canDiagram,
}: {
  setup: ReturnType<typeof useSetup>;
  onBack: () => void;
  diagram?: boolean;
  canDiagram?: boolean;
}) {
  const { screen, busy, setScreen, cancel, pickerTarget, steps } = setup;
  const isCouncilPicker =
    pickerTarget?.kind === 'add-council-member' || pickerTarget?.kind === 'replace-council-member';
  const hasPickerTarget =
    pickerTarget &&
    ('id' in pickerTarget ? steps.some((step) => step.id === pickerTarget.id) : true);
  const isTextInput = screen === 'model' || screen === 'stepModel' || screen === 'parallelCustom';
  const backScreen =
    ['stepHarness', 'stepModel', 'models'].includes(screen) && hasPickerTarget
      ? 'picker'
      : screen === 'councilItem' || (screen === 'picker' && isCouncilPicker)
        ? 'council'
        : screen === 'parallelCustom'
          ? 'parallel'
          : screen === 'summary'
            ? 'home'
            : 'summary';
  const backHints = {
    home: 'Esc returns home',
    picker: 'Esc returns to the model picker',
    council: 'Esc returns to Code Finder council',
    parallel: 'Esc returns to Parallel reviews',
    summary: `Esc returns to ${workflowAndModels} summary`,
  };
  useInput((input, key) => {
    if (key.escape) {
      if (busy) cancel();
      else if (backScreen === 'home') onBack();
      else setScreen(backScreen);
    }
  });
  const canCycle = screen === 'summary' || screen === 'council';
  if (diagram)
    return (
      <>
        <Text dimColor>↑↓←→ move · Enter model · e effort · [ ] cycle · v list · d defaults</Text>
        <Text>
          <Text bold color="green">
            s review &amp; save
          </Text>
          <Text dimColor> · c council · Esc returns home · Ctrl+C quit</Text>
        </Text>
      </>
    );
  return (
    <>
      {!busy && !isTextInput && (
        <Text dimColor>
          {canCycle ? '↑↓ choose · ←→ cycle · Enter select' : '↑↓ choose · Enter select'}
          {canDiagram && screen === 'summary' ? ' · v diagram · s save' : ''}
          {screen === 'summary' &&
          steps.some((step) => step.id === setup.lastMenuId && step.origin !== 'unused')
            ? ' · e effort'
            : ''}
        </Text>
      )}
      <NavigationHints
        back={`${busy ? 'Esc cancels the operation' : backHints[backScreen]} · Ctrl+C quit`}
        settings="here"
      />
    </>
  );
}
