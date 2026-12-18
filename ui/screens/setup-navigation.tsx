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
  const backScreen =
    ['stepHarness', 'stepModel', 'models'].includes(screen) &&
    steps.some((step) => step.id === editingStep)
      ? 'picker'
      : screen === 'parallelCustom'
        ? 'parallel'
        : screen === 'summary'
          ? 'home'
          : 'summary';
  const backHints = {
    home: 'Esc returns home',
    picker: 'Esc returns to the model picker',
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
  return (
    <>
      {!busy && <Text dimColor>↑↓ choose · Enter select</Text>}
      <NavigationHints
        back={`${busy ? 'Esc cancels the operation' : backHints[backScreen]} · Ctrl+C quit`}
        settings="here"
      />
    </>
  );
}
