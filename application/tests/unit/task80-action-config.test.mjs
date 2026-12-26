import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const root = new URL('../../../', import.meta.url);
const read = path => readFileSync(new URL(path, root), 'utf8');
const packageJson = process.env.OPENGUARD_TEST_YAML_PACKAGE_JSON;
assert.ok(packageJson, 'Set OPENGUARD_TEST_YAML_PACKAGE_JSON to the pinned yaml package');
const load = createRequire(packageJson);
assert.equal(load('./package.json').version, '2.9.0');
const { parse } = load('yaml');
const expression = value => '${{ ' + value + ' }}';

test('the composite Action declares the full contract and gates after evidence publication', () => {
  const action = parse(read('action.yml'));
  const inputs = {
    target: '.', usage: '', 'target-license': '', policy: '', waivers: '', baseline: '',
    'strict-baseline-context': 'false', 'fail-on': '', 'single-root': 'false',
    'sbom-format': 'none', 'upload-sarif': 'false', 'sarif-category': 'openguard',
    summary: 'true', 'output-dir': '', 'python-executable': '',
    mode: 'full', 'diff-base': '', 'diff-head': '', 'pr-comment-path': '',
  };
  const outputs = [
    'exit-code', 'overall-decision', 'report-file', 'markdown-file', 'sarif-file', 'cyclonedx-file', 'spdx-file',
    'pr-comment-path',
  ];
  assert.deepEqual(Object.fromEntries(Object.entries(action.inputs).map(([key, value]) => [key, value.default])), inputs);
  assert.deepEqual(Object.keys(action.outputs), outputs);
  for (const output of outputs) {
    assert.equal(action.outputs[output].value, expression('steps.openguard-scan.outputs.' + output));
  }
  assert.equal(action.runs.using, 'composite');
  const [python, install, scan, upload, gate] = action.runs.steps;
  assert.equal(action.runs.steps.length, 5);
  assert.equal(python.uses, 'actions/setup-python@v6');
  assert.equal(python.with['python-version'], '3.12');
  assert.equal(python.if, "${{ inputs.python-executable == '' }}");
  assert.equal(install.if, python.if);
  assert.match(install.run, /--disable-pip-version-check --only-binary=:all: -r "\$GITHUB_ACTION_PATH\/deployment\/requirements\.lock"/);
  assert.equal(scan.id, 'openguard-scan');
  for (const input of Object.keys(inputs)) {
    const env = 'INPUT_' + input.toUpperCase().replaceAll('-', '_');
    assert.equal(scan.env[env], expression('inputs.' + input));
  }
  assert.match(scan.run, /"\$interpreter" -B "\$GITHUB_ACTION_PATH\/deployment\/action_runner\.py" --defer-gate-exit/);
  assert.equal(upload.uses, 'github/codeql-action/upload-sarif@v3');
  assert.equal(upload.if, "${{ inputs.upload-sarif == 'true' && steps.openguard-scan.outputs.sarif-file != '' && steps.openguard-scan.outputs.exit-code != '2' }}");
  assert.deepEqual(upload.with, {
    sarif_file: '${{ steps.openguard-scan.outputs.sarif-file }}', category: '${{ inputs.sarif-category }}',
  });
  assert.equal(gate.if, "${{ always() && steps.openguard-scan.outputs.exit-code != '' && steps.openguard-scan.outputs.exit-code != '0' }}");
  assert.deepEqual(gate.env, { OG_EXIT_CODE: '${{ steps.openguard-scan.outputs.exit-code }}' });
  assert.match(gate.run, /1\|2\) exit "\$OG_EXIT_CODE"/);
  for (const step of action.runs.steps.filter(step => step.run)) {
    assert.equal(step.shell, 'bash');
    assert.ok(step.env);
    assert.ok(!step.run.includes('${{'));
  }
});

test('the copyable example runs on pull_request with read permissions and keeps failed-gate artifacts', () => {
  const source = read('deployment/examples/openguard-pr-gate.yml');
  const workflow = parse(source);
  assert.deepEqual(workflow.on, { pull_request: null });
  assert.deepEqual(workflow.permissions, { contents: 'read' });
  assert.match(source, /#.*security-events: write/);
  assert.doesNotMatch(source, /pull_request_target|secrets\s*\./);
  const [checkout, scan, upload] = workflow.jobs.openguard.steps;
  const [sourceCheckout, diff, evidence] = workflow.jobs['changed-scope'].steps;
  assert.equal(sourceCheckout.with['fetch-depth'], 0);
  assert.equal(sourceCheckout.with['persist-credentials'], false);
  assert.equal(diff.with.mode, 'diff-gate');
  assert.equal(diff.with['diff-base'], expression('github.event.pull_request.base.sha'));
  assert.equal(diff.with['diff-head'], expression('github.event.pull_request.head.sha'));
  assert.ok(evidence.with.path.includes(expression('steps.changes.outputs.pr-comment-path')));
  assert.equal(checkout.uses, 'actions/checkout@v5');
  assert.equal(checkout.with['persist-credentials'], false);
  assert.equal(scan.uses, 'mumingce-star/OpenGuard@v3.0.0');
  for (const name of ['usage', 'fail-on', 'policy', 'waivers', 'baseline', 'sbom-format', 'upload-sarif', 'summary']) {
    assert.ok(Object.hasOwn(scan.with, name));
  }
  assert.equal(scan.with['upload-sarif'], 'false');
  assert.equal(upload.uses, 'actions/upload-artifact@v4');
  assert.equal(upload.if, "${{ always() && steps.openguard.outputs.report-file != '' }}");
  for (const output of ['report-file', 'markdown-file', 'sarif-file', 'cyclonedx-file', 'spdx-file']) {
    assert.ok(upload.with.path.includes(expression('steps.openguard.outputs.' + output)));
  }
});

test('only the existing CI workflow is triggered in the product repository', () => {
  assert.deepEqual(readdirSync(new URL('.github/workflows/', root)).sort(), ['openguard-ci.yml']);
});
