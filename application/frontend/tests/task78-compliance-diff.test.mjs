import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { runtime } from './runtime.mjs';

const ready = (scan_id, status = 'completed', key = scan_id) => ({
  scan_id, status, project_identity: { method: 'scan_only', key },
});

function captured() {
  const path = process.env.OPENGUARD_TASK78_CAPTURE;
  assert.ok(path, 'The TASK78 TestClient evidence step must produce the compliance-diff fixture.');
  return JSON.parse(fs.readFileSync(path, 'utf8'));
}

test('the compliance gate admits independently uploaded scans while the frozen P1 gate remains closed', () => {
  const r = runtime();
  const { complianceComparisonGate } = r.load('services/complianceDiff.ts');
  const { comparisonGate } = r.load('services/scanDiff.ts');
  const base = ready('base'), target = ready('target', 'partial');
  assert.equal(complianceComparisonGate(base, target), null);
  assert.ok(comparisonGate(base, target));
  for (const status of ['queued', 'running', 'failed', 'cancelled']) {
    assert.ok(complianceComparisonGate(ready('base', status), target));
    assert.ok(complianceComparisonGate(base, ready('target', status)));
  }
  assert.ok(complianceComparisonGate(base, base));
  assert.ok(complianceComparisonGate(undefined, target));
});

test('real ASGI payloads preserve both identity relations and the policy regression semantics', () => {
  const { validateComplianceDiff } = runtime().load('services/complianceDiff.ts');
  for (const [identity, data] of Object.entries(captured())) {
    const result = validateComplianceDiff(data, data.base_scan.scan_id, data.target_scan.scan_id);
    assert.equal(result.identity_relation, identity);
    assert.equal(result.schema_version, 'openguard-compliance-diff/1');
    assert.ok(result.boundary_notice.includes('当前'));
    assert.equal(result.policy_evaluation.component_decisions.regressed[0].before.status, 'WAIVED');
    assert.equal(result.policy_evaluation.component_decisions.regressed[0].after.status, 'BLOCKED');
    assert.equal(result.policy_evaluation.waiver_changes.invalidated[0].after.reason_code, 'scope_mismatch');
    assert.equal(result.summary.waiver_regressions, 1);
  }
});

test('compliance request is an encoded GET with no-store, preserves warnings and writes no local storage', async () => {
  const r = runtime({ VITE_ACCOUNT_AUTH: '1' });
  r.shared.Headers = Headers;
  const { getComplianceDiff } = r.load('services/complianceDiff.ts');
  const data = captured().cross_snapshot;
  data.context_warnings.push({ field: 'input.scan_mode', baseline: 'single-root', current: 'monorepo', message: 'Comparison context changed.' });
  const base = data.base_scan.scan_id, target = data.target_scan.scan_id;
  let calls = 0;
  r.setFetch(async (path, init) => {
    calls += 1;
    const url = new URL(path, 'http://test.invalid');
    assert.equal(url.pathname, '/api/v1/scans/' + encodeURIComponent(target) + '/compliance-diff');
    assert.equal(url.searchParams.get('base_scan_id'), base);
    assert.equal(url.searchParams.get('target_license'), 'MIT');
    assert.equal(url.searchParams.get('policy_version_id'), 'pol_example');
    assert.equal(init.method, 'GET');
    assert.equal(init.cache, 'no-store');
    assert.equal(init.credentials, 'same-origin');
    assert.equal(init.body, undefined);
    return Response.json(data);
  });
  const result = await getComplianceDiff(base, target, { targetLicense: 'MIT', policyVersionId: 'pol_example' });
  assert.equal(result.context_warnings[0].current, 'monorepo');
  assert.equal(calls, 1);
  assert.equal(r.storage.size, 0);
});

test('invalid DTO, wrong scan IDs and foreign fields fail closed', () => {
  const { validateComplianceDiff } = runtime().load('services/complianceDiff.ts');
  const data = captured().cross_snapshot;
  const base = data.base_scan.scan_id, target = data.target_scan.scan_id;
  for (const mutate of [
    v => { v.schema_version = '1.0'; },
    v => { v.target_scan.scan_id = base; },
    v => { v.summary.new_blocked = -1; },
    v => { v.coverage.status_regression = true; },
    v => { v.policy_evaluation.component_decisions.regressed[0].after.status = 'INVENTED'; },
    v => { v.policy_evaluation.waiver_changes.invalidated[0].after.extra = true; },
    v => { v.components.added.push({ before: null, after: null, changed_fields: [] }); },
  ]) {
    const invalid = structuredClone(data);
    mutate(invalid);
    assert.throws(() => validateComplianceDiff(invalid, base, target), /不符合接口契约/);
  }
});

test('HTTP 503 propagates and never falls back to mock results', async () => {
  const r = runtime({ VITE_DATA_MODE: 'mock' });
  const { getComplianceDiff } = r.load('services/complianceDiff.ts');
  let calls = 0;
  r.setFetch(async () => {
    calls += 1;
    return Response.json({ error: { code: 'policy_source_unavailable', message: 'Evidence unavailable' } }, { status: 503 });
  });
  await assert.rejects(getComplianceDiff('base', 'target'), error => error.status === 503
    && error.code === 'policy_source_unavailable');
  assert.equal(calls, 1);
  assert.equal(r.storage.size, 0);
});

test('cancellation reaches the request and rejects an obsolete comparison', async () => {
  const r = runtime();
  const { getComplianceDiff } = r.load('services/complianceDiff.ts');
  const controller = new AbortController();
  r.setFetch((_, init) => new Promise((resolve, reject) => {
    init.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
  }));
  const response = getComplianceDiff('base', 'target', undefined, controller.signal);
  controller.abort();
  await assert.rejects(response, { name: 'AbortError' });
  assert.equal(r.storage.size, 0);
});

test('filters preserve source statuses without recategorizing resolved or unchanged rows', () => {
  const { filterComplianceChanges } = runtime().load('services/complianceDiff.ts');
  const rows = { new: ['n'], regressed: ['r'], resolved: ['s'], unchanged: ['u'] };
  const values = filter => Array.from(filterComplianceChanges(rows, filter), r => r.change);
  assert.deepEqual(values('regressions'), ['n', 'r']);
  assert.deepEqual(values('resolved'), ['s']);
  assert.deepEqual(values('unchanged'), ['u']);
  assert.deepEqual(values('all'), ['n', 'r', 's', 'u']);
});
