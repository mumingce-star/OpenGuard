import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import { runtime } from './runtime.mjs';

const pinned = '1f06e78daa106e898ca81ea309d3a1ceaed6e4836c4d0c82892d81a32260acbe';
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
function bindCapture(bytes, mode, producerDigest) {
  assert.ok(['sealed', 'live'].includes(mode));
  const expected = mode === 'sealed' ? pinned : producerDigest;
  if (mode === 'sealed') assert.equal(bytes.length, 172797);
  assert.match(expected ?? '', /^[0-9a-f]{64}$/, 'A canonical producer digest is required');
  assert.equal(digest(bytes), expected, 'Capture SHA-256 differs from its producer digest');
  return JSON.parse(bytes);
}
assert.ok(process.env.OPENGUARD_V34_CAPTURE, 'Provide OPENGUARD_V34_CAPTURE');
const raw = readFileSync(process.env.OPENGUARD_V34_CAPTURE);
const capture = bindCapture(raw, process.env.OPENGUARD_V34_CAPTURE_MODE ?? 'sealed', process.env.OPENGUARD_V34_CAPTURE_SHA256);
assert.equal(capture.schema_version, 'openguard-task92-asgi-capture/1');
assert.equal(capture.transport, 'LocalAccountGateway ASGI');
assert.equal(capture.data_scope, 'TEST_ONLY');

const source = new URL('../src/', import.meta.url);
const loadText = name => readFileSync(new URL(name, source), 'utf8');
const harness = runtime();
harness.shared.TextEncoder = TextEncoder;
const ai = harness.load('services/aiCompliance.ts');
const policies = harness.load('services/policyGovernance.ts');
const sbom = harness.load('services/sbomExport.ts');
const sarif = harness.load('services/sarifExport.ts');
const rows = capture.responses;
const overview = rows.local_ai_overview.body;
const catalog = rows.license_catalog.body;
const scanId = overview.scan_id;

for (const [label, producerDigest] of [
  ['wrong digest', '0'.repeat(64)], ['missing digest', undefined], ['noncanonical digest', digest(raw).toUpperCase()],
]) test('live capture rejects ' + label, () => {
  assert.throws(() => bindCapture(raw, 'live', producerDigest), /producer digest/);
  assert.equal(bindCapture(raw, 'live', digest(raw)).data_scope, 'TEST_ONLY');
});

const sampleNames = [
  'local_ai_overview', 'dataset_page', 'high_risk_page', 'license_catalog',
  'resolve_llama2_use', 'resolve_llama32_use', 'resolve_unsupported', 'organization_policy_evaluation',
  'ai_bom_cyclonedx', 'ai_bom_spdx', 'ai_sarif', 'software_bom_cyclonedx', 'software_bom_spdx',
  'software_only_overview', 'software_only_policy',
];
assert.deepEqual(Object.keys(rows).sort(), [...sampleNames].sort());

function checkExports(name, reply) {
  const format = name.endsWith('_cyclonedx') ? 'cyclonedx' : 'spdx';
  const body = sbom.validateSbomPayload(format, reply.body);
  assert.match(reply.headers['content-digest'], /^sha-256=:[A-Za-z0-9+/]{43}=:/);
  assert.match(reply.headers.etag, /^"sha256:[0-9a-f]{64}"$/);
  const assets = format === 'cyclonedx'
    ? body.components.filter(item => ['machine-learning-model', 'data'].includes(item.type))
    : body.packages.filter(item => item.primaryPackagePurpose === 'OTHER');
  if (name.startsWith('software_')) {
    assert.equal(assets.length, 0);
    return;
  }
  assert.equal(assets.length, 5);
  const readProperty = (item, property) => format === 'cyclonedx'
    ? item.properties.find(row => row.name === property)?.value
    : JSON.parse(item.comment)[property];
  assert.equal(assets.filter(item => readProperty(item, 'openguard:ai:asset_type') === 'dataset').length, 1);
  const adapter = assets.find(item => item.name === 'org/adapter');
  const refs = JSON.parse(readProperty(adapter, 'openguard:ai:lineage'));
  assert.deepEqual(refs.map(row => row.kind), ['derived_from', 'trained_on']);
  for (const row of refs) {
    assert.ok(row.evidence_ids.length);
    const record = format === 'cyclonedx'
      ? body.dependencies.some(dep => dep.ref === adapter['bom-ref'] && dep.dependsOn.includes(row.target_id))
      : body.relationships.some(dep => dep.spdxElementId === adapter.SPDXID && dep.relatedSpdxElement === row.target_id && dep.relationshipType === 'DEPENDS_ON');
    assert.ok(record, 'Native edge matches structured lineage');
  }
  const unknown = assets.find(item => item.name === 'org/mixed');
  assert.equal(readProperty(unknown, 'openguard:ai:license'), undefined);
  if (format === 'spdx') assert.equal(unknown.licenseDeclared, 'NOASSERTION');
}

