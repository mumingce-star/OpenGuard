import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { runtime } from './runtime.mjs';

function captured() {
  const path = process.env.OPENGUARD_TASK79_CAPTURE;
  assert.ok(path, 'The TASK79 TestClient evidence step must produce the two SBOM documents.');
  return JSON.parse(fs.readFileSync(path, 'utf8'));
}

test('only completed or partial API scans can export SBOMs', () => {
  const { canExportSbom } = runtime().load('services/sbomExport.ts');
  for (const status of ['queued', 'running', 'failed', 'cancelled', 'completed', 'partial']) {
    assert.equal(canExportSbom({ mode: 'api', status }), status === 'completed' || status === 'partial');
    assert.equal(canExportSbom({ mode: 'mock', status }), false);
  }
});

test('SBOM download URLs keep the configured API base and encode the scan ID once', () => {
  const harness = runtime({ VITE_API_BASE_URL: '/local/api/v1/', VITE_ACCOUNT_AUTH: '1' });
  const { sbomDownloadUrl } = harness.load('services/sbomExport.ts');
  for (const format of ['cyclonedx', 'spdx']) {
    assert.equal(sbomDownloadUrl('scan/with space?', format), '/local/api/v1/scans/scan%2Fwith%20space%3F/sbom?format=' + format);
  }
  assert.throws(() => sbomDownloadUrl('', 'spdx'), /参数无效/);
  assert.throws(() => sbomDownloadUrl('scan', 'sarif'), /参数无效/);
  assert.equal(harness.storage.size, 0);
});

test('the two real authenticated API exports satisfy the frontend contract', () => {
  const harness = runtime({ VITE_DATA_MODE: 'mock' });
  const { validateSbomPayload } = harness.load('services/sbomExport.ts');
  const { cyclonedx, spdx } = captured();
  assert.equal(validateSbomPayload('cyclonedx', cyclonedx), cyclonedx);
  assert.equal(validateSbomPayload('spdx', spdx), spdx);
  assert.throws(() => validateSbomPayload('spdx', cyclonedx), /契约/);
  assert.equal(harness.storage.size, 0);
});

test('CycloneDX fails closed on mixed formats, duplicate IDs and unsafe dependencies', () => {
  const { validateSbomPayload } = runtime().load('services/sbomExport.ts');
  const good = captured().cyclonedx;
  for (const mutate of [
    x => { x.specVersion = '1.6'; },
    x => { x.baseline_diff = {}; },
    x => { x.components.push(x.metadata.component); },
    x => { x.components[0].type = 'runtime'; },
    x => { x.components[0].purl = 'pkg:unknown/example@1'; },
    x => { x.dependencies[0].dependsOn.push('not-in-the-bom'); },
    x => { x.dependencies[0].dependsOn.push(x.dependencies[0].ref); },
  ]) {
    const doc = structuredClone(good);
    mutate(doc);
    assert.throws(() => validateSbomPayload('cyclonedx', doc), /契约/);
  }
});

test('SPDX fails closed on invalid IDs, unsupported license conclusions and unbound relationships', () => {
  const { validateSbomPayload } = runtime().load('services/sbomExport.ts');
  const good = captured().spdx;
  for (const mutate of [
    x => { x.spdxVersion = 'SPDX-2.2'; },
    x => { x.documentNamespace = 'file:///not-an-export'; },
    x => { x.packages[0].SPDXID = 'SPDXRef-bad_id'; },
    x => { x.packages[0].licenseConcluded = 'MIT'; },
    x => { x.documentDescribes.push('SPDXRef-absent'); },
    x => { x.relationships.push(x.relationships[0]); },
    x => { x.relationships[0].relationshipType = 'CONTAINS'; },
  ]) {
    const doc = structuredClone(good);
    mutate(doc);
    assert.throws(() => validateSbomPayload('spdx', doc), /契约/);
  }
});

test('Report exposes SBOM separately and the P0 download URLs and format set stay frozen', () => {
  const harness = runtime();
  const { reportDownloadUrl } = harness.load('services/scans.ts');
  for (const format of ['html', 'json', 'csv', 'resource_inventory']) {
    assert.equal(reportDownloadUrl('scan', format), '/api/v1/scans/scan/report?format=' + format + '&download=true');
  }
  assert.throws(() => reportDownloadUrl('scan', 'spdx'), /未知报告格式/);
  const source = fs.readFileSync(new URL('../src/pages/Report.tsx', import.meta.url), 'utf8');
  assert.match(source, /secondaryFormats\.length > 0 \|\| allowedSbom/);
  assert.match(source, /sbomLinks\(true\)/);
  assert.match(source, /sbomLinks\(false\)/);
  assert.equal(harness.storage.size, 0);
});
