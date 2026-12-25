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

const pinnedDigest = 'ac9b9abcd2c79d57d9c43d938932c93cc64452d34ff67aeed1e0ac53f87c923d';
const pinnedBytes = 51908;
const sha256Hex = bytes => createHash('sha256').update(bytes).digest('hex');
const sha256B64 = bytes => createHash('sha256').update(bytes).digest('base64');

function bindCapture(bytes, mode, producerDigest) {
  assert.ok(['sealed', 'live'].includes(mode), 'OPENGUARD_V36_CAPTURE_MODE must be sealed or live');
  const expected = mode === 'sealed' ? pinnedDigest : producerDigest;
  if (mode === 'sealed') assert.equal(bytes.length, pinnedBytes);
  assert.match(expected ?? '', /^[0-9a-f]{64}$/, 'A canonical producer digest is required');
  assert.equal(sha256Hex(bytes), expected, 'Capture SHA-256 differs from its producer digest');
  return JSON.parse(bytes);
}

assert.ok(process.env.OPENGUARD_V36_CAPTURE, 'Provide OPENGUARD_V36_CAPTURE');
const rawBytes = readFileSync(process.env.OPENGUARD_V36_CAPTURE);
const rows = bindCapture(
  rawBytes,
  process.env.OPENGUARD_V36_CAPTURE_MODE ?? 'sealed',
  process.env.OPENGUARD_V36_CAPTURE_SHA256,
);

const sampleNames = [
  'bundle_preview_blocked',
  'bundle_preview_ready',
  'bundle_zip_blocked_meta',
  'portfolio_export_json',
  'portfolio_export_markdown',
  'portfolio_overview_all',
  'portfolio_overview_blocked_filter',
  'portfolio_overview_container_domain',
  'portfolio_overview_latest',
  'portfolio_overview_search',
];
assert.deepEqual(Object.keys(rows).sort(), [...sampleNames].sort());

const source = new URL('../src/', import.meta.url);
const loadText = name => readFileSync(new URL(name, source), 'utf8');
const harness = runtime();
harness.shared.TextEncoder = TextEncoder;
harness.shared.Uint8Array = Uint8Array;
const v36 = harness.load('services/bundlePortfolio.ts');
const { ApiError } = harness.load('services/scans.ts');

for (const [label, producerDigest] of [
  ['wrong digest', '0'.repeat(64)],
  ['missing digest', undefined],
  ['noncanonical digest', sha256Hex(rawBytes).toUpperCase()],
]) {
  test('live capture rejects ' + label, () => {
    assert.throws(() => bindCapture(rawBytes, 'live', producerDigest), /producer digest/);
    assert.ok(bindCapture(rawBytes, 'live', sha256Hex(rawBytes)).portfolio_overview_latest);
  });
}

