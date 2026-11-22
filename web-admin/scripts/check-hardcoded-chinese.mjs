import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { parse } from '@vue/compiler-sfc';
import ts from 'typescript';

const han = /\p{Script=Han}/u;
const displayProps = new Set([
  'alt', 'aria-description', 'aria-label', 'button-label', 'cancel-button-text',
  'confirm-button-text', 'content', 'description', 'empty-text', 'heading', 'hint',
  'label', 'message', 'placeholder', 'sub-title', 'subtitle', 'text', 'title',
]);
const displayCall = /^(?:(?:ElMessage|ElNotification|ElMessageBox)(?:\.(?:success|error|warning|info|confirm|alert|prompt))?|(?:window\.)?(?:alert|confirm|prompt)|toast\.add|(?:message|notification)\.(?:success|error|warning|info))$/;
const isDisplayProp = name => displayProps.has(name.replace(/[A-Z]/g, char => '-' + char.toLowerCase()));

export function findVisibleChinese(code, path) {
  if (!code.trim()) return [];
  const findings = [];
  const visibleBindings = new Set();
  const bindings = new Map();
  const add = (text, line) => {
    const normalized = text.trim().replace(/\s+/g, ' ');
    if (han.test(normalized)) findings.push({ text: normalized, line });
  };
  function expression(node, file, line, trackBindings = false) {
    if (ts.isStringLiteralLike(node) || ts.isTemplateLiteralToken(node)) {
      add(node.text, line);
      return;
    }
    if (ts.isIdentifier(node) && trackBindings) {
      visibleBindings.add(node.text);
      return;
    }
    if (ts.isPropertyAccessExpression(node) || ts.isElementAccessExpression(node)) return;
    if (ts.isConditionalExpression(node)) {
      expression(node.whenTrue, file, line, trackBindings);
      expression(node.whenFalse, file, line, trackBindings);
      return;
    }
    if (ts.isBinaryExpression(node)) {
      const op = node.operatorToken.kind;
      if ([ts.SyntaxKind.PlusToken, ts.SyntaxKind.BarBarToken, ts.SyntaxKind.QuestionQuestionToken].includes(op)) {
        expression(node.left, file, line, trackBindings);
      } else if (op !== ts.SyntaxKind.AmpersandAmpersandToken) {
        return;
      }
      expression(node.right, file, line, trackBindings);
      return;
    }
    if (ts.isCallExpression(node) && /^(?:t|\$t|i18n\.global\.t)$/.test(node.expression.getText(file))) return;
    if (ts.isPropertyAssignment(node)) return expression(node.initializer, file, line, trackBindings);
    node.forEachChild(child => expression(child, file, line, trackBindings));
  }
  function readExpression(source, line) {
    const file = ts.createSourceFile(path + '.ts', '(' + source + ')', ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
    expression(file, file, line, true);
  }
  function template(node) {
    const line = node.loc?.start.line;
    if (node.type === 2) add(node.content, line);
    if (node.type === 5) readExpression(node.content.content, line);
    for (const prop of node.props ?? []) {
      if (prop.type === 6 && isDisplayProp(prop.name) && prop.value) add(prop.value.content, prop.loc.start.line);
      if (prop.type === 7 && (['text', 'html'].includes(prop.name) ||
          (prop.name === 'bind' && prop.arg?.isStatic && isDisplayProp(prop.arg.content))) && prop.exp) {
        readExpression(prop.exp.content, prop.loc.start.line);
      }
    }
    for (const child of node.children ?? []) template(child);
  }
  function script(content, offset = 0) {
    const kind = path.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
    const file = ts.createSourceFile(path, content, ts.ScriptTarget.Latest, true, kind);
    const lineAt = node => offset + file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1;
    function visit(node) {
      const line = lineAt(node);
      if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer) {
        bindings.set(node.name.text, { node: node.initializer, file, line });
      }
      if (ts.isCallExpression(node) && displayCall.test(node.expression.getText(file))) {
        for (const arg of node.arguments.slice(0, 2)) {
          if (ts.isObjectLiteralExpression(arg)) continue;
          expression(arg, file, line, true);
        }
      }
      if (ts.isPropertyAssignment(node) && (ts.isIdentifier(node.name) || ts.isStringLiteral(node.name)) &&
          isDisplayProp(node.name.text)) {
        expression(node.initializer, file, line, true);
      }
      if (ts.isJsxText(node)) add(node.text, line);
      if (ts.isJsxAttribute(node) && isDisplayProp(node.name.getText(file)) && node.initializer) {
        expression(node.initializer, file, line, true);
      }
      node.forEachChild(visit);
    }
    visit(file);
  }
  if (path.endsWith('.vue')) {
    const { descriptor, errors } = parse(code, { filename: path });
    if (errors.length) throw new Error(`${path}: ${errors.map(String).join(' / ')}`);
    if (descriptor.template?.ast) template(descriptor.template.ast);
    for (const block of [descriptor.script, descriptor.scriptSetup]) {
      if (block) script(block.content, block.loc.start.line - 1);
    }
  } else {
    script(code);
  }
  for (const name of visibleBindings) {
    const binding = bindings.get(name);
    if (binding) expression(binding.node, binding.file, binding.line, true);
  }
  return findings;
}

export function addedVisibleChinese(before, after, path) {
  const baseline = new Map();
  for (const { text } of findVisibleChinese(before, path)) baseline.set(text, (baseline.get(text) ?? 0) + 1);
  return findVisibleChinese(after, path).filter(({ text }) => {
    const count = baseline.get(text) ?? 0;
    if (!count) return true;
    baseline.set(text, count - 1);
    return false;
  });
}

export function checksSource(path) {
  return /^web-admin\/src\/.*\.(?:vue|tsx?|jsx?)$/.test(path) &&
    !/\/(?:locales|__tests__|__fixtures__)\/|\.(?:spec|test|d)\.[jt]sx?$/.test(path);
}

function main(base, head) {
  if (!base || !head) throw new Error('Usage: node scripts/check-hardcoded-chinese.mjs BASE HEAD|--working-tree');
  const readGit = args => execFileSync('git', args, { encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 });
  const working = head === '--working-tree';
  const diff = readGit(['diff', '--name-status', '-z', '--find-renames', '--diff-filter=ACMR', base,
    ...(working ? [] : [head]), '--', 'web-admin/src']);
  const entries = diff.split('\0').filter(Boolean);
  if (working) {
    for (const path of readGit(['ls-files', '-z', '--others', '--exclude-standard', '--', 'web-admin/src']).split('\0').filter(Boolean)) {
      entries.push('A', path);
    }
  }
  let scanned = 0;
  let violations = 0;
  for (let i = 0; i < entries.length;) {
    const status = entries[i++];
    const oldPath = entries[i++];
    const path = /^[RC]/.test(status) ? entries[i++] : oldPath;
    if (!checksSource(path)) continue;
    const before = status === 'A' || !checksSource(oldPath) ? '' : readGit(['show', `${base}:${oldPath}`]);
    const after = working ? readFileSync(path, 'utf8') : readGit(['show', `${head}:${path}`]);
    scanned++;
    for (const { text, line } of addedVisibleChinese(before, after, path)) {
      console.error(`${path}:${line}: localize new visible copy: ${text}`);
      violations++;
    }
  }
  console.log(`Checked ${scanned} source files; ${violations} new hardcoded Chinese strings.`);
  return violations ? 1 : 0;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = main(process.argv[2], process.argv[3]);
}
