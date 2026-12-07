import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import ts from 'typescript';
import { renderToStaticMarkup } from 'react-dom/server';
import { runtime } from './runtime.mjs';

const scan = 'scn_' + '1'.repeat(26), assessment = 'asm_test', snapshot = 'rptv2_test';
const h = 'a'.repeat(64), date = '2026-12-01T00:00:00Z', policyVersion = 'pol_5d9f72af-67ef-4a30-91ba-1cc2051db8ac';
const governanceSchema = 'openguard-report-v2-governance-snapshot/1', dependencySchema = 'openguard-report-v2-dependency-evidence/1';
const path = `/api/v1/scans/${scan}/assessments/${assessment}/report-v2/${snapshot}`;
const usage = { commercial: false, distributed: true, modified: false, network_service: false };

function observation(scanRef, assessmentRef) {
  const counts = { COMPATIBLE: 0, CONDITIONAL: 0, REVIEW_REQUIRED: 0, INCOMPATIBLE: 0, UNKNOWN: 0 };
  return {
    schema_version: governanceSchema, scan_ref: { ...scanRef }, assessment_ref: { ...assessmentRef }, captured_at: date, usage,
    root_license_checks: [{ file_path: 'LICENSE', sha256: h, text_license: 'MIT', copyleft_family: null,
      root_package_id: null, declared_license: 'MIT', spdx_text_conflict: false, support_state: 'UNKNOWN' }],
    license_compatibility: {
      schema_version: 'openguard-license-compatibility/1', rule_version: 'license-compatibility-matrix/1',
      supported_targets: ['MIT'], target: { license: 'MIT', source: 'root_package', status: 'RESOLVED', root_component_id: null, gaps: [] },
      usage, summary: { overall_status: 'UNKNOWN', dependency_count: 0, unique_license_count: 0, target_counts: counts,
        pairwise_counts: counts, compatible_count: 0, conditional_count: 0, review_required_count: 0, incompatible_count: 0, unknown_count: 0 },
      matrix: { licenses: [], cells: [], truncated: false }, target_assessments: [], pairwise_conflicts: [], limitations: [],
      formal_effect: 'none', model_calls: 0,
    },
    policy_evaluation: {
      schema_version: 'openguard-policy-evaluation/1', usage, mode: 'none', policy_ref: null, waivers_ref: null,
      evaluated_at: null, overall_decision: 'UNKNOWN', counts: { PASS: 0, REVIEW_REQUIRED: 0, BLOCKED: 0, WAIVED: 0, UNKNOWN: 0 },
      non_waivable_blocks: [], component_decisions: [], pairwise_decisions: [], ignored_waivers: [], limitations: [],
      formal_effect: 'none', model_calls: 0,
    },
    governance_provenance: { policy_source: 'none', policy_version_id: null, policy_sha256: null, policy_title: null,
      requested_target_license: null, applied_waiver_ids: [], ignored_waiver_ids: [], waiver_snapshot_count: 0,
      waiver_audit: [], immutability_note: '此归档固定了创建时的兼容矩阵、组织策略版本与豁免快照。后续策略变更、豁免撤回或到期均不改变本报告。' },
  };
}

function document() {
  const scanRef = { scan_id: scan, status: 'completed', revision: null, registry_revision: 1, facts_hash: h, input_hash: h, inventory_hash: h };
  const assessmentRef = { assessment_id: assessment, version: 1, scan_id: scan, facts_hash: h, usage_hash: h, rule_version: 'v1', formal: true };
  const content = observation(scanRef, assessmentRef);
  const descriptors = [
    { authority: 'scan_facts', content: { id: scan, status: 'completed' } },
    { authority: 'formal_assessment', content: { id: assessment, scan_id: scan, version: 1, facts_hash: h, formal: true } },
    { authority: 'workflow', content: { tasks: [] } }, { authority: 'ai_explanation', content: {} },
    { authority: 'observation', title: '依赖证据', schema_version: dependencySchema, content: { schema_version: dependencySchema,
      scan_ref: scanRef, coverage: 'unknown', total: 0, returned: 0, incomplete: false, items: [] } },
    { authority: 'observation', title: '兼容矩阵与组织策略审计', schema_version: governanceSchema, content },
  ];
  return { schema_version: '1.2', created_at: date, generator_version: 'report-v2/1.2', snapshot_id: snapshot,
    binding: { scan_ref: scanRef, assessment_ref: assessmentRef, notice_refs: [], task_refs: [], algorithm_refs: [] }, provenance: {},
    sections: descriptors.map((s, i) => ({ schema_version: '1.0', source_ids: [scan], content_hash: h,
      snapshot_ref: `${path}?format=json#/sections/${i}/content`, ...s })) };
}