for (const name of sampleNames) {
  test('replay TASK98 ASGI ' + name, async () => {
    const reply = rows[name];
    assert.equal(reply.status, 200);
    assert.equal(reply.method, 'GET');
    assert.equal(reply.headers['cache-control'], 'private, no-store');

    if (name === 'bundle_preview_blocked') {
      const preview = v36.decodeDistributionBundlePreview(reply.body);
      assert.equal(preview.release_readiness, 'BLOCKED');
      assert.ok(preview.blocking_reasons.includes('source_header_conflict'));
      assert.ok(preview.review_reasons.includes('upstream_license_texts_missing'));
      assert.equal(preview.summary.upstream_text_missing_count, 2);
      assert.equal(preview.members.length, 9);
      return;
    }

    if (name === 'bundle_preview_ready') {
      const preview = v36.decodeDistributionBundlePreview(reply.body);
      assert.equal(preview.release_readiness, 'READY');
      assert.deepEqual(preview.blocking_reasons, []);
      assert.deepEqual(preview.review_reasons, []);
      assert.equal(preview.summary.verified_root_license_files_count, 1);
      assert.equal(preview.summary.verified_copyright_notice_count, 1);
      assert.equal(preview.summary.upstream_text_missing_count, 0);
      return;
    }

    if (name === 'bundle_zip_blocked_meta') {
      assert.equal(reply.headers['content-type'], 'application/zip');
      assert.equal(reply.headers['x-openguard-release-readiness'], 'BLOCKED');
      assert.match(reply.headers['content-digest'], /^sha-256=:[A-Za-z0-9+/=]+:$/);
      assert.equal(reply.manifest.schema_version, 'openguard-distribution-bundle/1');
      assert.equal(reply.manifest.members.length, 7);
      assert.ok(reply.archive_bytes > 1000);
      return;
    }

    if (name === 'portfolio_export_json') {
      const doc = v36.decodePortfolioDocument(reply.body);
      assert.equal(doc.summary.total_projects, 3);
      assert.equal(doc.summary.total_scans_considered, 4);
      assert.equal(doc.summary.dedup_mode, 'latest_per_project');
      assert.equal(doc.projects.length, 3);
      const serialized = JSON.stringify(reply.body);
      const digest = 'sha-256=:' + sha256B64(Buffer.from(serialized)) + ':';
      harness.setFetch(async url => {
        assert.match(url, /\/portfolio\/export\?format=json&download=true/);
        return new Response(serialized, {
          status: 200,
          headers: { 'content-type': 'application/json; charset=utf-8', 'content-digest': digest },
        });
      });
      const exported = await v36.downloadPortfolioExport('json', { scope: 'latest' });
      assert.equal(exported.filename, 'openguard-portfolio-overview.json');
      return;
    }

    if (name === 'portfolio_export_markdown') {
      assert.equal(sha256Hex(Buffer.from(reply.body_text, 'utf8')), reply.body_sha256);
      assert.match(reply.body_text, /^# OpenGuard 多项目组合合规治理总览/);
      const digest = 'sha-256=:' + sha256B64(Buffer.from(reply.body_text, 'utf8')) + ':';
      assert.equal(reply.headers['content-digest'], digest);
      harness.setFetch(async url => {
        assert.match(url, /\/portfolio\/export\?format=markdown&download=true/);
        return new Response(reply.body_text, {
          status: 200,
          headers: { 'content-type': 'text/markdown; charset=utf-8', 'content-digest': digest },
        });
      });
      const exported = await v36.downloadPortfolioExport('markdown', { scope: 'latest' });
      assert.equal(exported.filename, 'openguard-portfolio-overview.md');
      return;
    }

    const expected = {};
    if (reply.query?.scope) expected.scope = reply.query.scope;
    if (reply.query?.risk_tier) expected.risk_tier = reply.query.risk_tier;
    const page = v36.decodePortfolioOverview(reply.body, expected);
    if (name === 'portfolio_overview_latest') {
      assert.equal(page.summary.dedup_mode, 'latest_per_project');
      assert.equal(page.summary.total_projects, 3);
      assert.equal(page.filtered_total, 3);
      assert.equal(page.projects[0].project_name, 'svc-blocked');
      assert.equal(page.projects[0].release_readiness, 'BLOCKED');
    } else if (name === 'portfolio_overview_all') {
      assert.equal(page.summary.dedup_mode, 'all_scans');
      assert.equal(page.summary.total_projects, 4);
      assert.equal(page.filtered_total, 4);
    } else if (name === 'portfolio_overview_blocked_filter') {
      assert.equal(page.filtered_total, 1);
      assert.equal(page.projects[0].risk_tier, 'blocked');
    } else if (name === 'portfolio_overview_container_domain') {
      assert.equal(page.filtered_total, 1);
      assert.ok(page.projects[0].metrics.container_manifest_count >= 1);
    } else if (name === 'portfolio_overview_search') {
      assert.equal(page.filtered_total, 1);
      assert.equal(page.projects[0].project_name, 'svc-clean');
    }
  });
}

test('distribution bundle ZIP downloader verifies Content-Digest, media type, readiness header, and ZIP magic bytes', async () => {
  const scanId = 'scn_42342c6c-80fa-47a1-b5b2-81de5e7e3c73';
  const fakeZip = Buffer.from([0x50, 0x4b, 0x03, 0x04, 0x14, 0x00, 0x00, 0x00]);
  const validDigest = 'sha-256=:' + sha256B64(fakeZip) + ':';

  harness.setFetch(async url => {
    assert.equal(url, '/api/v1/scans/' + scanId + '/distribution-bundle');
    return new Response(fakeZip, {
      status: 200,
      headers: {
        'content-type': 'application/zip',
        'content-digest': validDigest,
        'x-openguard-release-readiness': 'BLOCKED',
      },
    });
  });
  const ok = await v36.downloadDistributionBundle(scanId);
  assert.equal(ok.filename, 'openguard-bundle-' + scanId + '.zip');
  assert.equal(ok.sha256, sha256Hex(fakeZip));
  assert.equal(ok.releaseReadiness, 'BLOCKED');

  for (const [label, body, headers] of [
    ['tampered digest', fakeZip, { 'content-type': 'application/zip', 'content-digest': 'sha-256=:AAAA:', 'x-openguard-release-readiness': 'READY' }],
    ['missing digest', fakeZip, { 'content-type': 'application/zip', 'x-openguard-release-readiness': 'READY' }],
    ['wrong media type', fakeZip, { 'content-type': 'application/json', 'content-digest': validDigest, 'x-openguard-release-readiness': 'READY' }],
    ['invalid readiness header', fakeZip, { 'content-type': 'application/zip', 'content-digest': validDigest, 'x-openguard-release-readiness': 'UNKNOWN' }],
    ['invalid ZIP magic bytes', Buffer.from('not-a-zip'), { 'content-type': 'application/zip', 'content-digest': 'sha-256=:' + sha256B64(Buffer.from('not-a-zip')) + ':', 'x-openguard-release-readiness': 'READY' }],
  ]) {
    harness.setFetch(async () => new Response(body, { status: 200, headers }));
    await assert.rejects(v36.downloadDistributionBundle(scanId), undefined, label);
  }
});

test('decoders reject poisoned bundle preview and portfolio payloads', async () => {
  const previewBase = rows.bundle_preview_blocked.body;
  for (const mutate of [
    v => { v.schema_version = 'wrong/1'; },
    v => { v.extra_field = 1; },
    v => { v.release_readiness = 'READY'; },
    v => { v.blocking_reasons = []; },
    v => { v.members.pop(); },
    v => { v.summary.component_count = -1; },
    v => { v.input.sha256 = 'short-hash'; },
  ]) {
    const poisoned = structuredClone(previewBase);
    mutate(poisoned);
    assert.throws(() => v36.decodeDistributionBundlePreview(poisoned));
  }

  const overviewBase = rows.portfolio_overview_latest.body;
  for (const mutate of [
    v => { v.schema_version = 'wrong/1'; },
    v => { v.summary.readiness_counts.ready = 99; },
    v => { v.summary.risk_tier_counts.low = 99; },
    v => { v.summary.policy_pass_rate = 120; },
    v => { v.projects[0].scan_id = '../bad-scan'; },
    v => { v.projects[0].risk_tier = 'low'; },
    v => { v.filtered_total = 99; },
    v => { v.limit = 201; },
  ]) {
    const poisoned = structuredClone(overviewBase);
    mutate(poisoned);
    assert.throws(() => v36.decodePortfolioOverview(poisoned));
  }

  harness.setFetch(async () => new Response('not-markdown', {
    status: 200,
    headers: {
      'content-type': 'text/markdown; charset=utf-8',
      'content-digest': 'sha-256=:' + sha256B64(Buffer.from('not-markdown')) + ':',
    },
  }));
  await assert.rejects(v36.downloadPortfolioExport('markdown'));
});

test('empty portfolio (policy_pass_rate: null), WAIVED policy decision, mandatory export Content-Digest, and prototype-safe labels', async () => {
  const emptyDoc = {
    schema_version: 'openguard-portfolio/1',
    summary: {
      total_projects: 0,
      total_scans_considered: 0,
      dedup_mode: 'latest_per_project',
      scans_limit_reached: false,
      readiness_counts: { ready: 0, review_required: 0, blocked: 0 },
      risk_tier_counts: { blocked: 0, high: 0, medium: 0, low: 0 },
      policy_pass_count: 0,
      policy_pass_rate: null,
      domain_totals: {
        components: 0, conflicts: 0, incompatible: 0, copyleft: 0,
        ai_assets: 0, ai_conflicts: 0, source_header_files: 0, source_header_conflicts: 0,
        container_manifests: 0, container_images: 0, container_unpinned: 0,
      },
    },
    license_distribution: [],
    top_risk_projects: [],
    hotspots: [],
    projects: [],
    policy: { fail_on: [], triggered: [], exit_code: 0 },
  };
  const decodedEmptyDoc = v36.decodePortfolioDocument(emptyDoc);
  assert.equal(decodedEmptyDoc.summary.policy_pass_rate, null);
  const emptyOverview = { ...emptyDoc, limit: 25, offset: 0, filtered_total: 0 };
  assert.equal(v36.decodePortfolioOverview(emptyOverview).summary.policy_pass_rate, null);
  assert.throws(() => v36.decodePortfolioOverview({ ...emptyOverview, summary: { ...emptyDoc.summary, policy_pass_rate: 0 } }));

  const nonEmptyNullRate = structuredClone(rows.portfolio_overview_latest.body);
  nonEmptyNullRate.summary.policy_pass_rate = null;
  assert.throws(() => v36.decodePortfolioOverview(nonEmptyNullRate));

  const waivedOverview = structuredClone(rows.portfolio_overview_latest.body);
  waivedOverview.projects[1].policy_decision = 'WAIVED';
  assert.equal(v36.decodePortfolioOverview(waivedOverview).projects[1].policy_decision, 'WAIVED');

  const mdBody = '# OpenGuard 多项目组合合规治理总览\n';
  const jsonBody = JSON.stringify(emptyDoc);
  for (const [label, fmt, body, headers] of [
    ['markdown missing digest', 'markdown', mdBody, { 'content-type': 'text/markdown; charset=utf-8' }],
    ['markdown tampered digest', 'markdown', mdBody, { 'content-type': 'text/markdown; charset=utf-8', 'content-digest': 'sha-256=:AAAA:' }],
    ['json missing digest', 'json', jsonBody, { 'content-type': 'application/json; charset=utf-8' }],
    ['json tampered digest', 'json', jsonBody, { 'content-type': 'application/json; charset=utf-8', 'content-digest': 'sha-256=:BBBB:' }],
  ]) {
    harness.setFetch(async () => new Response(body, { status: 200, headers }));
    await assert.rejects(v36.downloadPortfolioExport(fmt), undefined, label);
  }

  for (const protoKey of ['toString', 'constructor', 'valueOf', '__proto__', 'hasOwnProperty']) {
    assert.equal(v36.labelReason(protoKey), protoKey);
    assert.equal(v36.labelDomain(protoKey), protoKey);
    assert.equal(v36.labelSourceType(protoKey), protoKey);
  }
  assert.match(v36.labelReason('license_review_required'), /许可证/);
  assert.match(v36.labelReason('partial_scan_coverage'), /部分完成/);
  assert.match(v36.labelReason('ai_assets_review_required'), /AI 资产/);

  const uiStub = {
    ArrowGlyph: () => null,
    DownloadGlyph: () => null,
    SearchGlyph: () => null,
    Empty: ({ title }) => React.createElement('div', null, title),
    GlassArrowButton: ({ children }) => React.createElement('button', null, children),
    Header: ({ title }) => React.createElement('h1', null, title),
    useNotice: () => () => {},
  };
  const { PortfolioOverviewView } = renderModule('pages/PortfolioWorkbench.tsx', { '../components/ui': uiStub });
  const emptyHtml = renderToStaticMarkup(React.createElement(PortfolioOverviewView, {
    page: emptyOverview,
    activeFilters: [],
    onOpenScan: () => {},
    onClearFilters: () => {},
    onNewScan: () => {},
    onPaginate: () => {},
  }));
  assert.ok(emptyHtml.includes('当前账号尚无已完成扫描'));
  assert.ok(emptyHtml.includes('—'));
});

test('v3.6 query builders validate inputs before transport and map HTTP error codes cleanly', async () => {
  const calls = [];
  harness.setFetch(async url => {
    calls.push(new URL(url, 'http://loopback.invalid').searchParams);
    return Response.json(rows.portfolio_overview_latest.body);
  });
  await v36.readPortfolioOverview({ q: '   ', scope: 'latest', limit: 50, offset: 0 });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].has('q'), false);

  await assert.rejects(v36.readDistributionBundlePreview('invalid-scan-id'));
  await assert.rejects(v36.readDistributionBundlePreview('scn_42342c6c-80fa-47a1-b5b2-81de5e7e3c73', { policyVersionId: '../escape' }));
  for (const bad of [
    { scope: 'invalid' },
    { risk_tier: 'critical' },
    { domain: 'network' },
    { limit: 0 },
    { limit: 201 },
    { offset: -1 },
    { policy_version_id: '../bad' },
  ]) {
    await assert.rejects(v36.readPortfolioOverview(bad));
  }
  assert.equal(calls.length, 1);

  for (const [status, pattern] of [
    [400, /参数/],
    [401, /登录/],
    [403, /无权/],
    [404, /扫描历史/],
    [409, /尚未完成/],
    [413, /上限/],
    [429, /一分钟/],
    [503, /暂不可用/],
  ]) {
    assert.match(v36.bundlePortfolioError(new ApiError(status, 'wire')), pattern);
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
    const code = ts.transpileModule(sourceText.replaceAll('import.meta.env', '{}'), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
      },
    }).outputText;
    const module = { exports: {} };
    modules.set(file, module.exports);
    vm.runInNewContext(
      code,
      {
        module,
        exports: module.exports,
        require(name) {
          if (Object.hasOwn(injected, name)) return injected[name];
          if (name.startsWith('.') && name.endsWith('.css')) return {};
          if (name.startsWith('../services/') || name.startsWith('../hooks/') || name.startsWith('../types/')) {
            return harness.load(name.slice(3) + '.ts');
          }
          if (name.startsWith('.')) return load(resolve(dirname(ext), name));
          return require(name);
        },
        console,
        crypto: globalThis.crypto,
        AbortController,
        URL,
        URLSearchParams,
      },
      { filename: ext },
    );
    return module.exports;
  }
  return load(resolve(project, path));
}

