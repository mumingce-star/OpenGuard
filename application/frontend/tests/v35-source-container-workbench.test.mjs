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

const pinned = '43eac3f5df4b3dfd6dd984b6438506ea861f44d0cf4b0041a5701234bfe74820';
const digest = bytes => createHash('sha256').update(bytes).digest('hex');

function bindCapture(bytes, mode, producerDigest) {
  assert.ok(['sealed', 'live'].includes(mode));
  const expected = mode === 'sealed' ? pinned : producerDigest;
  if (mode === 'sealed') assert.equal(bytes.length, 143350);
  assert.match(expected ?? '', /^[0-9a-f]{64}$/, 'A canonical producer digest is required');
  assert.equal(digest(bytes), expected, 'Capture SHA-256 differs from its producer digest');
  return JSON.parse(bytes);
}

assert.ok(process.env.OPENGUARD_V35_CAPTURE, 'Provide OPENGUARD_V35_CAPTURE');
const raw = readFileSync(process.env.OPENGUARD_V35_CAPTURE);
const capture = bindCapture(raw, process.env.OPENGUARD_V35_CAPTURE_MODE ?? 'sealed', process.env.OPENGUARD_V35_CAPTURE_SHA256);
assert.equal(capture.schema_version, 'openguard-task95-asgi-capture/1');
assert.equal(capture.transport, 'LocalAccountGateway ASGI');
assert.equal(capture.data_scope, 'TEST_ONLY');

const source = new URL('../src/', import.meta.url);
const loadText = name => readFileSync(new URL(name, source), 'utf8');
const harness = runtime();
harness.shared.TextEncoder = TextEncoder;
const v35 = harness.load('services/sourceContainerCompliance.ts');
const policies = harness.load('services/policyGovernance.ts');
const sbom = harness.load('services/sbomExport.ts');
const sarif = harness.load('services/sarifExport.ts');
const rows = capture.responses;
const shOverview = rows.source_headers_overview.body;
const ccOverview = rows.container_compliance_overview.body;
const rulesCatalog = rows.container_rules_catalog.body;
const scanId = shOverview.scan_id;

for (const [label, producerDigest] of [
  ['wrong digest', '0'.repeat(64)],
  ['missing digest', undefined],
  ['noncanonical digest', digest(raw).toUpperCase()],
]) {
  test('live capture rejects ' + label, () => {
    assert.throws(() => bindCapture(raw, 'live', producerDigest), /producer digest/);
    assert.equal(bindCapture(raw, 'live', digest(raw)).data_scope, 'TEST_ONLY');
  });
}

const sampleNames = [
  'source_headers_overview', 'source_headers_conflict_filter', 'source_headers_empty_page',
  'software_only_source_headers', 'container_compliance_overview',
  'container_compliance_dockerfile_filter', 'container_compliance_review_filter',
  'container_dogfooding', 'software_only_container_compliance', 'container_rules_catalog',
  'policy_evaluation_v35', 'container_sbom_cyclonedx', 'container_sbom_spdx',
  'software_sbom_cyclonedx', 'software_sbom_spdx', 'v35_sarif',
];
assert.deepEqual(Object.keys(rows).sort(), [...sampleNames].sort());

function checkContainerSbom(name, reply) {
  const format = name.endsWith('_cyclonedx') ? 'cyclonedx' : 'spdx';
  const body = sbom.validateSbomPayload(format, reply.body);
  const containers = format === 'cyclonedx'
    ? body.components.filter(item => item.type === 'container')
    : body.packages.filter(item => item.primaryPackagePurpose === 'CONTAINER');
  if (name.startsWith('software_')) {
    assert.equal(containers.length, 0);
    return;
  }
  assert.ok(containers.length >= 2);
  const readProp = (item, prop) => format === 'cyclonedx'
    ? item.properties.find(row => row.name === prop)?.value
    : JSON.parse(item.comment)[prop];
  assert.ok(containers.some(item => readProp(item, 'openguard:container:base_family') === 'python'));
  assert.ok(containers.some(item => readProp(item, 'openguard:container:base_family') === 'redis'));
}

