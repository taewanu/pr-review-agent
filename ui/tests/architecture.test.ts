import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import ts from 'typescript';
import { ESLint } from 'eslint';
import { root } from '../services/backend.js';

const allowed: Record<string, string[]> = {
  domain: ['domain'],
  services: ['services', 'domain'],
  core: ['core', 'services', 'domain'],
  components: ['components'],
  screens: ['screens', 'components', 'core', 'domain'],
};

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
    const imports: string[] = [];
    const source = ts.createSourceFile(
      file,
      readFileSync(join(ui, file), 'utf8'),
      ts.ScriptTarget.Latest,
      true,
    );
    const checkImport = (specifier: string) => {
      if (!specifier.startsWith('.')) {
        if (layer === 'domain') assert.fail(`${file}: domain logic cannot import ${specifier}`);
        return;
      }
      const target = relative(ui, resolve(ui, dirname(file), specifier)).replace(/\.js$/, '');
      const targetFile = files.find((name) => name.replace(/\.tsx?$/, '') === target);
      assert.ok(targetFile, `${file}: unresolved import ${specifier}`);
      const targetLayer = targetFile.split('/')[0];
      if (allowed[layer])
        assert.ok(
          allowed[layer].includes(targetLayer),
          `${file} imports forbidden layer ${targetLayer}; move the dependency behind the domain/core boundary`,
        );
      imports.push(targetFile);
    };
    const walk = (node: ts.Node) => {
      if (
        (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) &&
        node.moduleSpecifier &&
        ts.isStringLiteral(node.moduleSpecifier)
      )
        checkImport(node.moduleSpecifier.text);
      if (
        ts.isCallExpression(node) &&
        (node.expression.kind === ts.SyntaxKind.ImportKeyword ||
          node.expression.getText(source) === 'require')
      ) {
        assert.fail(`${file}: use static imports so architecture checks can verify the graph`);
      }
      ts.forEachChild(node, walk);
    };
    walk(source);
    graph.set(file, imports);
  }
  const visit = (file: string, path: string[]) => {
    assert.ok(!path.includes(file), `Dependency cycle: ${[...path, file].join(' → ')}`);
    for (const dependency of graph.get(file) ?? []) visit(dependency, [...path, file]);
  };
  for (const file of files) visit(file, []);
});

test('lint rejects OS imports and raw effects in presentation code', async () => {
  const eslint = new ESLint({ cwd: root });
  for (const source of [
    "import {useEffect as effect} from 'react'; effect(() => {}, []);",
    "import {readFileSync} from 'node:fs'; readFileSync('x');",
  ]) {
    const [result] = await eslint.lintText(source, { filePath: 'ui/screens/boundary-example.tsx' });
    assert.ok(result.messages.some((message) => message.ruleId === 'no-restricted-imports'));
  }
});