for (const name of sampleNames) test('replay TASK92 ASGI ' + name, async () => {
  const reply = rows[name];
  assert.equal(reply.status, 200);
  const id = reply.path.split('/')[4];
  assert.equal(reply.method, name.startsWith('resolve_') ? 'POST' : 'GET');
  if (name.includes('_bom_')) return checkExports(name, reply);
  if (name === 'ai_sarif') {
    const run = sarif.decodeSarif(reply.body, false);
    for (const rule of ['AI_ASSET_POLICY_DENY', 'AI_LICENSE_CONFLICT', 'AI_LINEAGE_LICENSE_MISMATCH']) {
      assert.ok(run.findings.some(row => row.ruleId === rule));
    }
    return;
  }
  if (name.endsWith('_policy') || name.endsWith('_evaluation')) {
    const value = policies.decodePolicyEvaluation(reply.body, id);
    assert.equal(Object.hasOwn(value, 'ai_asset_decisions'), name.startsWith('organization'));
    if (value.ai_asset_decisions) {
      assert.equal(value.overall_decision, 'BLOCKED');
      assert.ok(value.ai_asset_decisions.every(row => row.waivable === false));
      for (const code of ['AI_LICENSE_CONFLICT', 'AI_ASSET_POLICY_DENY']) {
        assert.ok(value.ai_asset_decisions.some(row => row.decision === 'BLOCKED' && row.block_codes.includes(code)));
      }
    }
    return;
  }
  if (name === 'license_catalog') {
    harness.setFetch(async url => {
      assert.equal(url, reply.path);
      return Response.json(reply.body);
    });
    const value = await ai.readAiLicenseCatalog();
    assert.equal(value.total_rules, 20);
    const rules = new Map(value.rules.map(row => [row.id, row]));
    assert.match(rules.get('Llama-2-Community').clauses.derivative_and_retraining.note, /1\.b\.v/);
    for (const release of ['3.1', '3.2', '3.3']) {
      assert.equal(rules.get('Llama-' + release + '-Community').clauses.derivative_and_retraining.condition, 'distribution_naming_condition');
    }
    assert.match(JSON.stringify(rules.get('Llama-3.2-Community').clauses), /欧盟/);
    return;
  }
  if (name.startsWith('resolve_')) {
    const value = ai.decodeAiLicenseResolution(reply.body);
    assert.equal(value.risk_level, name === 'resolve_llama2_use' ? 'high' : 'review_required');
    assert.equal(value.usage.commercial, null);
    assert.equal(value.rules_matched === null, name === 'resolve_unsupported');
    if (name === 'resolve_unsupported') assert.equal(value.resolved_license, 'UNKNOWN');
    return;
  }
  const value = ai.decodeAiCompliancePage(reply.body, id, reply.query);
  if (name === 'local_ai_overview') {
    assert.deepEqual(value.summary, { total_assets: 5, assets_with_license: 3, license_conflicts: 1,
      undeclared_licenses: 1, lineage_mismatches: 2, high_risk_assets: 3, assets_with_coverage_gaps: 0 });
    assert.equal(value.lineage_edges.length, 2);
    const conflict = value.assets.find(row => row.conflicts.length);
    assert.equal(conflict.resolved_license, 'UNKNOWN');
    assert.equal(new Set(conflict.conflicts[0].parties.map(row => row.source_format)).size, 3);
  } else if (name === 'dataset_page') {
    assert.equal(value.assets.length, 1);
    assert.equal(value.assets[0].asset_type, 'dataset');
  } else if (name === 'high_risk_page') {
    assert.equal(value.offset, 1);
    assert.equal(value.filtered_total, 3);
    assert.ok(value.assets.every(row => row.risk_level === 'high'));
  } else assert.equal(value.summary.total_assets, 0);
});