function envelope() {
  const doc = document();
  return { ...doc, content_hash: h, sections: doc.sections.map(({ content, ...rest }) => rest),
    artifacts: ['json', 'html'].map(format => ({ format, content_hash: h, size_bytes: 1024, href: `${path}?format=${format}` })) };
}

const service = runtime().load('services/reportV2.ts');
test('1.2 validates and classifies precisely one stored governance and dependency observation', () => {
  assert.equal(service.validateReportSnapshot(envelope(), scan, assessment).schema_version, '1.2');
  const saved = document(), original = JSON.stringify(saved);
  const groups = service.classifyReportObservations(service.validateReportDocument(saved, scan, assessment, snapshot));
  assert.equal(groups.governance.content.policy_evaluation.overall_decision, 'UNKNOWN');
  assert.equal(groups.dependency.content.scan_ref.scan_id, scan);
  assert.equal(JSON.stringify(saved), original);
});

test('applied six-field waiver remains inspectable in the frozen snapshot and cross-wired audit rows are rejected', () => {
  const doc = document(), saved = doc.sections.at(-1).content, policy = saved.policy_evaluation;
  const id = 'wav_129add19-cea6-41b8-8c84-f5055c11f86f';
  const grant = { waiver_id: id, requester: 'dev', approver: 'reviewer', reason: '复核后批准', expires_at: '2026-12-10T00:00:00Z' };
  const identity = { resource_id: 'cmp_a', ecosystem: 'npm', name: 'pkg', version: '1.0.0', declared_license: 'GPL-3.0-only', evidence_ids: ['evd_a'] };
  const compat = saved.license_compatibility;
  Object.assign(compat.summary, { overall_status: 'INCOMPATIBLE', dependency_count: 1, unique_license_count: 1, incompatible_count: 1 });
  compat.summary.target_counts = { ...compat.summary.target_counts, INCOMPATIBLE: 1 };
  compat.target_assessments = [{ ...identity, status: 'INCOMPATIBLE', rule_id: 'compat', rationale: '用途冲突', obligations: [], chosen_branch: null }];
  compat.matrix = { licenses: ['GPL-3.0-only'], truncated: false, cells: [{ row: 0, col: 0, status: 'COMPATIBLE', rule_id: 'PAIR-SAME-LICENSE' }] };
  Object.assign(policy, { mode: 'policy_and_waivers', evaluated_at: date, overall_decision: 'WAIVED',
    policy_ref: { version_id: policyVersion, policy_id: 'test', version: '1', name: '测试组织', policy_sha256: h },
    waivers_ref: { waiver_count: 1, active_count: 1, bundle_sha256: h },
    component_decisions: [{ ...identity, baseline_status: 'INCOMPATIBLE', baseline_rule_id: 'compat', baseline_rationale: '用途冲突',
      pre_waiver_decision: 'BLOCKED', decision: 'WAIVED', policy_source: 'license_rule', policy_rule_id: 'rule', policy_rationale: '需审核', waived: true, waiver: grant }] });
  policy.counts.WAIVED = 1;
  Object.assign(saved.governance_provenance, { policy_source: 'active', policy_version_id: policyVersion, policy_sha256: h, policy_title: '测试组织',
    applied_waiver_ids: [id], waiver_snapshot_count: 1,
    waiver_audit: [{ waiver_id: id, status: 'applied', reason: grant.reason, approver: grant.approver, expires_at: grant.expires_at, reason_code: null }] });
  const decoded = service.validateReportDocument(doc, scan, assessment, snapshot);
  assert.equal(service.classifyReportObservations(decoded).governance.content.policy_evaluation.component_decisions[0].baseline_rule_id, 'compat');
  saved.governance_provenance.waiver_audit[0].approver = 'changed';
  assert.throws(() => service.validateReportDocument(doc, scan, assessment, snapshot));
});

