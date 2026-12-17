import { useCallback, useEffect } from 'react';
import { useApp, useInput } from 'ink';
import { stopAllBackends } from '../services/backend.js';

export function useQuit() {
  const { exit } = useApp();
  const quit = useCallback(async () => {
    await stopAllBackends();
    exit();
  }, [exit]);
  useInput((input, key) => {
    if (key.ctrl && input === 'c') void quit();
  });
  useEffect(() => {
    const signal = () => {
      void quit();
    };
    process.on('SIGTERM', signal);
    process.on('SIGINT', signal);
    return () => {
      process.off('SIGTERM', signal);
      process.off('SIGINT', signal);
    };
  }, [quit]);
  return quit;
}
