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
      : screen === 'summary'
        ? 'home'
        : 'summary';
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
        back={
          busy
            ? 'Esc cancels the operation · Ctrl+C quit'
            : backScreen === 'home'
              ? 'Esc returns home · Ctrl+C quit'
              : backScreen === 'picker'
                ? 'Esc returns to the model picker · Ctrl+C quit'
                : `Esc returns to ${workflowAndModels} summary · Ctrl+C quit`
        }
        settings="here"
      />
    </>
  );
}