test('1.2 rejects absent, duplicate, renamed, foreign or disguised section descriptors', () => {
  for (const change of [
    d => { d.sections.pop(); }, d => { d.sections.splice(4, 1); },
    d => { d.sections.push({ ...d.sections[5], snapshot_ref: path + '?format=json#/sections/6/content' }); },
    d => { d.sections[5].authority = 'workflow'; }, d => { d.sections[5].title = '自定义'; },
    d => { d.sections[5].source_ids = ['another']; }, d => { d.sections[5].source_ids = [scan, scan]; },
    d => { d.sections[5].extra = true; }, d => { d.sections[5].snapshot_ref = path + '?format=json#/sections/1/content'; },
    d => { d.schema_version = '1.1'; }, d => { d.schema_version = '1.0'; }, d => { d.new_field = true; },
  ]) {
    const env = envelope(); change(env); assert.throws(() => service.validateReportSnapshot(env, scan, assessment));
    const doc = document(); change(doc); assert.throws(() => service.validateReportDocument(doc, scan, assessment, snapshot));
  }
});

test('1.2 rejects incompatible capture times, identities, scope, payload shapes and audit records', () => {
  for (const mutate of [
    o => { delete o.governance_provenance; }, o => { o.scan_ref.registry_revision++; }, o => { o.assessment_ref.version++; },
    o => { o.captured_at = '2026-03-01T00:00:00Z'; }, o => { o.usage = { ...usage, commercial: true }; },
    o => { o.policy_evaluation.formal_effect = 'formal'; }, o => { o.policy_evaluation.evaluated_at = '2026-04-01T00:00:00Z'; },
    o => { o.policy_evaluation.scan_ref = o.scan_ref; }, o => { o.license_compatibility.scan_ref = o.scan_ref; },
    o => { o.license_compatibility.matrix.truncated = true; }, o => { o.license_compatibility.matrix.licenses = ['MIT']; },
    o => { o.policy_evaluation.counts.WAIVED = 1; }, o => { o.root_license_checks[0].file_path = '/private/unsafe'; },
    o => { o.root_license_checks[0].sha256 = 'wrong'; }, o => { o.governance_provenance.waiver_snapshot_count++; },
    o => { o.governance_provenance.policy_source = 'active'; }, o => { o.governance_provenance.policy_version_id = policyVersion; },
    o => { o.governance_provenance.applied_waiver_ids = ['unknown']; },
  ]) {
    const doc = document(); mutate(doc.sections[5].content);
    assert.throws(() => service.validateReportDocument(doc, scan, assessment, snapshot));
  }
});

test('report creation sends governance parameters only on explicit 1.2 and isolates retry keys', async () => {
  const r = runtime(), s = r.load('services/reportV2.ts'), bodies = [];
  r.setFetch(async (_url, init) => { bodies.push(JSON.parse(init.body)); return Response.json(envelope()); });
  await s.createReportV2(scan, assessment, 'key', [], [], '1.2', ' MIT ', policyVersion);
  assert.deepEqual(bodies[0], { idempotency_key: 'key', task_refs: [], notice_refs: [], algorithm_refs: [], schema_version: '1.2', target_license: 'MIT', policy_version_id: policyVersion });
  await s.createReportV2(scan, assessment, 'key2', [], [], '1.2', '  ');
  assert.ok(!Object.hasOwn(bodies[1],'target_license'));
  for (const v of [undefined, '1.0', '1.1']) await assert.rejects(s.createReportV2(scan, assessment, 'key', [], [], v, 'MIT'));
  assert.equal(bodies.length, 2);
  const scopes = ['1.0', '1.1', '1.2'].map(v => s.reportCreateKeyScope(v));
  scopes.push(s.reportCreateKeyScope('1.2','MIT'), s.reportCreateKeyScope('1.2','ISC'), s.reportCreateKeyScope('1.2','MIT',policyVersion));
  assert.equal(new Set(scopes).size, scopes.length);
  assert.equal(s.reportCreateKeyScope('1.2',' MIT '), s.reportCreateKeyScope('1.2','MIT'));
});

