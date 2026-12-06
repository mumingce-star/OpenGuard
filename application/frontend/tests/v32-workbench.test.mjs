import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { runtime } from './runtime.mjs';

const capturePath = process.env.OPENGUARD_V32_CAPTURE;
assert.ok(capturePath, 'OPENGUARD_V32_CAPTURE must point to the TASK86 ASGI capture');
const captureMode = process.env.OPENGUARD_V32_CAPTURE_MODE ?? 'sealed';
assert.ok(['sealed', 'live'].includes(captureMode), 'Invalid TASK86 capture provenance mode');
const bytes = readFileSync(capturePath);
const captureHash = createHash('sha256').update(bytes).digest('hex');
if (captureMode === 'sealed') {
  assert.equal(bytes.length, 125087);
  assert.equal(captureHash, 'e8457ec4aed1e124399a055d7ab0d28b782c2a18cf29a0443ee3481d4238b40a');
} else {
  const producerHash = process.env.OPENGUARD_V32_CAPTURE_SHA256 ?? '';
  assert.match(producerHash, /^[a-f0-9]{64}$/, 'TASK86 producer SHA-256 is required');
  assert.equal(captureHash, producerHash, 'TASK86 capture differs from the producer output');
}
const capture = JSON.parse(bytes);
assert.equal(capture.schema_version, 'openguard-task86-asgi-capture/1');
assert.equal(capture.transport, 'LocalAccountGateway ASGI');
assert.equal(capture.data_scope, 'TEST_ONLY');
const payload = name => capture.responses[name].body;
const rt = runtime();
const equalJson = (left, right) => assert.deepEqual(JSON.parse(JSON.stringify(left)), right);
const load = name => rt.load('services/' + name + '.ts');

test('root coverage replay binds every wire field and preserves unobserved roots', () => {
  const svc = load('projectCoverage'), raw = payload('resources_multiroot');
  const actual = svc.decodeProjectCoverage(raw);
  equalJson(actual, {
    projectRoots: raw.project_roots, resourceRootMap: raw.resource_root_map,
    projectRootInventoryComplete: raw.project_root_inventory_complete,
  });
  assert.equal(actual.projectRoots.find(item => item.root_path === 'empty-go').status, 'unobserved');
  assert.equal(svc.resourceRoot(actual.resourceRootMap, 'unknown-resource'), null);
  assert.equal(svc.resourceRoot(actual.resourceRootMap, 'constructor'), null);
  assert.throws(() => svc.decodeProjectCoverage({ ...raw, resource_root_map: { stray: '../foreign' } }));
  assert.throws(() => svc.decodeProjectCoverage({ project_roots: raw.project_roots }));
  assert.equal(svc.decodeProjectCoverage({ ...raw, project_root_inventory_complete: false }).projectRootInventoryComplete, false);
});

test('live root conflict remains UNKNOWN and old compatibility snapshots still decode', () => {
  const svc = load('licenseCompatibility'), raw = payload('license_compatibility_live');
  const id = raw.scan_ref.scan_id;
  const result = svc.validateLicenseCompatibility(raw, id);
  equalJson(result, raw);
  assert.deepEqual(Array.from(result.root_checks.filter(check => check.spdx_text_conflict), row => row.file_path), ['feature/LICENSE']);
  assert.ok(result.root_checks.every(check => check.support_state === 'UNKNOWN'));
  const legacy = { ...raw };
  delete legacy.root_checks;
  delete legacy.root_license_source_available;
  assert.equal(svc.validateLicenseCompatibility(legacy, id).root_checks, undefined);
  assert.throws(() => svc.validateLicenseCompatibility({ ...raw, root_checks: [{ ...raw.root_checks[0], support_state: 'PASS' }] }, id));
});

