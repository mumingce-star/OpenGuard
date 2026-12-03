import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { loadPanel, scanId, validReport } from './license-compatibility-fixture.mjs';
import { runtime } from './runtime.mjs';

const api = runtime().load('services/licenseCompatibility.ts');
const panel = loadPanel();
const usage = { targetChoice: '', statusFilter: '', loading: false, error: null,
  onTargetChange() {}, onStatusFilterChange() {}, onRetry() {} };

function view(report, options = {}) {
  return renderToStaticMarkup(React.createElement(panel.LicenseCompatibilityView, {
    ...usage, report, ...options,
  }));
}

test('TASK73 offline choices cover all canonical targets, including the distinct Boost and Business Source licenses', () => {
  const targets = [...api.defaultTargets];
  assert.equal(new Set(targets).size, 41);
  for (const id of ['0BSD', 'MIT-0', 'Zlib', 'BSL-1.0', 'Artistic-2.0', 'Python-2.0', 'PostgreSQL',
    'NCSA', 'UPL-1.0', 'BlueOak-1.0.0', 'WTFPL', 'EPL-1.0', 'EUPL-1.2', 'OFL-1.1', 'CC-BY-SA-4.0',
    'BUSL-1.1', 'SSPL-1.0', 'Elastic-2.0', 'PROPRIETARY']) {
    assert.ok(targets.includes(id), id);
  }
  assert.ok(!targets.includes('BSL-1.1'));
  const html = view(validReport({ supported_targets: [] }));
  assert.match(html, /value="BUSL-1\.1"/);
  assert.match(html, /筛选目标许可证/);
});

test('TASK73 server target roster wins and a filter preserves the selected supported target', () => {
  const targets = ['BUSL-1.1', 'SSPL-1.0', 'MIT'];
  const report = validReport({ supported_targets: targets });
  const state = panel.compatLoadSucceeded(panel.initialCompatibilityPanelState, report);
  assert.deepEqual([...state.supportedTargets], targets);
  assert.doesNotMatch(view(report), /value="Apache-2\.0"/);
  assert.deepEqual([...api.filterCompatibilityTargets(targets, '  ssPL ', 'MIT')], ['SSPL-1.0', 'MIT']);
  assert.deepEqual([...api.filterCompatibilityTargets(targets, 'nothing', 'absent')], []);
});

test('TASK73 scope and exception labels retain backend status, rule ID and safely escaped text', () => {
  const report = validReport();
  report.target_assessments[1].declared_license = 'GPL-2.0-only WITH Classpath-exception-2.0';
  report.target_assessments[1].status = 'REVIEW_REQUIRED';
  report.target_assessments[1].rule_id = 'COMPAT-WITH-MODIFIED';
  report.pairwise_conflicts[0].status = 'REVIEW_REQUIRED';
  report.pairwise_conflicts[0].rule_id = 'PAIR-SOURCE-AVAILABLE';
  report.pairwise_conflicts[0].rationale = '<b>需核对实际分发范围</b>';
  const html = view(api.validateLicenseCompatibility(report, scanId), { statusFilter: 'REVIEW_REQUIRED' });
  assert.match(html, /GPL-2\.0-only WITH Classpath-exception-2\.0/);
  assert.match(html, /data-compat-status="REVIEW_REQUIRED"/);
  assert.match(html, /源可用条款的组合边界/);
  assert.match(html, /PAIR-SOURCE-AVAILABLE/);
  assert.match(html, /&lt;b&gt;需核对实际分发范围&lt;\/b&gt;/);
  assert.ok(!html.includes('<b>需核对实际分发范围</b>'));
  const names = {
    'COMPAT-SOURCE-AVAILABLE-REVIEW': /源可用/,
    'COMPAT-SOURCE-AVAILABLE-DISTRIBUTION': /源可用/,
    'COMPAT-ZERO-ATTRIBUTION': /来源/,
    'COMPAT-CONTENT-SCOPE': /字体或内容/,
    'COMPAT-EUPL-RECIPROCITY': /互惠/,
    'COMPAT-LLVM-EXCEPTION': /LLVM 例外/,
    'COMPAT-WITH-EXCEPTION': /例外/,
    'COMPAT-WITH-MODIFIED': /修改/,
    'COMPAT-WITH-OUT-OF-SCOPE': /例外/,
    'COMPAT-EXPRESSION-LIMIT': /复杂许可组合/,
    'PAIR-SOURCE-AVAILABLE': /源可用/,
    'PAIR-WITH-EXCEPTION': /例外/,
    'PAIR-RECIPROCITY-SCOPE': /互惠/,
    'PAIR-SELF-INCOMPATIBLE-AND': /合取声明内的许可条款互不兼容/,
    'PAIR-EXPRESSION-LIMIT': /复杂许可组合/,
  };
  for (const [id, expectedLabel] of Object.entries(names)) {
    assert.match(api.compatibilityRuleLabel(id), expectedLabel);
  }
  report.pairwise_conflicts[0].rule_id = 'PAIR-SELF-INCOMPATIBLE-AND';
  const pair = view(api.validateLicenseCompatibility(report, scanId));
  assert.match(pair, /合取声明内的许可条款互不兼容/);
  assert.match(pair, /PAIR-SELF-INCOMPATIBLE-AND/);
  assert.equal(api.compatibilityRuleLabel('constructor'), undefined);
  assert.equal(api.compatibilityRuleLabel('FUTURE-RULE'), undefined);
});

test('TASK73 decoder retains a full nested selected branch and rejects over-limit content', () => {
  const report = validReport();
  const branch = Array(12).fill('(MIT OR Apache-2.0)').join(' AND ');
  assert.ok(branch.length > 100 && branch.length < 1000);
  report.target_assessments[0].chosen_branch = branch;
  assert.equal(api.validateLicenseCompatibility(report, scanId).target_assessments[0].chosen_branch, branch);
  report.target_assessments[0].chosen_branch = 'a'.repeat(1001);
  assert.throws(() => api.validateLicenseCompatibility(report, scanId));
});
