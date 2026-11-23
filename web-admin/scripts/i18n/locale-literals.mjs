import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { parse } from '@vue/compiler-sfc';
import ts from 'typescript';
import { liveRead, readManifest, repo } from './catalogs.mjs';

export const exceptionPath = 'web-admin/scripts/i18n/locale-literal-exceptions.json';
const sourceRoot = 'web-admin/src';
const codePattern = /(?<![\w-])[a-z]{2,3}(?:-[A-Z][a-z]{3})?-(?:[A-Z]{2}|\d{3})(?![\w-])/g;

export function scanLocaleLiterals(path, text, codes) {
  const known = new Set(codes.map(code => code.toLowerCase()));
  const hits = [];
  const collect = (value, line) => {
    for (const match of value.matchAll(/[\w]+(?:-[\w]+)+/g)) {
      if (known.has(match[0].toLowerCase())) hits.push({ code: match[0], line });
      else for (const code of match[0].match(codePattern) ?? []) hits.push({ code, line });
    }
  };
  const script = (source, offset = 0, kind = ts.ScriptKind.TSX) => {
    const ast = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true, kind);
    const visit = node => {
      if (ts.isStringLiteralLike(node) || ts.isTemplateLiteralToken(node)) {
        collect(node.text, ast.getLineAndCharacterOfPosition(node.getStart(ast)).line + 1 + offset);
      }
      node.forEachChild(visit);
    };
    visit(ast);
  };
  if (!path.endsWith('.vue')) {
    script(text, 0, path.endsWith('.json') ? ts.ScriptKind.JSON :
      /\.[jt]sx$/.test(path) ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
    return hits;
  }
  const { descriptor } = parse(text, { filename: path });
  for (const block of [descriptor.script, descriptor.scriptSetup]) {
    if (block) script(block.content, block.loc.start.line - 1, block.lang?.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  }
  const visitTemplate = node => {
    for (const prop of node.props ?? []) {
      if (prop.type === 6 && prop.value) collect(prop.value.content, prop.loc.start.line);
      if (prop.type === 7 && prop.exp) script('(' + prop.exp.content + ')', prop.loc.start.line - 1);
    }
    if (node.type === 2) collect(node.content, node.loc.start.line);
    if (node.type === 5) script('(' + node.content.content + ')', node.loc.start.line - 1);
    for (const child of node.children ?? []) visitTemplate(child);
  };
  if (descriptor.template?.ast) visitTemplate(descriptor.template.ast);
  return hits;
}

export function literalInventory(manifest = readManifest()) {
  const codes = manifest.locales.map(entry => entry.code);
  const inventory = {};
  function walk(folder) {
    for (const entry of readdirSync(join(repo, folder), { withFileTypes: true })) {
      const path = folder + '/' + entry.name;
      if (entry.isDirectory()) {
        if (!['locales', '__tests__', '__fixtures__', '__mocks__', 'tests', 'fixtures'].includes(entry.name)) walk(path);
      } else if (/\.(?:vue|[cm]?[jt]sx?|json)$/.test(entry.name) && !/\.(?:spec|test|d)\.[cm]?[jt]sx?$/.test(entry.name)) {
        const hits = scanLocaleLiterals(path, readFileSync(join(repo, path), 'utf8'), codes);
        if (hits.length) inventory[path] = hits;
      }
    }
  }
  walk(sourceRoot);
  return inventory;
}

export function gateLocaleLiterals(inventory = literalInventory(), exceptions = JSON.parse(liveRead(exceptionPath)).files) {
  const failures = [];
  for (const [path, hits] of Object.entries(inventory)) {
    const counts = {};
    for (const { code, line } of hits) {
      counts[code] = (counts[code] ?? 0) + 1;
      if (counts[code] > (exceptions[path]?.counts[code] ?? 0)) {
        failures.push(path + ':' + line + ': use locales.json for locale literal ' + code);
      }
    }
  }
  return failures;
}
