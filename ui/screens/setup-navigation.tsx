import { Text, useInput } from 'ink';
import type { useSetup } from '../core/use-setup.js';
import { NavigationHints, workflowAndModels } from './navigation-hints.js';

export function SetupNavigation({
  setup,
  onBack,
}: {
  setup: ReturnType<typeof useSetup>;
  onBack: () => void;
}) {
  const { screen, busy, setScreen, cancel, editingStep, steps } = setup;
  const isCouncilPicker = editingStep.startsWith('council-');
  const hasPickerTarget = isCouncilPicker || steps.some((step) => step.id === editingStep);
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
  return (
    <>
      {!busy && !isTextInput && (
        <Text dimColor>
          {canCycle ? '↑↓ choose · ←→ cycle · Enter select' : '↑↓ choose · Enter select'}
        </Text>
      )}
      <NavigationHints
        back={`${busy ? 'Esc cancels the operation' : backHints[backScreen]} · Ctrl+C quit`}
        settings="here"
      />
    </>
  );
}