test('SARIF preserves signed wire semantics, physical evidence, and all three baseline states', () => {
  const svc = load('sarifExport'), raw = payload('sarif_baseline_download');
  const result = svc.decodeSarif(raw, true), run = raw.runs[0];
  equalJson(result.baselineCounts, run.invocations[0].properties.baseline_counts);
  assert.equal(result.toolVersion, run.tool.driver.semanticVersion);
  for (const [index, row] of result.findings.entries()) {
    const source = run.results[index];
    assert.equal(row.ruleId, source.ruleId);
    assert.equal(row.message, source.message.text);
    assert.equal(row.level, source.level);
    assert.equal(row.baselineState, source.baselineState);
    equalJson(row.locations.map(item => item.path), (source.locations ?? []).map(item => item.physicalLocation.artifactLocation.uri));
  }
  assert.ok(result.findings.filter(row => row.baselineState === 'absent').every(row => row.level === 'note'));
  assert.ok(result.warnings.length > 0);
  assert.equal(svc.decodeSarif(payload('sarif_single'), false).baselineCounts, undefined);
  assert.throws(() => svc.decodeSarif(raw, false));
  const malformed = structuredClone(raw);
  malformed.runs[0].results[0].locations[0].physicalLocation.artifactLocation.uri = '../removed.txt';
  assert.throws(() => svc.decodeSarif(malformed, true));
});

test('SARIF verifies prior success, download type and digest before returning a file', async () => {
  const h = runtime();
  const svc = h.load('services/sarifExport.ts'), captured = capture.responses.sarif_baseline_download;
  const target = captured.path.split('/').at(-2);
  const options = { baseScanId: payload('license_compatibility_live').scan_ref.scan_id, targetLicense: 'MIT' };
  const raw = JSON.stringify(captured.body);
  const digest = createHash('sha256').update(raw).digest('base64');
  let requested;
  h.setFetch(async url => {
    requested = url;
    return new Response(raw, { headers: { 'content-type': 'application/sarif+json', 'content-digest': 'sha-256=:' + digest + ':' } });
  });
  const file = await svc.downloadSarif(target, options);
  assert.equal(file.filename, 'openguard-' + target + '.sarif.json');
  assert.equal(await file.blob.text(), raw);
  assert.match(requested, /base_scan_id=.*download=true/);
  h.setFetch(async () => Response.json(payload('sarif_missing_inventory'), { status: 503 }));
  await assert.rejects(svc.downloadSarif(target, options), error => /无法核验/.test(svc.sarifError(error)));
  h.setFetch(async () => new Response(raw, { headers: { 'content-type': 'application/sarif+json', 'content-digest': 'sha-256=:AAAA:' } }));
  await assert.rejects(svc.downloadSarif(target, options), /校验失败/);
});

test('policy export and timeline preserve real digest, visibility and selected kind', () => {
  const svc = load('policyGovernance');
  equalJson(svc.decodePolicyExport(payload('policy_export')), payload('policy_export'));
  equalJson(svc.decodePolicyAudit(payload('policy_audit')), payload('policy_audit'));
  const real = payload('policy_audit');
  const row = real.items[0];
  assert.throws(() => svc.decodePolicyAudit({ ...real, items: [{ ...row, digest_sha256: 'bad' }, ...real.items.slice(1)] }));
  assert.throws(() => svc.decodePolicyAudit(real, 'policy_version'));
});

test('policy export refuses sensitive-content response without surfacing its response text', async () => {
  const h = runtime();
  const svc = h.load('services/policyGovernance.ts');
  const captured = capture.responses.policy_private_export_rejected;
  h.setFetch(async () => Response.json(captured.body, { status: captured.status }));
  await assert.rejects(svc.exportPolicyJson(), error => error.message === '策略导出已停止。后端检测到敏感内容，未返回任何所选策略。');
});

test('audit corruption rejects the view instead of substituting an empty timeline', async () => {
  const h = runtime();
  const captured = capture.responses.policy_corrupt_outside_page;
  h.setFetch(async () => Response.json(captured.body, { status: captured.status }));
  await assert.rejects(h.load('services/policyGovernance.ts').readPolicyAudit('waiver_event', 5, 5),
    error => error.status === 503 && error.code === 'policy_storage_unavailable');
});

