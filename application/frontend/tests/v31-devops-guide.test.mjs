import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';

function read(path) { return readFileSync(new URL(path, import.meta.url), 'utf8'); }
const guide = read('../src/pages/DevOpsGuide.tsx');
const source = ts.transpileModule(guide, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
}).outputText;
const module = { exports: {} };
vm.runInNewContext(source, { module, exports: module.exports, require: () => ({}) });

test('copyable PR workflow is the canonical repository example byte for byte', () => {
  const action = read('../../../action.yml');
  assert.equal(module.exports.prGateWorkflow, read('../../../deployment/examples/openguard-pr-gate.yml'));
  assert.match(action, /upload-sarif:\s*\n[^\n]*\n\s+default: 'false'/);
  assert.match(action, /steps\.openguard-scan\.outputs\.sarif-file/);
});

test('CLI SARIF command and mentioned options are accepted by the actual parser', () => {
  const launcher = read('../../../deployment/launcher.py');
  const command = module.exports.cliSarif;
  assert.equal(command, 'python3.12 -B openguard.py scan ./my-project --format sarif --output findings.sarif');
  for (const flag of new Set((guide.match(/--[a-z-]+/g) ?? []))) {
    assert.ok(launcher.includes("scan.add_argument('" + flag + "'"), flag);
  }
  assert.match(launcher, /scan\.add_argument\('--format', choices=\([^\n]+'sarif'/);
  assert.match(launcher, /if args.strict_baseline_context and args.baseline is None:/);
});

test('integration guide sits beyond the scan form so copying cannot submit a scan', () => {
  assert.match(read('../src/pages/NewScan.tsx'), /<\/form>\s*<DevOpsGuide \/>/);
  assert.equal((guide.match(/<button type="button"/g) ?? []).length, 2);
});
