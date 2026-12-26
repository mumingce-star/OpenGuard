import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runtime } from './runtime.mjs';

const path = process.env.OPENGUARD_V33_CAPTURE;
const mode = process.env.OPENGUARD_V33_CAPTURE_MODE ?? 'sealed';
assert.ok(path, 'Set OPENGUARD_V33_CAPTURE to the TASK89 capture');
assert.ok(['sealed', 'live'].includes(mode), 'Capture mode must be sealed or live');
const document = readFileSync(path);
const captureHash = createHash('sha256').update(document).digest('hex');
if (mode === 'sealed') {
  assert.equal(document.length, 854661);
  assert.equal(captureHash, 'cb6f0a58880e17ec7be23c055cb2f39d61fb096623d0121aafb68986ba8b0594');
} else {
  const producerHash = process.env.OPENGUARD_V33_CAPTURE_SHA256 ?? '';
  assert.match(producerHash, /^[a-f0-9]{64}$/, 'TASK89 producer SHA-256 is required');
  assert.equal(captureHash, producerHash, 'TASK89 capture differs from the producer output');
}
const capture = JSON.parse(document);
assert.equal(capture.schema_version, 'openguard-task89-asgi-capture/1');
assert.equal(capture.data_scope, 'TEST_ONLY');
assert.equal(Object.keys(capture.responses).length, 31);
const h = runtime();
const load = name => h.load('services/' + name + '.ts');
const json = value => JSON.parse(JSON.stringify(value));
const verifyBody = key => {
  const row = capture.responses[key];
  assert.equal(row.status, 200, key);
  assert.match(row.sha256, /^[0-9a-f]{64}$/);
  assert.ok(row.bytes > 0);
  return row;
};
const dependency = load('dependencyEvidence');
const resources = load('resourceQuery');
function evidenceFixture(name) {
  const response = verifyBody(name);
  const parameters = new URL(response.path, 'http://fixture.invalid').searchParams;
  const options = { format: parameters.get('format'), q: parameters.get('q'), limit: Number(parameters.get('limit') ?? 50) };
  return { raw: response.body, options, id: response.body.scan_ref.scan_id };
}
function resourceFixture(name) {
  const response = verifyBody(name);
  const parameters = new URL(response.path, 'http://fixture.invalid').searchParams;
  return {
    raw: response.body,
    options: { rootPath: parameters.get('root_path') ?? undefined, q: parameters.get('q') ?? undefined,
      limit: Number(parameters.get('limit') ?? 50), offset: Number(parameters.get('offset') ?? 0) },
  };
}

test('default and explicit false omit the scan flag for ZIP and Git, true uses the exact wire types', async () => {
  const calls = [];
  h.setFetch(async (url, options) => {
    calls.push({ url, method: options.method, payload: options.body });
    return Response.json({ scan_id: 'scan-test', status: 'queued', status_url: '/api/v1/scans/scan-test' }, { status: 202 });
  });
  const file = new File([new Uint8Array([80, 75, 3, 4])], 'example.zip', { type: 'application/zip' });
  const { createApiScan } = load('scans');
  for (const choice of [undefined, false, true]) {
    await createApiScan({ kind: 'zip', file, singleRoot: choice }, 'zip-' + choice);
    await createApiScan({ kind: 'github', url: 'https://github.com/example/example', singleRoot: choice }, 'git-' + choice);
  }
  assert.ok(calls.every(item => item.url === '/api/v1/scans' && item.method === 'POST'));
  for (const item of [calls[0], calls[2]]) assert.equal(item.payload.has('single_root'), false);
  for (const item of [calls[1], calls[3]]) assert.equal(Object.hasOwn(JSON.parse(item.payload), 'single_root'), false);
  assert.deepEqual(calls[4].payload.getAll('single_root'), ['true']);
  assert.equal(JSON.parse(calls[5].payload).single_root, true);
});

