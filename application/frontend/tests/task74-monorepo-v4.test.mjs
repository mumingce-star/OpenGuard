import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { loadPanel, scanId, validReport } from './license-compatibility-fixture.mjs';
import { runtime } from './runtime.mjs';

const app = runtime();

test('v4 uses a closed five-ecosystem guard for selection and context decoding', () => {
  const { isV4Ecosystem } = app.load('services/p2AiV4.ts');
  for (const ecosystem of ['npm', 'pypi', 'golang', 'cargo', 'maven']) {
    assert.equal(isV4Ecosystem(ecosystem), true);
  }
  for (const ecosystem of ['unknown', 'go', 'GOLANG', '', null, undefined, ['npm']]) {
    assert.equal(isV4Ecosystem(ecosystem), false);
  }
});

test('workbench renders only the authoritative nested root paths and retains trusted manifest evidence', () => {
  const { adaptApiScan } = app.load('services/scans.ts');
  const { LicenseCompatibilityPanel, LicenseCompatibilityView } = loadPanel();
  const evidenceIds = ['evd_web', 'evd_rust', 'evd_untrusted'];
  const files = ['apps/web/package.json', 'libs/core/Cargo.toml', '../private/package.json'];
  const evidence = files.map((path, index) => ({
    id: evidenceIds[index], locator: path + ':/name',
    producer: { name: 'openguard.root-package-manifest' },
  }));
  const components = evidenceIds.map((id, index) => ({
    id: 'cmp_' + index, name: ['web', 'core', 'foreign'][index], ecosystem: 'npm',
    component_type: 'application', evidence_ids: [id], version: '1.0.0',
  }));
  const scan = adaptApiScan(scanId,
    { scan_id: scanId, status: 'completed', stage: 'completed', progress: 100, errors: [] },
    { items: components.map(resource => ({ kind: 'component', resource })), total: 3,
      project_root_inventory_complete: true,
      project_roots: files.slice(0, 2).map((file, index) => ({
        root_id: components[index].id, root_path: file.slice(0, file.lastIndexOf('/')),
        name: components[index].name, ecosystem: 'npm', manifest_paths: [file], resource_count: 1,
        licensed_resource_count: 0, unlicensed_resource_count: 1, finding_count: 0, status: 'ok',
      })),
      resource_root_map: { cmp_0: 'apps/web', cmp_1: 'libs/core' },
    },
    { items: [], total: 0 }, [], { id: scanId, status: 'completed', licenses: [],
      components, evidence, remediations: [], ai_assets: [], findings: [] });
  const roots = LicenseCompatibilityPanel({ scan }).props.subprojectRoots;
  assert.equal(roots.length, 2);
  const markup = renderToStaticMarkup(React.createElement(LicenseCompatibilityView, {
    report: validReport(), subprojectRoots: roots, loading: false, error: null,
    targetChoice: '', statusFilter: '', onTargetChange() {}, onStatusFilterChange() {}, onRetry() {},
  }));
  assert.match(markup, /apps\/web/);
  assert.match(markup, /libs\/core/);
  assert.deepEqual(Array.from(roots, item => item.manifest_paths[0]), files.slice(0, 2));
  assert.equal(scan.resources[2].manifestPath, undefined);
  assert.doesNotMatch(markup, /\.\.\/private/);
});
