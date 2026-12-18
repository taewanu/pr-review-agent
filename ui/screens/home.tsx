import { useState } from 'react';
import { Box, Text, useInput, useIsScreenReaderEnabled } from 'ink';
import {
  BANNER_FRAME_COUNT,
  BANNER_INTERVAL_MS,
  Banner,
  bannerFits,
} from '../components/banner.js';
import { Field, Menu, Panel, useTerminalSize } from '../components/primitives.js';
import type { ReviewMode } from '../core/use-dashboard.js';
import { useFrame } from '../core/use-frame.js';
import { NavigationHints, workflowAndModels } from './navigation-hints.js';

export function Home({
  onRun,
  onSetup,
  onQuit,
}: {
  onRun: (mode: ReviewMode) => void;
  onSetup: () => void;
  onQuit: () => void;
}) {
  const [screen, setScreen] = useState<'menu' | 'watch' | 'review' | 'confirm'>('menu');
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const { columns, rows } = useTerminalSize();
  const isScreenReaderEnabled = useIsScreenReaderEnabled();
  const showBanner = screen === 'menu' && !isScreenReaderEnabled && bannerFits(columns, rows);
  const bannerFrame = useFrame(BANNER_FRAME_COUNT, BANNER_INTERVAL_MS, showBanner);
  useInput((input, key) => {
    if (key.escape) {
      setScreen('menu');
      setError('');
    }
  });
  return (
    <Box flexDirection="column">
      {showBanner && <Banner frame={bannerFrame} />}
      <Panel title="Reviews from your machine">
        <Text>Follow the router, Finders, and Verifiers as they run.</Text>
        <Text dimColor>React + Ink interface · your existing Python/bash review engine</Text>
      </Panel>
      {error && <Text color="red">{error}</Text>}
      {screen === 'menu' && (
        <Menu
          items={[
            { label: 'Try the demo', value: 'demo', hint: 'no accounts or API calls' },
            {
              label: 'Start live reviews',
              value: 'watch',
              hint: 'polls configured repos · choose whether to post',
            },
            { label: 'Review one pull request', value: 'review' },
            {
              label: workflowAndModels,
              value: 'setup',
              hint: 'Change review models, CLI, effort, and Code Finder council members',
            },
            { label: 'Quit', value: 'quit' },
          ]}
          onSelect={(value) => {
            if (value === 'demo') onRun({ kind: 'demo' });
            else if (value === 'setup') onSetup();
            else if (value === 'quit') onQuit();
            else setScreen(value);
          }}
        />
      )}
      {screen === 'watch' && (
        <>
          <Text color="yellow">
            The daemon reviews every open non-draft PR in your configured repos that needs a review.
            Both options use your model account.
          </Text>
          <Text dimColor>Dry runs keep local previews and may repeat them on the next cycle.</Text>
          <Menu
            items={[
              { label: 'Back', value: 'back' },
              { label: 'Dry run · do not post', value: 'dry' },
              { label: 'Start live reviews and post to GitHub', value: 'post' },
            ]}
            onSelect={(value) =>
              value === 'back'
                ? setScreen('menu')
                : onRun({ kind: 'watch', dryRun: value === 'dry' })
            }
          />
        </>
      )}
      {screen === 'review' && (
        <Field
          label="GitHub pull request URL"
          value={url}
          onSubmit={(value) => {
            if (!/^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/[1-9]\d*\/?$/.test(value)) {
              setError('Enter a GitHub PR URL, for example https://github.com/owner/repo/pull/42');
              return;
            }
            setUrl(value);
            setError('');
            setScreen('confirm');
          }}
        />
      )}
      {screen === 'confirm' && (
        <>
          <Text>{url}</Text>
          <Text color="yellow">
            Both options use your model account. A dry run keeps local scratch files but posts no
            review.
          </Text>
          <Menu
            items={[
              { label: 'Dry run · do not post', value: 'dry' },
              { label: 'Review and post to GitHub', value: 'post' },
              { label: 'Back', value: 'back' },
            ]}
            onSelect={(value) =>
              value === 'back'
                ? setScreen('review')
                : onRun({ kind: 'review', url, dryRun: value === 'dry' })
            }
          />
        </>
      )}
      {screen !== 'menu' && screen !== 'review' && <Text dimColor>↑↓ choose · Enter continue</Text>}
      <NavigationHints
        back={
          screen === 'menu'
            ? 'Home (no previous screen) · ↑↓ choose · Enter select · Ctrl+C quit'
            : 'Esc returns home · Ctrl+C quit'
        }
        settings={screen === 'menu' ? 'home' : 'via-home'}
      />
    </Box>
  );
}