test('stored scan modes survive Web and Git replay, and missing mode defaults to monorepo', () => {
  const { adaptApiScan } = load('scans');
  const fixture = { items: [], total: 0 };
  const cases = [['self_monorepo_status', 'monorepo', 'partial'], ['self_single_no_top_manifest', 'single-root', 'failed'],
    ['single_root_status', 'single-root', 'completed'], ['git_single_root_status', 'single-root', 'partial']];
  for (const [name, scope, status] of cases) {
    const raw = verifyBody(name).body;
    const scan = adaptApiScan(raw.scan_id, raw, fixture, fixture, []);
    assert.equal(scan.scanMode, scope);
    assert.equal(scan.status, status);
    assert.equal(scan.completeness, 'full');
    if (status === 'failed') assert.ok(scan.diagnostics.some(row => row.code === 'dependency_manifest_not_found'));
  }
  const prior = structuredClone(verifyBody('self_monorepo_status').body);
  delete prior.scan_mode;
  assert.equal(adaptApiScan(prior.scan_id, prior, fixture, fixture, []).scanMode, 'monorepo');
  assert.throws(() => adaptApiScan(prior.scan_id, { ...prior, scan_mode: 'unbound' }, fixture, fixture, []));
});

test('legacy and enhanced dependency projections are mutually strict', () => {
  const legacy = evidenceFixture('large_dependency_legacy'), modern = evidenceFixture('large_dependency_modern');
  assert.equal(Object.keys(legacy.raw).length, 10);
  assert.ok(legacy.raw.items.every(row => Object.keys(row).length === 14 && row.evidence.every(ref => Object.keys(ref).length === 10)));
  assert.deepEqual(json(dependency.validateDependencyEvidencePage(legacy.raw, legacy.id, legacy.options)), legacy.raw);
  assert.deepEqual(json(dependency.validateDependencyEvidencePage(modern.raw, modern.id, modern.options)), modern.raw);
  assert.throws(() => dependency.validateDependencyEvidencePage(legacy.raw, legacy.id, { ...legacy.options, format: 'all' }));
  assert.throws(() => dependency.validateDependencyEvidencePage(modern.raw, modern.id, { limit: modern.options.limit }));
  const damaged = structuredClone(modern.raw);
  damaged.items[0].source_formats.push(damaged.items[0].source_formats[0]);
  assert.throws(() => dependency.validateDependencyEvidencePage(damaged, modern.id, modern.options));
  const unknown = structuredClone(modern.raw);
  unknown.items[0].evidence[0].source_format = 'alien-format';
  assert.throws(() => dependency.validateDependencyEvidencePage(unknown, modern.id, modern.options));
});

test('sealed Gradle replay retains a literal Maven coordinate and both version-conflict sides', () => {
  const fixture = evidenceFixture('gradle_conflict_evidence');
  const decoded = dependency.validateDependencyEvidencePage(fixture.raw, fixture.id, fixture.options);
  assert.equal(decoded.q, 'g-000');
  assert.equal(decoded.format, 'gradle-build');
  const [component] = decoded.items;
  assert.equal(component.name, 'org.test:g-000');
  assert.equal(component.ecosystem, 'maven');
  assert.equal(component.source_format, 'gradle-build');
  assert.equal(component.conflicts[0].status, 'confirmed');
  assert.equal(component.evidence[0].source_format, 'gradle-build');
  assert.ok(component.evidence.every(ref => ref.start_line > 0 && ref.end_line >= ref.start_line));
  assert.throws(() => dependency.validateDependencyEvidencePage(fixture.raw, fixture.id, { ...fixture.options, q: 'other' }));
});

test('pnpm and requirements.lock replay identifies exact six-file dogfood and scoped sample counts', () => {
  for (const [key, count, format] of [['self_pnpm', mode === 'sealed' ? 86 : 88, 'pnpm'], ['self_requirements-lock', 27, 'requirements-lock'],
    ['single_root_pnpm', 3, 'pnpm']]) {
    const fixture = evidenceFixture(key);
    const checked = dependency.validateDependencyEvidencePage(fixture.raw, fixture.id, fixture.options);
    assert.equal(checked.total, count);
    assert.ok(checked.items.every(row => row.source_format === format));
    assert.ok(checked.items.some(row => row.evidence.some(ref => ref.source_format === format && /^[0-9a-f]{64}$/.test(ref.source_sha256))));
    if (key === 'single_root_pnpm') assert.deepEqual(Array.from(checked.items, item => item.name).sort(),
      ['wpack-000', 'wpack-001', 'wpack-002']);
  }
  assert.equal(Object.keys(capture.measurements.self_input_sha256).length, 6);
});