test('projection rejects poisoned identity, fields, proof and relation data', () => {
  for (const edit of [
    value => value.scan_id = 'foreign', value => value.offset = 1,
    value => value.summary.total_assets = 0, value => value.assets.reverse(),
    value => value.assets[0].resolved_license = 'UNKNOWN',
    value => value.assets[0].evidence[0].locator = '../license.txt',
    value => value.assets[0].evidence[0].sha256 = 'short',
    value => value.assets[0].evidence[0].start_line = -1,
    value => value.assets[0].license_claims[0].raw_value = 'substitute',
    value => value.assets.find(item => item.conflicts.length).conflicts[0].non_waivable = false,
    value => value.lineage_edges[0].target_type = 'dataset',
    value => value.lineage_edges[0].evidence_ids = ['foreign-proof'],
    value => value.lineage_mismatches[0].upstream_license = 'UNKNOWN',
    value => value.assets[0].rules_matched.reference.url = 'data:text/plain,unexpected',
  ]) {
    const changed = structuredClone(overview);
    edit(changed);
    assert.throws(() => ai.decodeAiCompliancePage(changed, scanId));
  }
});

test('server query trims text, omits empties, and rejects abnormal pagination before transport', async () => {
  const calls = [];
  harness.setFetch(async url => {
    const params = new URL(url, 'http://loopback.invalid').searchParams;
    calls.push(params);
    return Response.json(params.has('q') ? { ...overview, filtered_total: 1,
      assets: overview.assets.filter(item => item.name === 'org/corpus'), lineage_edges: [], lineage_mismatches: [] } : overview);
  });
  await ai.readAiCompliance(scanId, { q: '   ' });
  assert.equal(calls[0].has('q'), false);
  const searched = await ai.readAiCompliance(scanId, { q: '  corp  ' });
  assert.equal(searched.filtered_total, 1);
  assert.equal(searched.assets[0].name, 'org/corpus');
  assert.equal(calls[1].get('q'), 'corp');
  for (const options of [{ limit: 0 }, { limit: 101 }, { offset: -1 }, { offset: 0.5 }, { risk_level: 'unknown' },
    { asset_type: 'api' }, { q: '界'.repeat(201) }]) await assert.rejects(ai.readAiCompliance(scanId, options));
  assert.equal(calls.length, 2);
});

test('status codes, stale session and origin errors use actionable copy', () => {
  const { ApiError } = harness.load('services/scans.ts');
  for (const [status, expected] of [[400, /筛选/], [401, /登录/], [403, /当前账户/], [404, /扫描历史/],
    [409, /扫描进度/], [413, /输入过大/], [422, /用途/], [429, /一分钟/], [503, /暂不可用/]]) {
    assert.match(ai.aiComplianceError(new ApiError(status, 'wire detail')), expected);
  }
  for (const code of ['auth_csrf_rejected', 'origin_rejected']) {
    const failure = new ApiError(403, 'wire detail', code);
    assert.ok(ai.needsAiSessionRefresh(failure));
    assert.match(ai.aiComplianceError(failure), /刷新会话/);
  }
  assert.equal(ai.needsAiSessionRefresh(new ApiError(403, 'other')), false);
});

test('CSRF rejection refreshes the same session then waits for explicit three-state submission', async () => {
  const rt = runtime({ VITE_ACCOUNT_AUTH: '1' });
  const service = rt.load('services/aiCompliance.ts');
  const session = rt.load('services/auth.ts');
  const seen = [];
  const choices = { commercial: null, training: true, distributed: false, redistributed_assets: null };
  const original = rows.resolve_llama2_use.body;
  let reads = 0;
  rt.setFetch(async (url, init) => {
    seen.push([url, init.method]);
    if (url.endsWith('/auth/session')) {
      reads++;
      return Response.json({ csrf_token: String(reads).repeat(28), user: { id: 'acct_demo', username: 'tester' } });
    }
    assert.ok(url.endsWith('/ai-licenses/resolve'));
    assert.deepEqual(JSON.parse(init.body), { license: 'llama2', usage: choices });
    assert.equal(init.credentials, 'same-origin');
    assert.equal(init.headers.get('Content-Type'), 'application/json');
    assert.equal(init.headers.get('X-CSRF-Token'), String(reads).repeat(28));
    return reads === 1 ? Response.json({ error: { code: 'auth_csrf_rejected' } }, { status: 403 })
      : Response.json({ ...original, usage: choices });
  });
  await session.readAccountSession();
  await assert.rejects(service.resolveAiLicense('llama2', choices), service.needsAiSessionRefresh);
  assert.ok(await service.refreshAiLicenseSession());
  assert.deepEqual(seen.map(row => row[1]), ['GET', 'POST', 'GET']);
  assert.deepEqual((await service.resolveAiLicense('  llama2  ', choices)).usage, choices);
  assert.deepEqual(seen.map(row => row[1]), ['GET', 'POST', 'GET', 'POST']);
  assert.throws(() => service.decodeAiLicenseResolution({ ...original, usage: { ...choices, commercial: false } }, choices));
  await assert.rejects(service.resolveAiLicense('llama2', { ...choices, commercial: 'false' }));
});

