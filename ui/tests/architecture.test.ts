import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import ts from 'typescript';
import { ESLint } from 'eslint';
import { root } from '../services/backend.js';

const allowed: Record<string, string[] | undefined> = {
  'cli.tsx': ['screens', 'core'],
  domain: ['domain'],
  services: ['services', 'domain'],
  core: ['core', 'services', 'domain'],
  components: ['components'],
  screens: ['screens', 'components', 'core', 'domain'],
};

function staticImports(file: string, text: string): string[] {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
  const imports: string[] = [];
  const walk = (node: ts.Node) => {
    if (
      (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) &&
      node.moduleSpecifier &&
      ts.isStringLiteral(node.moduleSpecifier)
    )
      imports.push(node.moduleSpecifier.text);
    if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument)) {
      const { literal } = node.argument;
      if (ts.isStringLiteral(literal)) imports.push(literal.text);
    }
    if (
      ts.isImportEqualsDeclaration(node) ||
      (ts.isCallExpression(node) &&
        (node.expression.kind === ts.SyntaxKind.ImportKeyword ||
          node.expression.getText(source) === 'require'))
    ) {
      assert.fail(`${file}: use static imports so architecture checks can verify the graph`);
    }
    ts.forEachChild(node, walk);
  };
  walk(source);
  return imports;
}

test('the normalized import graph respects layers and contains no cycles', () => {
  const ui = join(root, 'ui');
  const files = readdirSync(ui, { recursive: true })
    .map(String)
    .filter(
      (file) => /\.(ts|tsx)$/.test(file) && !file.startsWith('tests/') && !file.startsWith('dist/'),
    );
  const graph = new Map<string, string[]>();
  for (const file of files) {
    const layer = file.split('/')[0];
    const allowedLayers = allowed[layer];
    assert.ok(allowedLayers, `${file}: production files must belong to a known layer`);
    const imports: string[] = [];
    for (const specifier of staticImports(file, readFileSync(join(ui, file), 'utf8'))) {
      if (!specifier.startsWith('.')) {
        if (layer === 'domain') assert.fail(`${file}: domain logic cannot import ${specifier}`);
        continue;
      }
      const target = relative(ui, resolve(ui, dirname(file), specifier)).replace(/\.js$/, '');
      const targetFile = files.find((name) => name.replace(/\.tsx?$/, '') === target);
      assert.ok(targetFile, `${file}: unresolved import ${specifier}`);
      const targetLayer = targetFile.split('/')[0];
      assert.ok(
        allowedLayers.includes(targetLayer),
        `${file} imports forbidden layer ${targetLayer}; move the dependency behind the domain/core boundary`,
      );
      imports.push(targetFile);
    }
    graph.set(file, imports);
  }
  const visit = (file: string, path: string[]) => {
    assert.ok(!path.includes(file), `Dependency cycle: ${[...path, file].join(' → ')}`);
    for (const dependency of graph.get(file) ?? []) visit(dependency, [...path, file]);
  };
  for (const file of files) visit(file, []);
});

test('the architecture scanner counts type-only dependencies and rejects dynamic loading', () => {
  assert.deepEqual(
    staticImports('example.ts', `type Settings = import('../domain/setup.js').Settings;`),
    ['../domain/setup.js'],
  );
  for (const source of [
    "import settings = require('../services/settings.js');",
    "const settings = require('../services/settings.js');",
    "void import('../services/settings.js');",
  ])
    assert.throws(() => staticImports('example.ts', source), /use static imports/);
});

test('lint rejects OS imports, raw effects, and deferred work in presentation code', async () => {
  const eslint = new ESLint({ cwd: root });
  const imports = [
    "import {useEffect as effect} from 'react'; effect(() => {}, []);",
    "import React from 'react'; React.useEffect(() => {}, []);",
    "import * as React from 'react'; React.useEffect(() => {}, []);",
    "import {readFileSync} from 'node:fs'; readFileSync('x');",
    "import {setTimeout} from 'timers'; setTimeout(() => {}, 10);",
  ];
  const globals = [
    'setTimeout(() => {}, 10);',
    'globalThis.requestAnimationFrame(() => {});',
    'globalThis.requestIdleCallback(() => {});',
  ];
  for (const filePath of ['ui/cli.tsx', 'ui/screens/example.tsx', 'ui/components/example.tsx']) {
    for (const [rule, sources] of [
      ['no-restricted-imports', imports],
      ['no-restricted-globals', globals],
    ] as const) {
      for (const source of sources) {
        const [result] = await eslint.lintText(source, { filePath });
        assert.ok(
          result.messages.some(({ ruleId }) => ruleId === rule),
          `${filePath}: ${source}`,
        );
      }
    }
  }
});