test('SSR markup renders DistributionBundleView and PortfolioOverviewView with HTML escaping and route wiring', () => {
  const uiStub = {
    ArrowGlyph: () => null,
    DownloadGlyph: () => null,
    SearchGlyph: () => null,
    Empty: ({ title }) => React.createElement('div', null, title),
    GlassArrowButton: ({ children }) => React.createElement('button', null, children),
    Header: ({ title }) => React.createElement('h1', null, title),
    useNotice: () => () => {},
  };

  const blockedPreview = structuredClone(rows.bundle_preview_blocked.body);
  blockedPreview.target_license = '<script>alert(1)</script>';
  const { DistributionBundleView } = renderModule('components/DistributionBundlePanel.tsx', { './ui': uiStub });
  const bundleHtml = renderToStaticMarkup(React.createElement(DistributionBundleView, {
    preview: blockedPreview,
    downloading: false,
    lastDigest: 'f4505e3f6a23eab56e489f8947dfe4136d772130484a9ff335c5762953f4acae',
    downloadError: null,
    onDownload: () => {},
  }));
  for (const token of [
    '合规分发归档包',
    '发布阻断',
    'BLOCKED',
    'source_header_conflict',
    'THIRD_PARTY_NOTICES.txt',
    'BUNDLE_SHA256SUMS',
    '&lt;script&gt;alert(1)&lt;/script&gt;',
  ]) {
    assert.ok(bundleHtml.includes(token), 'Missing token in bundleHtml: ' + token);
  }
  assert.doesNotMatch(bundleHtml, /<script>alert\(1\)<\/script>/);

  const portfolioPage = structuredClone(rows.portfolio_overview_latest.body);
  portfolioPage.projects[0].project_name = '<img src=x onerror=1>svc-blocked';
  const { PortfolioOverviewView } = renderModule('pages/PortfolioWorkbench.tsx', { '../components/ui': uiStub });
  const portfolioHtml = renderToStaticMarkup(React.createElement(PortfolioOverviewView, {
    page: portfolioPage,
    activeFilters: [],
    onOpenScan: () => {},
    onClearFilters: () => {},
    onNewScan: () => {},
    onPaginate: () => {},
  }));
  for (const token of [
    '纳入项目数',
    '跨项目风险热点与优先排行',
    '全局许可证分布',
    '项目合规明细',
    'CONTAINER_IMAGE_UNPINNED',
    'svc-clean',
    '&lt;img src=x onerror=1&gt;svc-blocked',
  ]) {
    assert.ok(portfolioHtml.includes(token), 'Missing token in portfolioHtml: ' + token);
  }
  assert.doesNotMatch(portfolioHtml, /<img src=x onerror=1>/);

  for (const forbidden of ['已核验通过', '可放心商用', '无任何风险', '禁止商用', '已违规', '义务已履行']) {
    assert.equal(bundleHtml.includes(forbidden), false);
    assert.equal(portfolioHtml.includes(forbidden), false);
  }

  assert.match(loadText('App.tsx'), /PortfolioWorkbench/);
  assert.match(loadText('hooks/useRoute.ts'), /\/app\/portfolio/);
  assert.match(loadText('pages/Report.tsx'), /DistributionBundlePanel/);
  assert.match(loadText('pages/Overview.tsx'), /go\("portfolio"\)/);
});