test('AI catalog rejects falsely pinned rules, missing dimensions and cross-rule aliases', async () => {
  for (const edit of [
    value => value.total_rules = 19,
    value => value.file_sha256 = 'short',
    value => value.formal_effect = 'binding',
    value => delete value.rules[0].clauses.use_restrictions_rail_aup,
    value => value.rules[1].aliases.push(value.rules[0].id),
  ]) {
    const changed = structuredClone(catalog);
    edit(changed);
    assert.throws(() => ai.decodeAiLicenseCatalog(changed));
  }
  harness.setFetch(async () => Response.json({ ...catalog, rules_sha256: 'c'.repeat(64) }));
  await assert.rejects(ai.readAiLicenseCatalog());
});

test('organization policy retains old serialization and validates optional AI selectors and verdicts', () => {
  const { buildPolicyJson } = harness.load('services/policyBuilder.ts');
  const draft = { id: 'guard', name: 'Guard', version: '1', description: '', targetLicense: '', rules: [], overrides: [] };
  const legacy = { schema_version: 'openguard-policy/1', policy_id: 'guard', name: 'Guard', version: '1',
    description: null, default_target_license: null, rules: [], package_overrides: [] };
  assert.equal(buildPolicyJson(draft), JSON.stringify(legacy, null, 2));
  assert.equal(buildPolicyJson({ ...draft, aiRules: [] }), buildPolicyJson(draft));
  assert.deepEqual(JSON.parse(JSON.stringify(policies.decodeOrganizationPolicy(legacy))), legacy);
  const selected = { key: 1, id: 'record-check', action: 'deny', rationale: '核对证据', licenseIds: ['CC-BY-NC-4.0'], riskTags: ['non_commercial'] };
  const next = JSON.parse(buildPolicyJson({ ...draft, aiRules: [selected] }));
  assert.equal(next.ai_asset_rules[0].rule_id, 'record-check');
  assert.deepEqual(JSON.parse(JSON.stringify(policies.decodeOrganizationPolicy(next).ai_asset_rules[0])), next.ai_asset_rules[0]);
  for (const extra of [{ risk_tags: [], license_ids: [] }, { risk_tags: ['unregistered'] }, { license_ids: ['UNKNOWN'] }, { extra_field: true }]) {
    assert.throws(() => policies.decodeOrganizationPolicy({ ...next, ai_asset_rules: [{ ...next.ai_asset_rules[0], ...extra }] }));
  }
  for (const patch of [{ waivable: true }, { decision: 'PASS', declared_license: 'UNKNOWN' }, { matched_rule_ids: ['dup', 'dup'] }]) {
    const body = structuredClone(rows.organization_policy_evaluation.body);
    Object.assign(body.ai_asset_decisions[0], patch);
    assert.throws(() => policies.decodePolicyEvaluation(body, scanId));
  }
});

const require = createRequire(import.meta.url);
function renderModule(path, injected = {}) {
  const project = fileURLToPath(source);
  const modules = new Map();
  function load(file) {
    if (file.endsWith('.css')) return {};
    if (modules.has(file)) return modules.get(file);
    const ext = /\.(ts|tsx)$/.test(file) ? file : file + '.tsx';
    const sourceText = readFileSync(ext, 'utf8');
    const code = ts.transpileModule(sourceText.replaceAll('import.meta.env', '{}'), { compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
    } }).outputText;
    const module = { exports: {} };
    modules.set(file, module.exports);
    vm.runInNewContext(code, { module, exports: module.exports, require(name) {
      if (Object.hasOwn(injected, name)) return injected[name];
      if (name.startsWith('.') && name.endsWith('.css')) return {};
      if (name.startsWith('../services/') || name.startsWith('../hooks/') || name.startsWith('../types/')) {
        if (name === '../hooks/useDebouncedText') return { useDebouncedText: value => value };
        return harness.load(name.slice(3) + '.ts');
      }
      if (name.startsWith('.')) return load(resolve(dirname(ext), name));
      return require(name);
    }, console, crypto: globalThis.crypto, AbortController, URL, URLSearchParams }, { filename: ext });
    return module.exports;
  }
  return load(resolve(project, path));
}