test('cursor replay rejects a changed mode, source, keyword, format or limit', () => {
  const sample = evidenceFixture('large_dependency_modern');
  const first = dependency.validateDependencyEvidencePage(sample.raw, sample.id, sample.options);
  const feed = dependency.appendDependencyEvidencePage(null, first);
  for (const other of [{ format: undefined }, { format: 'pnpm' }, { source: 'lock' }, { q: 'another' }, { limit: 25 }]) {
    assert.throws(() => dependency.appendDependencyEvidencePage(feed, { ...first, ...other }, feed.next_cursor));
  }
  assert.match(dependency.dependencyEvidenceError(new (load('scans').ApiError)(400, '', 'dependency_evidence_cursor_invalid')), /当前筛选/);
  assert.match(dependency.dependencyEvidenceError(new (load('scans').ApiError)(409, '', 'dependency_evidence_cursor_stale')), /扫描事实已更新/);
});

test('wire omits blank search, binds legal options, and validates Unicode casefold without ASCII guessing', async () => {
  const legacy = evidenceFixture('large_dependency_legacy');
  const modern = evidenceFixture('gradle_conflict_evidence');
  h.setFetch(async url => {
    assert.equal(url, '/api/v1/scans/' + legacy.id + '/dependency-evidence?limit=5');
    return Response.json(legacy.raw);
  });
  await dependency.readDependencyEvidencePage(legacy.id, { limit: 5, q: '   ' });
  h.setFetch(async url => {
    assert.equal(url, '/api/v1/scans/' + modern.id + '/dependency-evidence?limit=50&format=gradle-build&q=G-000');
    return Response.json(modern.raw);
  });
  await dependency.readDependencyEvidencePage(modern.id, { ...modern.options, q: ' G-000 ' });
  assert.equal(load('workbenchQuery').workbenchQuery('  STRAẞE ΟΣ  ').canonical, 'strasse οσ');
});

test('full format roster and conservative gap notes reflect the scanner', () => {
  const svc = load('sourceFormats');
  const historic = ['pnpm', 'yarn', 'requirements-lock', 'constraints-txt', 'gradle-build', 'gradle-lock',
    'requirements-txt', 'package-json', 'npm-lock', 'pyproject', 'uv', 'poetry', 'pdm', 'pipfile', 'go-mod',
    'go-sum', 'cargo-toml', 'cargo-lock', 'maven-pom', 'cyclonedx-json', 'cyclonedx-xml', 'spdx-json', 'spdx-tag-value'];
  assert.equal(historic.filter(key => Object.hasOwn(svc.sourceFormatLabels, key)).length, 23);
  assert.deepEqual(Object.keys(svc.sourceFormatLabels).sort(),
    [...historic, 'composer-json', 'composer-lock', 'nuget-lock', 'vcpkg'].sort());
  for (const [path, type] of [['src/build.gradle.kts#L2-L4', 'gradle-build'], ['deps/requirements-prod.lock', 'requirements-lock'],
    ['x/constraints-ci.txt#L2', 'constraints-txt'], ['ui/pnpm-lock.yaml:/packages/0', 'pnpm'], ['yarn.lock', 'yarn']]) {
    assert.equal(svc.sourceFormatFromPath(path), type);
  }
  for (const path of ['../src/pnpm-lock.yaml', '/absolute/build.gradle', 'https://example.invalid/yarn.lock']) {
    assert.equal(svc.sourceFormatFromPath(path), null);
  }
  assert.match(svc.sourceGapLabels.gradle_dynamic_dependency_unverified, /动态依赖.*核验/);
  assert.match(svc.constraintScopeNote, /PURL.*缺少证据/);
});

