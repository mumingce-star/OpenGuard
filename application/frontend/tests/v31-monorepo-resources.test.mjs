import assert from 'node:assert/strict';
import test from 'node:test';
import { runtime } from './runtime.mjs';

const h = runtime();
const model = h.load('services/model.ts');
const presentation = h.load('services/assessmentPresentation.ts');
const resources = [
  { id: 'root', name: 'root', manifestPath: 'package.json', ecosystem: 'npm', detectedBy: ['manifest'] },
  { id: 'a', name: 'a', manifestPath: 'packages/a/package.json', ecosystem: 'npm', detectedBy: ['manifest', 'lock'] },
  { id: 'b', name: 'b', manifestPath: 'services/b/pyproject.toml', ecosystem: 'pypi', detectedBy: ['manifest'] },
  { id: 'no-root', name: 'unbound', ecosystem: 'npm', detectedBy: ['lock'] },
  { id: 'unknown', name: 'unbound', ecosystem: null },
];

test('only observed roots create directories, and absence never implies top-level membership', () => {
  const groups = model.groupObservedRoots(resources, { root: '.', a: 'packages/a', b: 'services/b' });
  assert.deepEqual(JSON.parse(JSON.stringify(groups.map(({ directory, rows }) => [directory, rows.map(row => row.id)]))), [
    ['.', ['root']], ['packages/a', ['a']], ['services/b', ['b']], [null, ['no-root', 'unknown']],
  ]);
});

test('ecosystem and detector filters intersect and preserve the underlying unknown attribution', () => {
  const ids = query => [...model.filterResources({ resources, risks: [] }, new URLSearchParams(query))].map(item => item.id);
  assert.deepEqual(ids('ecosystem=npm&detected_by=lock'), ['a', 'no-root']);
  assert.deepEqual(ids('ecosystem=pypi'), ['b']);
  assert.deepEqual(ids('ecosystem=unknown&detected_by=__missing__'), ['unknown']);
  assert.deepEqual(ids('ecosystem=npm&detected_by=lock&q=unbound'), ['no-root']);
});

test('both discovery limit codes explain incompleteness without treating unknown diagnoses as truncation', () => {
  for (const [code, limit] of [['monorepo_depth_limit_exceeded', '4 层'], ['monorepo_root_limit_exceeded', '16 个']]) {
    assert.equal(presentation.isMonorepoLimit(code), true);
    const result = presentation.presentDiagnostic({ code, message: 'source diagnostic' });
    assert.ok(result.title.includes(limit));
    assert.match(result.detail, /仍待核查/);
  }
  assert.equal(presentation.isMonorepoLimit('scan_incomplete'), false);
});