for (const [status, code, reason, message] of [
  [409, 'not_ready', 'report_v2_1_2_write_disabled', /暂未开放新建治理归档/],
  [400, 'invalid_argument', 'invalid_target_license', /目标许可证无效/],
  [404, 'not_found', 'policy_version_not_found', /找不到所选组织策略版本/],
  [503, 'unavailable', 'report_governance_source_unavailable', /ZIP 根目录的许可证原件.*未暂存或无法核验.*策略来源.*1\.0.*1\.1/],
]) test(`1.2 creation maps ${status} ${reason} and never falls back`, async () => {
  const r = runtime(), s=r.load('services/reportV2.ts'); let calls=0;
  r.setFetch(async()=>{calls++;return Response.json({ error:{code,message:'failed',details:{reason}} },{status});});
  await assert.rejects(s.createReportV2(scan, assessment, 'key', [], [], '1.2'), e => e.status===status && e.reason===reason && message.test(e.message));
  assert.equal(calls,1);
});

test('workbench summary renders archived target, counts, policy identity and governance decision', () => {
  const r=runtime(), m={exports:{}}, require=createRequire(import.meta.url);
  const source=readFileSync(new URL('../src/pages/ReportV2.tsx',import.meta.url),'utf8');
  vm.runInNewContext(ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,jsx:ts.JsxEmit.ReactJSX}}).outputText,
    {...r.shared,module:m,exports:m.exports,require: name => name==='react'||name==='react/jsx-runtime' ? require(name) : name.endsWith('/components/ui')||name.endsWith('/components/ReportSnapshotIndex')?{}:r.load(name.replace(/^\.\.\//,'')+'.ts')});
  const gov=document().sections[5].content;
  const html=renderToStaticMarkup(m.exports.ReportGovernanceSummary({governance:gov}));
  for (const expected of ['归档治理摘要','data-policy-decision="UNKNOWN"','目标许可证','MIT','不兼容','策略阻断','待复核','已豁免','冻结策略版本 ID']) assert.ok(html.includes(expected),expected);
});

const cssText = name => readFileSync(new URL('../src/' + name, import.meta.url), 'utf8');

function ruleBody(sheet, selector) {
  const marker = selector + ' {';
  const start = sheet.indexOf(marker);
  assert.notEqual(start, -1, 'missing CSS rule ' + selector);
  return sheet.slice(start + marker.length, sheet.indexOf('}', start));
}

function property(block, key) {
  const value = block.match(new RegExp('(?:^|;)\\s*' + key + '\\s*:\\s*([^;]+)'));
  assert.ok(value, 'missing ' + key);
  return value[1].trim();
}

function contrast(first, second) {
  function luminance(color) {
    assert.match(color, /^#[\da-f]{6}$/i);
    const linear = color.slice(1).match(/../g).map(hex => {
      const v = parseInt(hex, 16) / 255;
      return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
    });
    return linear[0] * .2126 + linear[1] * .7152 + linear[2] * .0722;
  }
  const a = luminance(first), b = luminance(second);
  return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
}

const summary = '.og-archive-page .og-archive-governance';
test('default governance strip gives its heading, decision, values and labels 4.5:1 contrast', () => {
  const sheet = cssText('pages/reportArchive.css');
  const bg = property(ruleBody(sheet, '.og-archive-governance'), 'background');
  for (const fields of [':is(h3, p, strong, dd)', 'dt']) {
    assert.ok(contrast(property(ruleBody(sheet, summary + ' ' + fields), 'color'), bg) >= 4.5, fields);
  }
});

test('light governance strip uses workspace tokens and readable colors in both workspace palettes', () => {
  const sheet = cssText('styles/workbench-light.css');
  const shell = '.og-app.og-ui-refined.og-workspace-light';
  const selector = shell + ' ' + summary;
  const label = property(ruleBody(sheet, selector + ' dt'), 'color');
  const text = property(ruleBody(sheet, selector + ' :is(h3, p, strong, dd)'), 'color');
  const strip = ruleBody(sheet, selector), bg = property(strip, 'background');
  assert.equal(property(strip, 'border-color'), 'var(--og-accent)');
  assert.equal(bg, 'var(--og-green-soft)');
  assert.equal(text, 'var(--og-text)');
  assert.equal(label, 'var(--og-accent)');
  for (const palette of [ruleBody(sheet, shell), ruleBody(cssText('styles/workspace-v3.css'), shell)]) {
    function resolve(value) {
      const token = /^var\((--[\w-]+)\)$/.exec(value);
      return token ? resolve(property(palette, token[1])) : value;
    }
    for (const ink of [text, label]) assert.ok(contrast(resolve(ink), resolve(bg)) >= 4.5);
  }
});