test('policy draft produces the real schema with selected conditions and exact package overrides', () => {
  const svc = load('policyBuilder');
  const draft = { id: 'sample-release', name: 'Review draft', version: '1', description: '', targetLicense: 'MIT',
    rules: [{ key: 1, id: 'review', licenses: ['MIT', 'Apache-2.0'], action: 'review_required', usage: { distributed: true }, rationale: 'Check source.' }],
    overrides: [{ key: 2, id: 'override', name: 'example', version: '1.0.0', ecosystem: 'npm', action: 'deny', usage: {}, rationale: 'Review package.' }] };
  const json = JSON.parse(svc.buildPolicyJson(draft));
  assert.equal(json.schema_version, 'openguard-policy/1');
  assert.equal(svc.policySpdx.length, 40);
  assert.deepEqual(json.rules[0].when_usage, { distributed: true });
  assert.deepEqual(json.rules[0].licenses, ['MIT', 'Apache-2.0']);
  assert.equal(json.package_overrides[0].version, '1.0.0');
  assert.throws(() => svc.buildPolicyJson({ ...draft, overrides: [{ ...draft.overrides[0], version: '*' }] }));
});

test('archive index binds scan, assessment, schema, timestamps and download targets byte-for-byte', () => {
  const svc = load('reportV2');
  const raw = payload('archive_three_versions');
  equalJson(svc.decodeReportIndex(raw), raw);
  assert.deepEqual(Array.from(svc.decodeReportIndex(raw).items, item => item.schema_version).sort(), ['1.0', '1.1', '1.2']);
  equalJson(svc.decodeReportIndex(payload('archive_empty_without_db')), payload('archive_empty_without_db'));
  const tampered = structuredClone(raw);
  tampered.items[0].download_urls.json = 'https://external.invalid/archive.json';
  assert.throws(() => svc.decodeReportIndex(tampered));
  assert.throws(() => svc.decodeReportIndex(raw, { scanId: 'foreign', offset: raw.offset, limit: raw.limit }));
});

test('archive index corruption remains fail closed', async () => {
  const h = runtime();
  const captured = capture.responses.archive_corrupt_outside_page;
  h.setFetch(async () => Response.json(captured.body, { status: captured.status }));
  await assert.rejects(h.load('services/reportV2.ts').readReportIndex({ limit: 10, offset: 10 }),
    error => error.status === 503 && error.code === 'storage_unavailable');
});

test('obligation catalog preserves all rules, 40 SPDX and six WITH entries', () => {
  const svc = load('rulesWorkbench'), raw = payload('rules_catalog');
  equalJson(svc.decodeRulesCatalog(raw), raw);
  assert.equal(raw.total_rules, 40);
  assert.equal(raw.supported_spdx_count, 40);
  assert.equal(raw.allowed_with_exceptions.length, 6);
});

test('SPDX recursive expression and invalid WITH match the engine replay, including the disclaimer', () => {
  const svc = load('rulesWorkbench'), good = payload('spdx_recursive'), bad = payload('spdx_unrecognized');
  equalJson(svc.decodeExpressionEvaluation(good), good);
  equalJson(svc.decodeExpressionEvaluation(bad), bad);
  assert.equal(good.ast.kind, 'and');
  assert.equal(good.ast.children[0].kind, 'or');
  assert.equal(good.ast.children[1].exception_allowed, true);
  assert.equal(bad.compatibility.status, 'UNKNOWN');
  assert.equal(bad.ast, null);
  assert.throws(() => svc.decodeExpressionEvaluation({ ...bad, compatibility: { ...bad.compatibility, status: 'COMPATIBLE' } }));
});