test('resource pagination preserves exact outer metadata and independent P0 item shape', () => {
  const first = resourceFixture('large_resources_page_1');
  const second = resourceFixture('large_resources_page_2');
  const root = resourceFixture('large_resources_root_filter');
  for (const fixture of [first, second, root, resourceFixture('self_monorepo_resources')]) {
    assert.deepEqual(json(resources.validateResourcePage(fixture.raw, fixture.options)), fixture.raw);
    assert.ok(fixture.raw.items.every(item => !Object.hasOwn(item.resource, 'source_format') && !Object.hasOwn(item.resource, 'source_formats')));
  }
  assert.equal(first.raw.total, 3);
  assert.equal(first.raw.total_count, 90);
  assert.equal(second.raw.offset, 3);
  assert.equal(root.raw.root_path, 'apps/client');
  assert.deepEqual(json(resources.inventoryWindow(90, 25, 25, 25)), { first: 26, last: 50, previous: 0, next: 50 });
  assert.deepEqual(json(resources.inventoryWindow(90, 25, 100, 0)), { first: 0, last: 0, previous: 75, next: null });
  const polluted = structuredClone(first.raw);
  polluted.items[0].resource.source_format = 'pnpm';
  assert.throws(() => resources.validateResourcePage(polluted, first.options));
  const unbound = structuredClone(first.raw);
  unbound.resource_source_formats[unbound.items[0].resource.id] = ['yarn'];
  assert.throws(() => resources.validateResourcePage(unbound, first.options));
  assert.throws(() => resources.validateResourcePage(first.raw, { ...first.options, offset: 3 }));
});

test('paged rows join only to the already-bound full scan and retain wire format labels separately', () => {
  const fixture = resourceFixture('large_resources_page_1');
  const page = resources.validateResourcePage(fixture.raw, fixture.options);
  const present = { resources: page.items.map(item => ({
    id: item.resource.id, name: item.resource.name, version: item.resource.version, evidenceIds: [],
  })) };
  assert.deepEqual(Array.from(resources.resourcesFromPage(present, page), row => row.id), page.items.map(item => item.resource.id));
  assert.ok(resources.resourcesFromPage(present, page).every(row => row.sourceFormats.includes('pnpm')));
  assert.ok(present.resources.every(row => !Object.hasOwn(row, 'sourceFormats')));
  assert.throws(() => resources.resourcesFromPage({ resources: [] }, page));
});

test('Report V2 metadata stays immutable and JSON digest matches the captured exact reread', () => {
  const { validateReportSnapshot } = load('reportV2');
  for (const [name, artifact] of [['large_report_create_1.2', 'large_report_1.2_json'], ['single_report_create_1.2', 'single_report_1.2_json']]) {
    const row = verifyBody(name).body;
    const result = validateReportSnapshot(row, row.binding.scan_ref.scan_id, row.binding.assessment_ref.assessment_id);
    const reread = verifyBody(artifact).body;
    assert.equal(result.schema_version, '1.2');
    assert.equal(reread.byte_exact_reread, true);
    assert.equal(reread.raw_sha256, result.artifacts.find(file => file.format === 'json').content_hash);
  }
});

test('archived dependency decoder keeps the legacy shape and Report V2 keeps the neutral root wording', () => {
  const fixture = evidenceFixture('large_dependency_legacy');
  const decoded = dependency.validateDependencyEvidencePage(fixture.raw, fixture.id, fixture.options);
  const frozen = {
    schema_version: dependency.REPORT_DEPENDENCY_EVIDENCE_SCHEMA, scan_ref: decoded.scan_ref,
    coverage: decoded.coverage, total: decoded.items.length, returned: decoded.items.length,
    incomplete: decoded.incomplete, items: decoded.items,
  };
  assert.doesNotThrow(() => dependency.validateReportDependencyEvidence(frozen, decoded.scan_ref));
  const contaminated = structuredClone(frozen);
  contaminated.items[0].source_format = 'pnpm';
  assert.throws(() => dependency.validateReportDependencyEvidence(contaminated, decoded.scan_ref));
  const source = readFileSync(new URL('../src/pages/ReportV2.tsx', import.meta.url), 'utf8');
  assert.match(source, /此归档未记录已核验的根许可证原件/);
});
