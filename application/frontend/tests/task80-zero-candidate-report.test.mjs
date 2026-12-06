import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import vm from 'node:vm';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import { runtime } from './runtime.mjs';

const r = runtime();
const module = { exports: {} };
const require = createRequire(import.meta.url);
const page = readFileSync(new URL('../src/pages/ReportV2.tsx', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(page, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
} });
vm.runInNewContext(outputText, {
  ...r.shared, module, exports: module.exports,
  require: name => name === 'react' || name === 'react/jsx-runtime' ? require(name)
    : (name.endsWith('/components/ui') || name.endsWith('/components/ReportSnapshotIndex')) ? {} : r.load(name.replace(/^\.\.\//, '') + '.ts'),
});

function render(root_license_checks) {
  return renderToStaticMarkup(module.exports.ReportGovernanceSummary({ governance: {
    root_license_checks,
    license_compatibility: { target: { license: 'MIT' }, summary: { incompatible_count: 0 } },
    policy_evaluation: { overall_decision: 'PASS', counts: { BLOCKED: 0, REVIEW_REQUIRED: 0, WAIVED: 0 } },
    governance_provenance: { policy_version_id: null },
  } }));
}

test('the archived 1.2 summary counts recorded root license originals', () => {
  const html = render([{ file_path: 'LICENSE' }, { file_path: 'LICENSE.txt' }]);
  assert.match(html, /<dt>根许可证原件<\/dt><dd>已核验 2 份<\/dd>/);
  assert.doesNotMatch(html, /此归档未记录已核验的根许可证原件/);
});

test('an empty archived 1.2 array never asserts backend candidate proof', () => {
  const html = render([]);
  assert.match(html, /<dt>根许可证原件<\/dt><dd>此归档未记录已核验的根许可证原件<\/dd>/);
  assert.doesNotMatch(html, /已确认零候选|已核验 0 份/);
});
