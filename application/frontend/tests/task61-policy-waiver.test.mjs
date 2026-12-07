import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { createRequire } from 'node:module';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import { runtime } from './runtime.mjs';

const scanId = 'scn_' + '1'.repeat(26);
const hash = 'a'.repeat(64);
const policyId = 'pol_a847fc7e-81a9-49d0-9362-f8ab5c21d01f';
const waiverId = 'wav_129add19-cea6-41b8-8c84-f5055c11f86f';
const date = '2026-11-30T00:00:00Z';
const usage = { commercial: false, distributed: true, modified: false, network_service: false };
const policy = { schema_version: 'openguard-policy/1', policy_id: 'team', name: '团队策略', version: '1',
  description: null, default_target_license: null, rules: [], package_overrides: [] };
const version = { version_id: policyId, policy_id: 'team', version: '1', name: '团队策略',
  policy_sha256: hash, created_by: 'reviewer', created_at: date, is_active: true, policy };
const scope = { ecosystem: 'npm', name: 'example', version: '1.0.0', declared_license: 'GPL-3.0-only',
  rule_id: 'COMPAT-STRONG-COPYLEFT-PROPAGATION', usage };
const item = { resource_id: 'cmp_' + '2'.repeat(26), name: scope.name, ecosystem: scope.ecosystem,
  version: scope.version, declared_license: scope.declared_license, evidence_ids: ['evd_' + '3'.repeat(26)],
  baseline_status: 'INCOMPATIBLE', baseline_rule_id: scope.rule_id, baseline_rationale: '源规则冲突',
  pre_waiver_decision: 'BLOCKED', decision: 'BLOCKED', waived: false, waiver: null,
  policy_source: 'baseline', policy_rule_id: scope.rule_id, policy_rationale: '复核依据' };
const scanRef = { scan_id: scanId, registry_revision: 1, status: 'completed', revision: null,
  facts_hash: hash, input_hash: hash, inventory_hash: hash };
const report = { schema_version: 'openguard-policy-evaluation/1', scan_ref: scanRef, usage, mode: 'none',
  policy_ref: null, waivers_ref: null, evaluated_at: null, overall_decision: 'BLOCKED',
  counts: { PASS: 0, WAIVED: 0, BLOCKED: 1, UNKNOWN: 0, REVIEW_REQUIRED: 0 },
  non_waivable_blocks: [], component_decisions: [item], pairwise_decisions: [], ignored_waivers: [],
  formal_effect: 'none', model_calls: 0, limitations: ['组织规则是单独的评估层。'] };
const exported = { schema_version: 'openguard-waivers/1', exported_at: date, bundle_sha256: hash,
  waivers: [{ waiver_id: waiverId, scope, scan_id: scanId, requester: 'dev', approver: 'reviewer', reason: '理由',
    expires_at: '2026-12-30T00:00:00Z', approved_at: date, record_sha256: hash }] };

function service() { return runtime().load('services/policyGovernance.ts'); }

test('TASK61 evaluation DTO binds the scan, original evidence, decisions and all usage flags', () => {
  const s = service();
  assert.equal(s.decodePolicyEvaluation(report, scanId).component_decisions[0].baseline_status, 'INCOMPATIBLE');
  for (const bad of [
    { ...report, model_calls: 1 }, { ...report, extra: true }, { ...report, scan_ref: { ...scanRef, scan_id: 'scn_' + '2'.repeat(26) } },
    { ...report, usage: { distributed: true } },
    { ...report, component_decisions: [{ ...item, waiver: null, waived: true, decision: 'WAIVED' }] },
    { ...report, non_waivable_blocks: [{ code: 'SPDX_TEXT_CONFLICT', resource_id: null, file_path: 'LICENSE',
      license_id: null, rationale: '原文冲突', waivable: true }] },
  ]) assert.throws(() => s.decodePolicyEvaluation(bad, scanId));
});

test('TASK61 policy registry and exported waivers reject inconsistent IDs, evidence fields and digests', () => {
  const s = service();
  const registry = { schema_version: 'openguard-policy-registry/1', active_version_id: policyId, versions: [version] };
  assert.equal(s.decodePolicies(registry).versions[0].policy.policy_id, 'team');
  assert.throws(() => s.decodePolicies({ ...registry, active_version_id: null }));
  assert.throws(() => s.decodePolicies({ ...registry, versions: [{ ...version, policy_sha256: 'wrong' }] }));
  assert.equal(s.decodeWaiverExport(exported).waivers[0].scope.usage.distributed, true);
  assert.throws(() => s.decodeWaiverExport({ ...exported, waivers: [{ ...exported.waivers[0], scope: { ...scope, usage: { modified: true } } }] }));
  assert.throws(() => s.decodeWaiverExport({ ...exported, bundle_sha256: 'abcd' }));
});

test('TASK61 only actionable components with complete coordinates can prefill the exact waiver scope', () => {
  const s = service();
  assert.deepEqual(JSON.parse(JSON.stringify(s.waiverScopeFor(item, usage))), scope);
  for (const change of [{ version: null }, { declared_license: null }, { decision: 'PASS' }, { decision: 'WAIVED' }]) {
    assert.equal(s.waiverScopeFor({ ...item, ...change }, usage), null);
  }
});