test('rendered assets report trusted declarations, explicit lineage, coverage and quarantined remote text', () => {
  const page = structuredClone(overview);
  const onlyReference = page.assets.find(row => row.lineage_status === 'undeclared' && row.root_path === null);
  const fact = { ...page.assets[0].evidence[0], evidence_id: 'record-gap', field: 'coverage_gap', value: 'truncated' };
  onlyReference.evidence.push(fact);
  onlyReference.coverage_gaps.push(fact);
  onlyReference.remote_observation_status = 'unverified';
  onlyReference.remote_unverified_observations = [{ label: '远端观测声明（待核验）', observation: { label: '<b>observed</b>', license: 'MIT' } }];
  page.summary.assets_with_coverage_gaps = 1;
  page.limit = 10;
  const unresolved = { ...page.lineage_edges[0], target_asset_id: null, target_ref: 'source-outside-page' };
  page.lineage_edges.push(unresolved);
  ai.decodeAiCompliancePage(page, scanId, { limit: 10 });
  const request = JSON.stringify([scanId, { q: '', limit: 10, offset: 0 }, 0]);
  let index = 0;
  const react = { ...React, useEffect() {}, useMemo: build => build(), useState(value) {
    return [++index === 7 ? { request, page } : value, () => {}];
  } };
  const ui = { SearchGlyph: () => null, LoadingDots: () => null, ReadFailure: () => null };
  const { AiComplianceWorkbench } = renderModule('components/AiComplianceWorkbench.tsx', { react, './ui': ui });
  const html = renderToStaticMarkup(React.createElement(AiComplianceWorkbench, { scan: { id: scanId, resources: [] }, openResource() {} }));
  for (const text of ['AI_LICENSE_CONFLICT', '不可豁免', 'AI_LINEAGE_LICENSE_MISMATCH', 'derived_from', 'trained_on',
    'source-outside-page', '未声明关联', '覆盖缺口', '远端观测声明（待核验）', '&lt;b&gt;observed&lt;/b&gt;', 'UNKNOWN']) {
    assert.ok(html.includes(text), text);
  }
  assert.doesNotMatch(html, /<b>observed<\/b>/);
  assert.ok(html.includes('data-ai-license="">UNKNOWN'));
  assert.match(loadText('pages/Resources.tsx'), /view === "ai-compliance"/);
});

test('overview keeps the three legacy child positions and independent AI summary', () => {
  const shim = { canExportSbom: () => true, sbomDownloadUrl: () => '/download' };
  const panel = renderModule('pages/Overview.tsx', {
    '../services/sbomExport': shim, '../services/sarifExport': { canExportSarif: () => false },
    '../components/AiComplianceDetails': { AiSummaryFacts: () => null },
    '../components/ui': {}, '../components/WorkbenchCharts': {}, '../components/DecisionBrief': {},
    '../components/AutomaticProjectAssessment': {}, '../components/SarifInspectorDrawer': {},
    '../components/ScanModeNotice': {},
  });
  const scan = { id: scanId, mode: 'api', status: 'completed' };
  const summary = panel.OverviewScanSummary({ scan, go() {} });
  assert.equal(summary.props.children.length, 3);
  assert.equal(summary.props.children[0].props.title, '策略判定');
  assert.equal(summary.props.children[1].props.title, '许可证兼容性');
  assert.match(summary.props.children[2].props.className, /export-card/);
  const projected = panel.OverviewAiComplianceSummary({ scan, go() {} });
  assert.equal(projected.props['aria-label'], 'AI 资产合规摘要');
  const copy = loadText('pages/Overview.tsx');
  assert.match(copy, /<OverviewScanSummary scan=\{scan\} go=\{go\} \/>[\s\S]*?<OverviewAiComplianceSummary/);
});
