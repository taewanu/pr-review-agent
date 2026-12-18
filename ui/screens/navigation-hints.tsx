import { Text } from 'ink';

export const workflowAndModels = 'Workflow and models';
export const setupCommand = 'npm start -- setup';

export function NavigationHints({
  back,
  settings,
  showSetupCommand = false,
}: {
  back: string;
  settings: 'home' | 'via-home' | 'here';
  showSetupCommand?: boolean;
}) {
  return (
    <>
      <Text dimColor>{back}</Text>
      <Text dimColor>
        {settings === 'here' ? 'You’re in ' : settings === 'via-home' ? 'Home → ' : 'Choose '}
        {workflowAndModels}
        {settings === 'here' ? ' · edit' : ' to edit'} models and the Code Finder council.
      </Text>
      {showSetupCommand && <Text dimColor>Open directly: {setupCommand}</Text>}
    </>
  );
}