test('TASK61 switch, reload and failure clear stale policy evaluation immediately', () => {
  const s = service();
  const ready = { evaluation: report, loading: false, error: null };
  assert.equal(s.evaluationLoading(ready).evaluation, null);
  const failed = s.evaluationFailed(ready, '读取失败');
  assert.equal(failed.evaluation, null);
  assert.equal(failed.error, '读取失败');
});

test('TASK61 waiver history retains ordered events and rejects broken event shapes', () => {
  const s = service();
  const request = { event_id: 'wev_1', seq: 1, action: 'REQUEST', actor: 'dev', comment: '理由', occurred_at: date, event_sha256: hash };
  const decision = { ...request, event_id: 'wev_2', seq: 2, action: 'APPROVE', actor: 'reviewer' };
  const row = { waiver_id: waiverId, scan_id: scanId, scope, requester: 'dev', approver: 'reviewer', reason: '理由',
    expires_at: '2026-12-30T00:00:00Z', created_at: date, updated_at: date, status: 'APPROVED', record_sha256: hash, events: [request, decision] };
  const list = { schema_version: 'openguard-waiver-registry/1', items: [row], total: 1 };
  assert.equal(s.decodeWaivers(list).items[0].events[1].actor, 'reviewer');
  assert.throws(() => s.decodeWaivers({ ...list, items: [{ ...row, events: [decision, request] }] }));
  assert.throws(() => s.decodeWaivers({ ...list, items: [{ ...row, status: 'REWRITTEN' }] }));
});

test('TASK61 wire transport applies authentication and POST CSRF and preserves exported JSON bytes', async () => {
  const app = runtime({ VITE_ACCOUNT_AUTH: '1' });
  app.shared.Headers = Headers;
  const requests = [];
  const token = 'TEST_ONLY_CSRF_'.repeat(3);
  const originalJson = JSON.stringify(exported);
  app.setFetch(async (url, options) => {
    requests.push({ url, options });
    if (url.endsWith('/auth/session')) return Response.json({ user: { id: 'local_test', username: 'reviewer' }, csrf_token: token });
    if (url.endsWith('/waivers/export')) return new Response(originalJson, { headers: { 'Content-Type': 'application/json' } });
    return Response.json(version, { status: 201 });
  });
  const api = app.load('services/policyGovernance.ts');
  await app.load('services/auth.ts').readAccountSession();
  const draft = JSON.stringify(policy, null, 2);
  await api.createPolicy(draft, 'reviewer');
  const write = requests.at(-1);
  assert.equal(write.url, '/api/v1/policies');
  assert.equal(write.options.method, 'POST');
  assert.equal(write.options.credentials, 'same-origin');
  assert.equal(write.options.headers.get('X-CSRF-Token'), token);
  assert.deepEqual(JSON.parse(write.options.body), { policy, created_by: 'reviewer', activate: false });
  assert.equal(await api.exportWaivers(new AbortController().signal), originalJson);
  assert.equal(requests.at(-1).url, '/api/v1/waivers/export');
});

test('TASK61 policy comparison shows baseline and evidence after waiver and preserves hard blocks', () => {
  const app = runtime();
  const source = readFileSync(new URL('../src/components/PolicyGovernancePanel.tsx', import.meta.url), 'utf8');
  const module = { exports: {} };
  const require = createRequire(import.meta.url);
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022,
  } }).outputText, { module, exports: module.exports, require: id => {
    if (id === '../services/licenseCompatibility') return app.load('services/licenseCompatibility.ts');
    if (id === '../services/policyGovernance') return app.load('services/policyGovernance.ts');
    if (id === '../services/workbenchAttachment') return app.load('services/workbenchAttachment.ts');
    if (id === './ScanEvidenceDrawer') return {
      EvidenceIds: ({ ids, open }) => React.createElement('span', {},
        ids.map(id => React.createElement('button', { key: id, onClick: () => open(id) }, id))),
    };
    if (['./PolicyRuleEditor', './PolicyAuditTimeline', './ui'].includes(id) || id.endsWith('.css')) return {};
    return require(id);
  } });
  const blocked = { code: 'SPDX_TEXT_CONFLICT', waivable: false, resource_id: item.resource_id,
    file_path: 'LICENSE', license_id: 'MIT', rationale: '许可证原文冲突' };
  const view = (value) => renderToStaticMarkup(React.createElement(module.exports.PolicyEvaluationView,
    { report: value, busy: false, onApply() {}, openEvidence() {} }));
  const active = view(report);
  for (const term of ['data-policy-overall="BLOCKED"', '不兼容', '申请豁免', item.evidence_ids[0], item.baseline_rule_id]) assert.ok(active.includes(term), term);
  const hard = view({ ...report, non_waivable_blocks: [blocked] });
  assert.match(hard, /不可豁免/);
  assert.doesNotMatch(hard, /申请豁免/);
  const accepted = view({ ...report, overall_decision: 'WAIVED', component_decisions: [{ ...item, decision: 'WAIVED',
    waived: true, waiver: { waiver_id: waiverId, requester: 'requester', approver: 'reviewer', reason: '限时许可', expires_at: date } }] });
  for (const term of ['data-policy-decision="WAIVED"', 'reviewer', '限时许可', item.evidence_ids[0], item.baseline_rule_id]) assert.ok(accepted.includes(term), term);
});
