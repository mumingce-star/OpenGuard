import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { runtime } from './runtime.mjs';

const scanId = 'scn_' + '1'.repeat(26);
const policyUrl = '/api/v1/scans/' + scanId + '/policy-evaluation';
const hash = 'a'.repeat(64);

function overviewHarness(data) {
  const output = { exports: {} };
  let state = [], effects = [], cursor = 0;
  const node = (type, props, key) => ({ type, props, key });
  const react = {
    useState(initial) {
      const index = cursor++;
      if (!(index in state)) state[index] = initial;
      return [state[index], value => { state[index] = typeof value === 'function' ? value(state[index]) : value; }];
    },
    useEffect(effect) { effects.push(effect); },
  };
  const scope = {
    'react': react,
    'react/jsx-runtime': { jsx: node, jsxs: node },
    '../services/policyGovernance': { readPolicyEvaluation: data.policy },
    '../services/licenseCompatibility': { readLicenseCompatibility: data.compatibility },
    '../services/sbomExport': runtime().load('services/sbomExport.ts'),
    '../services/sarifExport': runtime().load('services/sarifExport.ts'),
  };
  const source = readFileSync(new URL('../src/pages/Overview.tsx', import.meta.url), 'utf8');
  const code = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(code, { module: output, exports: output.exports, require: name => scope[name] ?? {}, AbortController, Error });
  const summary = (id, mode = 'api', status = 'completed') =>
    output.exports.OverviewScanSummary({ scan: { id, mode, status }, go() {} });
  return {
    summary,
    render(node) { cursor = 0; effects = []; return node.type(node.props); },
    effect() { assert.equal(effects.length, 1); return effects[0](); },
    remount() { state = []; },
  };
}

test('policy summary GET is isolated and validates the scan binding', async () => {
  const h = runtime();
  const calls = [];
  const body = {
    schema_version: 'openguard-policy-evaluation/1',
    scan_ref: { scan_id: scanId, registry_revision: 1, status: 'completed', revision: null,
      facts_hash: hash, input_hash: hash, inventory_hash: hash },
    usage: { commercial: false, distributed: true, modified: false, network_service: false },
    mode: 'none', policy_ref: null, waivers_ref: null, evaluated_at: null,
    overall_decision: 'REVIEW_REQUIRED', counts: { PASS: 0, WAIVED: 0, BLOCKED: 0, REVIEW_REQUIRED: 1, UNKNOWN: 0 },
    non_waivable_blocks: [], component_decisions: [], pairwise_decisions: [], ignored_waivers: [],
    formal_effect: 'none', model_calls: 0, limitations: [],
  };
  const controller = new AbortController();
  h.setFetch(async (url, options) => {
    calls.push(url);
    assert.equal(options.method, 'GET');
    assert.equal(options.cache, 'no-store');
    assert.ok(options.signal instanceof AbortSignal);
    return Response.json(body);
  });
  const api = h.load('services/policyGovernance.ts');
  assert.equal((await api.readPolicyEvaluation(scanId, controller.signal)).overall_decision, 'REVIEW_REQUIRED');
  assert.deepEqual(calls, [policyUrl]);
  body.scan_ref.scan_id = 'scn_' + '2'.repeat(26);
  await assert.rejects(api.readPolicyEvaluation(scanId, controller.signal));
});

test('only completed/partial API summaries expose both standard downloads', () => {
  const h = overviewHarness({});
  assert.equal(h.summary(scanId, 'mock'), null);
  for (const status of ['running', 'queued', 'failed', 'cancelled']) assert.equal(h.summary(scanId, 'api', status), null);
  for (const status of ['completed', 'partial']) {
    const actions = h.summary(scanId, 'api', status).props.children[2].props.children;
    assert.equal(actions[1].props.href, '/api/v1/scans/' + scanId + '/sbom?format=cyclonedx');
    assert.equal(actions[2].props.href, '/api/v1/scans/' + scanId + '/sbom?format=spdx');
    assert.ok(actions[1].props.download && actions[2].props.download);
  }
});

test('retry stays local and cleanup prevents a late result from appearing under the next scan', async () => {
  const calls = [];
  const h = overviewHarness({ policy(id, signal) {
    return new Promise((resolve, reject) => calls.push({ id, signal, resolve, reject }));
  }, compatibility() { throw new Error('should not be requested by policy retry'); } });
  const policy = h.summary(scanId).props.children[0];
  assert.equal(h.render(policy).props.children[1].props.role, 'status');
  const stop = h.effect();
  calls[0].reject(new Error('read failed'));
  await Promise.resolve();
  const error = h.render(policy).props.children[1];
  assert.equal(error.props.children[0].props.role, 'alert');
  error.props.children[1].props.onClick();
  stop();
  h.render(policy);
  const stopRetry = h.effect();
  const next = h.summary('scn_' + '2'.repeat(26)).props.children[0];
  assert.notEqual(next.key, policy.key);
  stopRetry();
  assert.equal(calls[1].signal.aborted, true);
  h.remount();
  h.render(next);
  h.effect();
  calls[1].resolve({ overall_decision: 'PASS' });
  await Promise.resolve();
  assert.equal(h.render(next).props.children[1].props.role, 'status');
  assert.deepEqual(calls.map(row => row.id), [scanId, scanId, 'scn_' + '2'.repeat(26)]);
});