for (const name of sampleNames) {
  test('replay TASK95 ASGI ' + name, async () => {
    const reply = rows[name];
    assert.equal(reply.status, 200);
    assert.equal(reply.method, 'GET');
    const id = reply.path.split('/')[4];
    if (name.includes('_sbom_')) return checkContainerSbom(name, reply);
    if (name === 'v35_sarif') {
      const run = sarif.decodeSarif(reply.body, false);
      assert.ok(run.findings.some(row => row.ruleId === 'CONTAINER_BASE_REDISTRIBUTION_NOTICE'));
      assert.ok(run.findings.some(row => row.ruleId === 'CONTAINER_DYNAMIC_SOURCE_GAP'));
      return;
    }
    if (name === 'policy_evaluation_v35') {
      const value = policies.decodePolicyEvaluation(reply.body, id);
      assert.equal(value.overall_decision, 'BLOCKED');
      assert.ok(value.non_waivable_blocks.some(b => b.code === 'SOURCE_HEADER_CONFLICT' && b.waivable === false));
      assert.ok(value.source_header_decisions.some(d => d.block_codes.includes('SOURCE_HEADER_CONFLICT') && d.waivable === false));
      assert.ok(value.source_header_decisions.some(d => d.block_codes.includes('SOURCE_HEADER_POLICY_DENY')));
      assert.ok(value.container_decisions.some(d => d.block_codes.includes('CONTAINER_POLICY_DENY') && d.image_ref === 'ubuntu:latest'));
      assert.ok(value.container_decisions.some(d => d.decision === 'REVIEW_REQUIRED' && d.base_family === 'redis'));
      return;
    }
    if (name === 'container_rules_catalog') {
      harness.setFetch(async url => {
        assert.equal(url, reply.path);
        return Response.json(reply.body);
      });
      const value = await v35.readContainerRulesCatalog();
      assert.equal(value.total_base_image_rules, 13);
      assert.equal(value.total_package_notices, 13);
      assert.ok(value.base_image_rules.some(row => row.family === 'redis' && row.redistribution_risk === 'review_required'));
      assert.ok(value.package_notices.some(row => row.package === 'git' && row.license_hint === 'GPL-2.0-only'));
      return;
    }
    if (name.includes('source_headers')) {
      const value = v35.decodeSourceHeadersPage(reply.body, id, reply.query);
      if (name === 'source_headers_overview') {
        assert.equal(value.summary.total_source_files, 5);
        assert.equal(value.summary.conflict_files, 1);
        assert.equal(value.summary.root_conflict_files, 1);
        assert.equal(value.summary.unknown_files, 1);
        assert.equal(value.summary.missing_header_files, 1);
        assert.ok(value.findings.some(f => f.code === 'SOURCE_HEADER_CONFLICT' && f.non_waivable === true));
      } else if (name === 'source_headers_conflict_filter') {
        assert.equal(value.filtered_total, 1);
        assert.equal(value.files[0].status, 'conflict');
      } else if (name === 'source_headers_empty_page') {
        assert.equal(value.files.length, 0);
      } else {
        assert.equal(value.summary.total_source_files, 0);
      }
      return;
    }
    const value = v35.decodeContainerCompliancePage(reply.body, id, reply.query);
    if (name === 'container_compliance_overview') {
      assert.equal(value.summary.total_manifests, 2);
      assert.equal(value.summary.external_image_count, 4);
      assert.equal(value.summary.unpinned_image_count, 3);
      assert.equal(value.summary.dynamic_gap_count, 1);
    } else if (name === 'container_compliance_dockerfile_filter') {
      assert.ok(value.images.every(item => item.manifest_type === 'dockerfile'));
    } else if (name === 'container_compliance_review_filter') {
      assert.ok(value.images.every(item => item.risk_level === 'review_required'));
    } else if (name === 'container_dogfooding') {
      assert.ok(value.summary.dockerfile_count >= 1);
    } else {
      assert.equal(value.summary.total_manifests, 0);
    }
  });
}

test('source headers and container decoders reject poisoned payloads and tampered rule hashes', () => {
  for (const edit of [
    v => v.scan_id = 'foreign',
    v => v.files[0].locator = '../escape.py',
    v => v.files[0].sha256 = 'short',
    v => v.files.reverse(),
    v => v.findings[0].non_waivable = false,
    v => v.summary.spdx_coverage_ratio = 1.5,
  ]) {
    const changed = structuredClone(shOverview);
    edit(changed);
    assert.throws(() => v35.decodeSourceHeadersPage(changed, scanId));
  }
  for (const edit of [
    v => v.scan_id = 'foreign',
    v => v.manifests[0].path = '/etc/passwd',
    v => v.images[0].image_id = 'bad-id',
    v => v.images[0].rule_matched.reference.url = 'javascript:alert(1)',
    v => v.images[0].rule_matched.rules_sha256 = 'a'.repeat(64),
    v => v.images[0].rule_matched.file_sha256 = 'b'.repeat(64),
    v => v.summary.dockerfile_count = 99,
  ]) {
    const changed = structuredClone(ccOverview);
    edit(changed);
    assert.throws(() => v35.decodeContainerCompliancePage(changed, scanId));
  }
  for (const edit of [
    v => v.rules_sha256 = '0'.repeat(64),
    v => v.file_sha256 = '0'.repeat(64),
    v => v.formal_effect = 'binding',
    v => v.base_image_rules[0].reference.url = 'http://insecure.example.com',
  ]) {
    const changed = structuredClone(rulesCatalog);
    edit(changed);
    assert.throws(() => v35.decodeContainerRulesCatalog(changed));
  }
  const badCdx = structuredClone(rows.container_sbom_cyclonedx.body);
  badCdx.components.find(c => c.type === 'container')['bom-ref'] = 'not-a-container-ref';
  assert.throws(() => sbom.validateSbomPayload('cyclonedx', badCdx));
  const badSpdx = structuredClone(rows.container_sbom_spdx.body);
  badSpdx.packages.find(p => p.primaryPackagePurpose === 'CONTAINER').primaryPackagePurpose = 'OPERATING-SYSTEM';
  assert.throws(() => sbom.validateSbomPayload('spdx', badSpdx));
});