test('SPDX transport uses current same-origin CSRF and never replays a rejected POST', async () => {
  const h = runtime({ VITE_ACCOUNT_AUTH: '1' });
  const svc = h.load('services/rulesWorkbench.ts'), auth = h.load('services/auth.ts');
  const requestLog = [];
  const marker = 'synthetic_session_marker_only';
  h.setFetch(async (url, init) => {
    requestLog.push({ url, method: init.method });
    if (url === '/api/v1/auth/session') return Response.json({ user: { id: 'local-test', username: 'test-account' }, csrf_token: marker });
    assert.equal(init.credentials, 'same-origin');
    assert.equal(init.headers.get('X-CSRF-Token'), marker);
    const captured = capture.responses.expression_csrf_rejected;
    return Response.json(captured.body, { status: captured.status });
  });
  await auth.readAccountSession();
  await assert.rejects(svc.evaluateExpression({ expression: 'MIT' }), error => /未重放/.test(svc.expressionError(error)));
  assert.deepEqual(requestLog.map(item => item.method), ['GET', 'POST']);
  const captured = capture.responses.spdx_budget_exceeded;
  h.setFetch(async () => Response.json(captured.body, { status: captured.status }));
  await assert.rejects(svc.evaluateExpression({ expression: 'MIT' }), error => /组合试算预算/.test(svc.expressionError(error)));
});

test('sealed benchmark preserves the complete provenance and null A1 safety', () => {
  const svc = load('benchmarksWorkbench');
  const raw = payload('benchmarks_frozen_overview');
  equalJson(svc.decodeBenchmarkOverview(raw), raw);
  assert.deepEqual(raw.bench_v2.split_counts, { dev: 26, holdout: 15 });
  assert.equal(raw.bench_v2.total_cases, 41);
  assert.equal(svc.ablationSafety(raw.verified_evidence.ablation_v4.arms.A1), '不可估（22/22 格式不合规）');
  const mutated = structuredClone(raw);
  mutated.verified_evidence.ablation_v4.arms.A1.critical_safety_errors = 0;
  assert.throws(() => svc.decodeBenchmarkOverview(mutated));
});

test('topology uses resource_root_map exclusively and keeps saved finding and obligation edges', () => {
  const svc = load('topology');
  const scan = { resourceRootMap: { first: '.' }, resources: [
    { id: 'first', name: 'First', ecosystem: 'cargo' },
    { id: 'later', name: 'Other', ecosystem: 'npm', manifestPath: 'feature/package.json' },
  ] };
  const view = { nodes: [
    { id: 'one', kind: 'component', source_id: 'first' },
    { id: 'two', kind: 'component', source_id: 'later' },
    { id: 'notice', kind: 'finding', label: 'Observed' },
    { id: 'obligation', kind: 'obligation', label: 'Supply text' },
  ], edges: [{ source: 'one', target: 'notice' }, { source: 'notice', target: 'obligation' }] };
  assert.equal(svc.topologyRows(scan, view, 'npm', false)[0].root, null);
  const rows = svc.topologyRows(scan, view, '', true);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].root, '.');
  assert.equal(rows[0].obligations, 1);
  assert.equal(svc.clipSvgLabel('甲乙丙丁', 3), '甲乙…');
});

test('gate preview does not infer a full incompatibility total from missing diff context', () => {
  const svc = load('complianceDiff');
  const diff = { summary: { new_blocked: 1, new_copyleft: 0, new_incompatible: 0,
    dimensions: { first: { new: 1, regressed: 2, unchanged: 3, resolved: 4 },
      second: { new: 2, regressed: 0, unchanged: 0, resolved: 1 } } },
    coverage: { status_regression: false }, diagnostics: { new: [] },
    conflicts: { new: [{ after: { status: 'confirmed' } }], regressed: [] } };
  equalJson(svc.complianceDistribution(diff), { new: 3, regressed: 2, resolved: 5, unchanged: 3 });
  equalJson(svc.ciGatePreview(diff), { policy: true, conflict: true, incompatible: null, partial: false, copyleft: false });
});

test('scan-independent routes force real API mode without inventing a scan', () => {
  const h = runtime({ VITE_DATA_MODE: 'mock' }), routes = h.load('hooks/useRoute.ts');
  for (const page of ['rules', 'benchmarks']) {
    h.shared.window.location = { pathname: '/app/' + page + '/', search: '?mode=mock' };
    const route = routes.readRoute();
    assert.equal(route.page, page);
    assert.equal(route.mode, 'api');
    assert.equal(route.scanId, '');
  }
});
