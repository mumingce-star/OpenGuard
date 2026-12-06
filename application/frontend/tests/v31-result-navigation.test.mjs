import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runtime } from './runtime.mjs';

const route = runtime().load('hooks/useRoute.ts');

test('return paths whitelist internal pages, parameters, scan identity and report chapters', () => {
  assert.equal(route.resultReturnPath('/app/scans/scan_a/resources?mode=api&resource_id=cmp_1&token=value&q=foo', 'scan_a', 'api'),
    '/app/scans/scan_a/resources?q=foo&resource_id=cmp_1&mode=api');
  assert.equal(route.resultReturnPath('/app/scans/scan_a/report?assessment_id=old&snapshot_id=exact#report-4', 'scan_a', 'api'),
    '/app/scans/scan_a/report?assessment_id=old&snapshot_id=exact&mode=api#report-4');
  for (const input of ['//test.invalid/app/history', 'https://test.invalid/app/history', '/app/new-scan',
    '/app/scans/foreign/report?assessment_id=old', '/app/scans/scan_a/risks#report-4',
    '/app/scans/scan_a/report?mode=mock', '/app/scans/scan_a/risks/risk_id']) {
    assert.equal(route.resultReturnPath(input, 'scan_a', 'api'), null, input);
  }
});

test('safe cross-snapshot return restores two scans and active filter while keeping foreign archive context out', () => {
  const history = '/app/history?q=repo&cursor=page-2&source_type=zip';
  const page = '/app/scans/target/diff?' + new URLSearchParams({
    base: 'baseline', compliance: 'all', facts_page: '2', assessment_id: 'foreign', from: history,
  });
  const restored = route.resultReturnPath(page, 'baseline', 'api');
  assert.ok(restored.startsWith('/app/scans/target/diff?'));
  const params = new URLSearchParams(restored.split('?')[1]);
  assert.equal(params.get('base'), 'baseline');
  assert.equal(params.get('facts_page'), '2');
  assert.equal(route.complianceFilter(params), 'all');
  assert.equal(params.get('assessment_id'), null);
  assert.equal(params.get('from'), '/app/history?q=repo&source_type=zip&cursor=page-2');
  assert.equal(route.complianceFilter(new URLSearchParams('compliance=unknown')), 'regressions');
});

test('report format menu keeps viewport-constrained wrapping and existing print handling', () => {
  const css = readFileSync(new URL('../src/pages/Report.css', import.meta.url), 'utf8');
  const report = readFileSync(new URL('../src/pages/Report.tsx', import.meta.url), 'utf8');
  assert.match(css, /inline-size: max-content;\s+max-inline-size: min\(24rem, calc\(100vw - 2rem\)\)/);
  assert.match(css, /og-report-more-formats > div \{\s+position: static;\s+max-inline-size: 100%/);
  assert.match(css, /og-report-more-formats a span \{[^}]+overflow-wrap: anywhere/);
  assert.match(css, /@media print[\s\S]*?og-report-export-actions \{ display: none !important/);
  assert.match(report, /beforeprint/);
});
