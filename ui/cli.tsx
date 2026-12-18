#!/usr/bin/env node
import { useState } from 'react';
import { Box, Text, render } from 'ink';
import { Home } from './screens/home.js';
import { Dashboard } from './screens/dashboard.js';
import { Setup } from './screens/setup.js';
import { setupCommand, workflowAndModels } from './screens/navigation-hints.js';
import { useQuit } from './core/use-quit.js';
import type { ReviewMode } from './core/use-dashboard.js';

const help = `pr-review-agent · React + Ink terminal interface

  npm start                    Open the home screen
  npm start -- --demo           Try a review replay without accounts or API calls
  ${setupCommand}            Open ${workflowAndModels} directly

Node.js 22.13+ is needed for this optional interface.
The existing bash commands remain available without Node.js.
`;

function App({ initial }: { initial: 'home' | 'setup' | ReviewMode }) {
  const [screen, setScreen] = useState(initial);
  const quit = useQuit();
  return (
    <Box flexDirection="column" paddingX={1}>
      <Box marginY={1}>
        <Text bold color="cyan" wrap="truncate-end">
          pr-review-agent<Text dimColor> / local review TUI</Text>
        </Text>
      </Box>
      {screen === 'home' ? (
        <Home
          onRun={setScreen}
          onSetup={() => setScreen('setup')}
          onQuit={() => {
            void quit();
          }}
        />
      ) : screen === 'setup' ? (
        <Setup onBack={() => setScreen('home')} />
      ) : (
        <Dashboard mode={screen} onBack={() => setScreen('home')} />
      )}
    </Box>
  );
}

const args = process.argv.slice(2);
if (args.some((arg) => arg === '--help' || arg === '-h')) console.log(help);
else if (args.length > 1 || (args[0] && !['--demo', 'setup'].includes(args[0]))) {
  console.error(`Unknown command.\n${help}`);
  process.exitCode = 2;
} else if (!process.stdin.isTTY || !process.stdout.isTTY) {
  console.error(
    'The Ink TUI needs an interactive terminal. Use bash daemon/run.sh or bash bin/setup-model.sh --help for scriptable commands.',
  );
  process.exitCode = 2;
} else {
  const { stdout } = process;
  let previousColumns = stdout.columns;
  const clearReflowedFrame = () => {
    if (stdout.columns < previousColumns) stdout.write('\x1b[2J\x1b[H');
    previousColumns = stdout.columns;
  };
  // The terminal has already reflowed the old frame when Ink erases it by line count.
  stdout.prependListener('resize', clearReflowedFrame);
  const app = render(
    <App
      initial={args[0] === '--demo' ? { kind: 'demo' } : args[0] === 'setup' ? 'setup' : 'home'}
    />,
    { exitOnCtrlC: false },
  );
  const stopResizing = () => stdout.off('resize', clearReflowedFrame);
  void app.waitUntilExit().then(stopResizing, stopResizing);
}