test('container rules catalog rejects tampered body even when header SHA-256 is unchanged', async () => {
  const tampered = structuredClone(rulesCatalog);
  tampered.base_image_rules[0].license_summary = 'tampered summary';
  harness.setFetch(async () => Response.json(tampered));
  await assert.rejects(v35.readContainerRulesCatalog());
});

test('v3.5 query builders reject invalid params before transport and preserve clean errors', async () => {
  const calls = [];
  harness.setFetch(async url => {
    calls.push(new URL(url, 'http://loopback.invalid').searchParams);
    return Response.json(shOverview);
  });
  await v35.readSourceHeaders(scanId, { q: '   ' });
  assert.equal(calls[0].has('q'), false);
  for (const opts of [{ limit: 0 }, { limit: 201 }, { offset: -1 }, { status: 'invalid' }, { extension: '../py' }]) {
    await assert.rejects(v35.readSourceHeaders(scanId, opts));
  }
  for (const opts of [{ limit: 0 }, { limit: 201 }, { manifest_type: 'helm' }, { risk_level: 'critical' }]) {
    await assert.rejects(v35.readContainerCompliance(scanId, opts));
  }
  assert.equal(calls.length, 1);
  const { ApiError } = harness.load('services/scans.ts');
  for (const [status, pattern] of [[400, /筛选/], [401, /登录/], [403, /账户/], [404, /扫描历史/], [409, /扫描进度/], [429, /一分钟/], [503, /暂不可用/]]) {
    assert.match(v35.sourceContainerError(new ApiError(status, 'wire')), pattern);
  }
});

