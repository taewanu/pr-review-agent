import js from '@eslint/js';
import tseslint from 'typescript-eslint';
import reactHooks from 'eslint-plugin-react-hooks';

const boundary = (groups, message) => ({ group: groups, message });
const noEffects = {
  name: 'react',
  importNames: ['default', 'useEffect', 'useLayoutEffect', 'useInsertionEffect'],
  message: 'Use named React imports and keep effects in ui/core resource hooks.',
};
const deferredWork = ['setTimeout', 'requestAnimationFrame', 'requestIdleCallback'].map((name) => ({
  name,
  message: 'Fix the state transition directly. Schedule external work in a core hook or service.',
}));

export default tseslint.config(
  { ignores: ['node_modules/**', 'ui/dist/**'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ['ui/**/*.{ts,tsx}'],
    plugins: { 'react-hooks': reactHooks },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'error',
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_' }],
      'no-control-regex': 'off',
    },
  },
  {
    files: ['ui/domain/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            boundary(
              ['node:*', 'react', 'ink', '../**'],
              'Domain logic must be pure. Depend only on other domain modules.',
            ),
          ],
        },
      ],
    },
  },
  {
    files: ['ui/services/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            boundary(
              ['react', 'ink', '../core/**', '../screens/**', '../components/**'],
              'Services may depend on domain logic, not React or UI layers.',
            ),
          ],
        },
      ],
    },
  },
  {
    files: ['ui/core/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            boundary(
              ['../screens/**', '../components/**'],
              'Core resource hooks must not depend on presentation components.',
            ),
          ],
        },
      ],
    },
  },
  {
    files: ['ui/cli.tsx', 'ui/screens/**', 'ui/components/**', 'ui/domain/**'],
    rules: {
      'no-restricted-globals': ['error', { globals: deferredWork, checkGlobalObject: true }],
    },
  },
  {
    files: ['ui/cli.tsx', 'ui/screens/**', 'ui/components/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          paths: [noEffects],
          patterns: [
            boundary(
              ['node:*', 'timers', 'timers/**', '../services/**', './services/**'],
              'Use ui/core resource hooks instead of accessing services or the OS from presentation code.',
            ),
          ],
        },
      ],
    },
  },
  {
    files: ['ui/components/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          paths: [noEffects],
          patterns: [
            boundary(
              ['node:*', 'timers', 'timers/**', '../services/**', '../screens/**', '../core/**'],
              'Shared components depend only on React and Ink, not application layers.',
            ),
          ],
        },
      ],
    },
  },
);