test('organization policy preserves byte-identical legacy serialization and validates optional v3.5 rules', () => {
  const { buildPolicyJson } = harness.load('services/policyBuilder.ts');
  const draft = { id: 'guard', name: 'Guard', version: '1', description: '', targetLicense: '', rules: [], overrides: [] };
  const legacy = { schema_version: 'openguard-policy/1', policy_id: 'guard', name: 'Guard', version: '1',
    description: null, default_target_license: null, rules: [], package_overrides: [] };
  assert.equal(buildPolicyJson(draft), JSON.stringify(legacy, null, 2));
  assert.equal(buildPolicyJson({ ...draft, sourceHeaderRules: [], containerRules: [] }), buildPolicyJson(draft));
  const built = JSON.parse(buildPolicyJson({
    ...draft,
    sourceHeaderRules: [{ key: 1, id: 'deny-gpl-header', action: 'deny', tags: ['source_header_root_conflict'], licenses: ['GPL-3.0-only'], rationale: '核对根许可兼容性' }],
    containerRules: [{ key: 2, id: 'deny-latest', action: 'deny', baseFamilies: ['ubuntu'], imagePatterns: ['*:latest', ' ubuntu:* ', ''], riskTags: ['unpinned_image'], rationale: '禁止使用浮动标签' }],
  }));
  assert.deepEqual(built.container_rules[0].image_patterns, ['*:latest', 'ubuntu:*']);
  const decoded = policies.decodeOrganizationPolicy(built);
  assert.equal(decoded.source_header_rules[0].rule_id, 'deny-gpl-header');
  assert.equal(decoded.container_rules[0].rule_id, 'deny-latest');
  assert.throws(() => policies.decodeOrganizationPolicy({ ...built, source_header_rules: [{ rule_id: 'x', action: 'deny', rationale: 'r' }] }));
  assert.throws(() => policies.decodeOrganizationPolicy({ ...built, container_rules: [{ rule_id: 'deny-gpl-header', action: 'deny', risk_tags: ['unpinned_image'], rationale: 'dup id' }] }));
  const badEval = structuredClone(rows.policy_evaluation_v35.body);
  badEval.source_header_decisions[0].waivable = true;
  assert.throws(() => policies.decodePolicyEvaluation(badEval, scanId));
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

test('SSR markup renders v3.5 workbenches, rules catalog, and policy verdicts cleanly with HTML escaping', () => {
  const ui = { SearchGlyph: () => null, LoadingDots: () => null, ReadFailure: () => null };
  const shPage = structuredClone(shOverview);
  shPage.files[0].copyright_notices.push({ line: 3, text: '<script>x</script> Copyright 2026', evidence_id: 'evd_escape_test' });
  const shReq = JSON.stringify([scanId, { q: '', status: undefined, extension: undefined, limit: 25, offset: 0 }, 0]);
  let shIdx = 0;
  const shReact = { ...React, useEffect() {}, useMemo: b => b(), useState(v) { return [++shIdx === 7 ? { request: shReq, page: shPage } : v, () => {}]; } };
  const { SourceHeadersWorkbench } = renderModule('components/SourceHeadersWorkbench.tsx', { react: shReact, './ui': ui });
  const shHtml = renderToStaticMarkup(React.createElement(SourceHeadersWorkbench, { scan: { id: scanId } }));
  for (const token of ['源码文件头与 SPDX 合规', 'SOURCE_HEADER_CONFLICT', '不可豁免', 'src/conflict.py', '80%', '&lt;script&gt;x&lt;/script&gt;']) {
    assert.ok(shHtml.includes(token), token);
  }
  assert.doesNotMatch(shHtml, /<script>x<\/script>/);

  const ccReq = JSON.stringify([scanId, { q: '', manifest_type: undefined, risk_level: undefined, limit: 25, offset: 0 }, 0]);
  let ccIdx = 0;
  const ccReact = { ...React, useEffect() {}, useMemo: b => b(), useState(v) { return [++ccIdx === 7 ? { request: ccReq, page: ccOverview } : v, () => {}]; } };
  const { ContainerComplianceWorkbench } = renderModule('components/ContainerComplianceWorkbench.tsx', { react: ccReact, './ui': ui });
  const ccHtml = renderToStaticMarkup(React.createElement(ContainerComplianceWorkbench, { scan: { id: scanId } }));
  for (const token of ['容器与 Compose 静态合规', 'python:3.12-slim', 'ubuntu:latest', 'redis:7.4-alpine', 'CONTAINER_DYNAMIC_SOURCE_GAP', 'git', 'GPL-2.0-only']) {
    assert.ok(ccHtml.includes(token), token);
  }

  const { ContainerRulesCatalogView } = renderModule('pages/ContainerRulesWorkbench.tsx', { react: React, '../components/ui': ui });
  const crHtml = renderToStaticMarkup(React.createElement(ContainerRulesCatalogView, { catalog: rulesCatalog }));
  for (const token of ['2026.12.22-container.1', 'OpenGuard 不构成法律意见', 'redis', 'scratch', 'ffmpeg', 'GPL-2.0-only']) {
    assert.ok(crHtml.includes(token), token);
  }

  const { PolicyEvaluationView } = renderModule('components/PolicyGovernancePanel.tsx', {
    './ScanEvidenceDrawer': { EvidenceIds: () => null, ScanEvidenceDrawer: () => null },
    './PolicyRuleEditor': { PolicyRuleEditor: () => null },
    './PolicyAuditTimeline': { PolicyAuditTimeline: () => null },
    './ui': { download: () => {}, Panel: () => null, useNotice: () => () => {} },
  });
  const polHtml = renderToStaticMarkup(React.createElement(PolicyEvaluationView, {
    report: rows.policy_evaluation_v35.body, onApply() {}, busy: false,
  }));
  for (const token of ['源码文件头策略判定', '容器合规策略判定', 'SOURCE_HEADER_CONFLICT', '不可豁免', 'CONTAINER_POLICY_DENY', 'ubuntu:latest']) {
    assert.ok(polHtml.includes(token), token);
  }

  assert.match(loadText('pages/Resources.tsx'), /view === "source-headers"/);
  assert.match(loadText('pages/Resources.tsx'), /view === "container-compliance"/);
  assert.match(loadText('pages/RulesWorkbench.tsx'), /ContainerRulesWorkbench/);
  for (const forbidden of ['可安全商用', '无风险', '全部合法', '已完全合规']) {
    assert.equal(shHtml.includes(forbidden), false);
    assert.equal(ccHtml.includes(forbidden), false);
    assert.equal(crHtml.includes(forbidden), false);
    assert.equal(polHtml.includes(forbidden), false);
  }
});
