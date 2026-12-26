import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {test} from 'node:test';

const root = new URL('../../../', import.meta.url);
const read = path => readFileSync(new URL(path, root), 'utf8');
const packageJson = process.env.OPENGUARD_TEST_YAML_PACKAGE_JSON;
assert.ok(packageJson, 'Set OPENGUARD_TEST_YAML_PACKAGE_JSON to the pinned yaml package');
const load = createRequire(packageJson);
assert.equal(load('./package.json').version, '2.9.0');
const {parse} = load('yaml');

test('Docker image pins Python, keeps runtime private and serves as non-root', () => {
  const file = read('Dockerfile');
  assert.match(file, /^FROM python:3\.12-slim\b/m);
  assert.match(file, /deployment\/requirements\.lock/);
  assert.match(file, /apt-get[^\n]*install[^\n]*--no-install-recommends[^\n]*\bgit\b/);
  assert.match(file, /\/var\/lib\/apt\/lists/);
  assert.match(file, /\/opt\/openguard-venv\/bin\/python/);
  assert.match(file, /\b0700\b[^\n]*\/app\/runtime/);
  assert.match(file, /^USER openguard\s*$/m);
  assert.match(file, /^HEALTHCHECK[^\n]*127\.0\.0\.1:8000\/healthz/m);
  assert.match(file, /^CMD \["\/opt\/openguard-venv\/bin\/python", "-B", "openguard\.py", "serve", "--host", "0\.0\.0\.0", "--port", "8000"\]\s*$/m);
});

test('Compose only publishes loopback and caps privileges', () => {
  const model = parse(read('docker-compose.yml'));
  const app = model.services.openguard;
  const hostPort = '${OPENGUARD_HOST_PORT:-8000}';
  assert.equal(app.build, '.');
  assert.deepEqual(app.ports, [`127.0.0.1:${hostPort}:8000`]);
  assert.deepEqual(app.volumes, ['openguard_runtime:/app/runtime']);
  assert.equal(app.environment.OPENGUARD_CONTAINER_MODE, '1');
  assert.equal(app.environment.OPENGUARD_PUBLIC_PORT, hostPort);
  assert.equal(app.environment.OPENGUARD_OLLAMA_DOCKER_HOST, '${OPENGUARD_OLLAMA_DOCKER_HOST:-0}');
  assert.deepEqual(app.extra_hosts, ['host.docker.internal:host-gateway']);
  assert.equal(app.init, true);
  assert.deepEqual(app.security_opt, ['no-new-privileges:true']);
  assert.equal(app.restart, 'unless-stopped');
  assert.ok(!('privileged' in app) && !('network_mode' in app));
  assert.ok(Object.hasOwn(model.volumes, 'openguard_runtime'));
});

test('Container context excludes private override and runtime files', () => {
  const ignores = read('.dockerignore').split(/\r?\n/);
  for (const path of [
    '.git', 'runtime', 'tmp-data', '**/__pycache__', '**/*.pyc', '**/.pytest_cache',
    'application/frontend/node_modules', '**/.DS_Store', '**/.env',
  ]) assert.ok(ignores.includes(path), path);
  assert.ok(!ignores.includes('web'));
});

test('CI has read-only permissions and runs the three requested paths', () => {
  const input = read('.github/workflows/openguard-ci.yml');
  const workflow = parse(input);
  assert.deepEqual(workflow.permissions, {contents: 'read'});
  assert.deepEqual(workflow.on.push.branches, ['feat/**', 'release/**', 'main']);
  assert.ok(Object.hasOwn(workflow.on, 'pull_request') && Object.hasOwn(workflow.on, 'workflow_dispatch'));
  assert.ok(!Object.hasOwn(workflow.on, 'pull_request_target'));
  assert.doesNotMatch(input, /secrets\s*\.|ghp_[A-Za-z0-9]+|BEGIN [A-Z ]*PRIVATE KEY/);
  const python = workflow.jobs['cross-platform-python-and-selftest'];
  assert.deepEqual(python.strategy.matrix.os, ['ubuntu-latest', 'macos-latest']);
  assert.equal(python['runs-on'], '${{ matrix.os }}');
  const run = job => job.steps.map(step => step.run ?? '').join('\n');
  assert.match(run(python), /openguard\.py check/);
  assert.match(run(python), /openguard\.py self-test/);
  assert.match(run(python), /pytest/);
  const front = run(workflow.jobs['frontend-node-and-build']);
  for (const command of ['pnpm install --frozen-lockfile', 'tsc', 'test', 'vite build']) assert.ok(front.includes(command), command);
  const dockerJob = workflow.jobs['docker-build-and-smoke'];
  const docker = run(dockerJob);
  for (const command of ['docker build', 'id -u', 'openguard.py self-test', '127.0.0.1:18000', '/healthz', 'docker stop', 'State.ExitCode']) assert.ok(docker.includes(command), command);
  const smoke = dockerJob.steps.find(step => step.name === 'Check the mapped HTTP endpoints and graceful stop');
  assert.ok(smoke);
  const script = smoke.run.replace(/\\\r?\n\s*/g, ' ');
  assert.match(script, /docker run[^)\n]* -e OPENGUARD_PUBLIC_PORT=18000\s+--publish 127\.0\.0\.1:18000:8000/);
  assert.match(script, /status=\$\(curl --noproxy '\*' --silent --max-time 5 -H 'Host: evil\.example:18000' --output \/dev\/null --write-out '%\{http_code\}' http:\/\/127\.0\.0\.1:18000\/healthz\)\s+test "\$status" = 403/);
});

test('CI env expressions respect their scopes and share step-local capture paths', () => {
  const workflow = parse(read('.github/workflows/openguard-ci.yml'));
  const checkEnv = (env, scope, unavailable) => {
    for (const [key, value] of Object.entries(env ?? {})) {
      if (typeof value !== 'string') continue;
      for (const [, expression] of value.matchAll(/\$\{\{([\s\S]+?)\}\}/g)) {
        const withoutStrings = expression.replace(/'(?:[^']|'')*'/g, '');
        assert.doesNotMatch(withoutStrings, unavailable, scope + '.env.' + key);
      }
    }
  };

  checkEnv(workflow.env, 'workflow', /(?<![\w.])(?:runner|steps|job|strategy|matrix)\s*(?:\.|\[)/i);
  for (const [name, job] of Object.entries(workflow.jobs)) {
    checkEnv(job.env, name, /(?<![\w.])(?:runner|steps|job|strategy)\s*(?:\.|\[)/i);
  }

  const frontend = workflow.jobs['frontend-node-and-build'];
  assert.deepEqual(frontend.env, {TASK37_CAPTURE_TAG: 'github-ci'});
  const task78 = 'OPENGUARD_TASK78_CAPTURE';
  const task79 = 'OPENGUARD_TASK79_CAPTURE';
  const capture78 = '${{ runner.temp }}/task78-compliance-diff.json';
  const capture79 = '${{ runner.temp }}/task79-sbom-capture.json';
  const envFor = name => frontend.steps.find(step => step.name === name).env;
  assert.equal(envFor('Generate TASK78 compliance comparison evidence')[task78], capture78);
  assert.equal(envFor('Generate TASK79 SBOM download evidence')[task79], capture79);
  const consumers = envFor('TypeScript and frontend Node tests');
  assert.equal(consumers[task78], capture78);
  assert.equal(consumers[task79], capture79);
});

test('CI binds live TASK89 evidence and runs both v3.3 copy and contract gates', () => {
  const workflow = parse(read('.github/workflows/openguard-ci.yml'));
  const {steps} = workflow.jobs['frontend-node-and-build'];
  const producer = steps.find(step => step.id === 'task89_capture');
  const consumer = steps.find(step => step.name === 'TypeScript and frontend Node tests');
  const capture = '${{ runner.temp }}/task89-lockfile-capture.json';
  const newKeys = ['OPENGUARD_TASK89_CAPTURE', 'OPENGUARD_V33_CAPTURE',
    'OPENGUARD_V33_CAPTURE_MODE', 'OPENGUARD_V33_CAPTURE_SHA256'];
  for (const scope of [workflow, ...Object.values(workflow.jobs)]) {
    for (const key of newKeys) assert.ok(!Object.hasOwn(scope.env ?? {}, key), key);
  }

  assert.ok(producer && consumer && steps.indexOf(producer) < steps.indexOf(consumer));
  assert.equal(producer.name, 'Generate TASK89 lockfile workbench evidence');
  assert.equal(producer.env.OPENGUARD_TASK89_CAPTURE, capture);
  assert.equal(producer.env.PYTHONPATH, 'application/backend:application');
  assert.equal(producer.env.GIT_ALLOW_PROTOCOL, 'file');
  assert.match(producer.run, /^python -B -m pytest -q -p no:cacheprovider application\/tests\/unit\/test_task89_lockfiles_and_dogfooding\.py$/m);
  assert.match(producer.run, /hashlib\.sha256\(raw\)\.hexdigest\(\).*>> "\$GITHUB_OUTPUT"/);
  assert.equal(consumer.env.OPENGUARD_V33_CAPTURE, capture);
  assert.equal(consumer.env.OPENGUARD_V33_CAPTURE_MODE, 'live');
  assert.equal(consumer.env.OPENGUARD_V33_CAPTURE_SHA256, '${{ steps.task89_capture.outputs.sha256 }}');
  assert.match(consumer.run, /^node --test tests\/v33-lockfiles-workbench\.test\.mjs$/m);
  assert.match(consumer.run, /^node --test tests\/v33b-copy-clarity\.test\.mjs$/m);

  const core = workflow.jobs['cross-platform-python-and-selftest'].steps
    .find(step => step.name === 'Run the core Python gates');
  assert.match(core.run, /tests\/unit\/test_task89_lockfiles_and_dogfooding\.py\b/);
  assert.match(core.run, /tests\/unit\/test_task89b_copy_clarity\.py\b/);
});

test('CI binds live TASK92 evidence and runs the v3.4 AI compliance gates', () => {
  const workflow = parse(read('.github/workflows/openguard-ci.yml'));
  const frontend = workflow.jobs['frontend-node-and-build'];
  const {steps} = frontend;
  const task89 = steps.find(step => step.id === 'task89_capture');
  const producer = steps.find(step => step.id === 'task92_capture');
  const setup = steps.find(step => step.name === 'Set up pnpm and install the frozen frontend dependencies');
  const consumer = steps.find(step => step.name === 'TypeScript and frontend Node tests');
  const capture = '${{ runner.temp }}/task92-ai-compliance-capture.json';
  const captureKeys = ['OPENGUARD_TASK92_CAPTURE', 'OPENGUARD_V34_CAPTURE',
    'OPENGUARD_V34_CAPTURE_MODE', 'OPENGUARD_V34_CAPTURE_SHA256'];

  for (const scope of [workflow, ...Object.values(workflow.jobs)]) {
    for (const key of captureKeys) assert.ok(!Object.hasOwn(scope.env ?? {}, key), key);
  }
  assert.ok(task89 && producer && setup && consumer);
  assert.equal(steps.indexOf(producer), steps.indexOf(task89) + 1);
  assert.equal(steps.indexOf(setup), steps.indexOf(producer) + 1);
  assert.ok(steps.indexOf(setup) < steps.indexOf(consumer));
  assert.equal(producer.name, 'Generate TASK92 AI compliance workbench evidence');
  assert.deepEqual(producer.env, {
    OPENGUARD_TASK92_CAPTURE: capture,
    PYTHONPATH: 'application/backend:application',
    GIT_ALLOW_PROTOCOL: 'file',
  });
  assert.match(producer.run, /^python -B -m pytest -q -p no:cacheprovider application\/tests\/unit\/test_task92_ai_asset_compliance\.py$/m);
  assert.match(producer.run, /os\.environ\["OPENGUARD_TASK92_CAPTURE"\].*print\("sha256=" \+ hashlib\.sha256\(raw\)\.hexdigest\(\)\).*>> "\$GITHUB_OUTPUT"/);
  assert.equal(consumer.env.OPENGUARD_V34_CAPTURE, capture);
  assert.equal(consumer.env.OPENGUARD_V34_CAPTURE_MODE, 'live');
  assert.equal(consumer.env.OPENGUARD_V34_CAPTURE_SHA256, '${{ steps.task92_capture.outputs.sha256 }}');
  assert.match(consumer.run, /^node --test tests\/v33b-copy-clarity\.test\.mjs\nnode --test tests\/v34-ai-compliance-workbench\.test\.mjs\nnavigation_tools=/m);

  const core = workflow.jobs['cross-platform-python-and-selftest'].steps
    .find(step => step.name === 'Run the core Python gates');
  assert.match(core.run, /tests\/unit\/test_task92_ai_asset_compliance\.py\b/);
});

test('CI binds live TASK95 evidence and runs the v3.5 source-header and container compliance gates', () => {
  const workflow = parse(read('.github/workflows/openguard-ci.yml'));
  const frontend = workflow.jobs['frontend-node-and-build'];
  const {steps} = frontend;
  const setup = steps.find(step => step.name === 'Set up pnpm and install the frozen frontend dependencies');
  const producer = steps.find(step => step.id === 'task95_capture');
  const consumer = steps.find(step => step.name === 'TypeScript and frontend Node tests');
  const capture = '${{ runner.temp }}/task95-source-container-capture.json';
  const captureKeys = ['OPENGUARD_TASK95_CAPTURE', 'OPENGUARD_V35_CAPTURE',
    'OPENGUARD_V35_CAPTURE_MODE', 'OPENGUARD_V35_CAPTURE_SHA256'];

  for (const scope of [workflow, ...Object.values(workflow.jobs)]) {
    for (const key of captureKeys) assert.ok(!Object.hasOwn(scope.env ?? {}, key), key);
  }
  assert.ok(setup && producer && consumer);
  assert.equal(steps.indexOf(producer), steps.indexOf(setup) + 1);
  assert.ok(steps.indexOf(producer) < steps.indexOf(consumer));
  assert.equal(producer.name, 'Generate TASK95 source-header and container compliance workbench evidence');
  assert.deepEqual(producer.env, {
    OPENGUARD_TASK95_CAPTURE: capture,
    PYTHONPATH: 'application/backend:application',
    GIT_ALLOW_PROTOCOL: 'file',
  });
  assert.match(producer.run, /^python -B -m pytest -q -p no:cacheprovider application\/tests\/unit\/test_task95_source_and_container_compliance\.py$/m);
  assert.match(producer.run, /os\.environ\["OPENGUARD_TASK95_CAPTURE"\].*print\("sha256=" \+ hashlib\.sha256\(raw\)\.hexdigest\(\)\).*>> "\$GITHUB_OUTPUT"/);
  assert.equal(consumer.env.OPENGUARD_V35_CAPTURE, capture);
  assert.equal(consumer.env.OPENGUARD_V35_CAPTURE_MODE, 'live');
  assert.equal(consumer.env.OPENGUARD_V35_CAPTURE_SHA256, '${{ steps.task95_capture.outputs.sha256 }}');
  assert.match(consumer.run, /^node --test tests\/v35-source-container-workbench\.test\.mjs$/m);

  const core = workflow.jobs['cross-platform-python-and-selftest'].steps
    .find(step => step.name === 'Run the core Python gates');
  assert.match(core.run, /tests\/unit\/test_task95_source_and_container_compliance\.py\b/);
});

test('CI binds live TASK98 evidence and runs the v3.6 bundle and portfolio compliance gates', () => {
  const workflow = parse(read('.github/workflows/openguard-ci.yml'));
  const frontend = workflow.jobs['frontend-node-and-build'];
  const {steps} = frontend;
  const task95 = steps.find(step => step.id === 'task95_capture');
  const producer = steps.find(step => step.id === 'task98_capture');
  const consumer = steps.find(step => step.name === 'TypeScript and frontend Node tests');
  const capture = '${{ runner.temp }}/task98-bundle-portfolio-capture.json';
  const captureKeys = ['OPENGUARD_TASK98_CAPTURE', 'OPENGUARD_V36_CAPTURE',
    'OPENGUARD_V36_CAPTURE_MODE', 'OPENGUARD_V36_CAPTURE_SHA256'];

  for (const scope of [workflow, ...Object.values(workflow.jobs)]) {
    for (const key of captureKeys) assert.ok(!Object.hasOwn(scope.env ?? {}, key), key);
  }
  assert.ok(task95 && producer && consumer);
  assert.equal(steps.indexOf(producer), steps.indexOf(task95) + 1);
  assert.ok(steps.indexOf(producer) < steps.indexOf(consumer));
  assert.equal(producer.name, 'Generate TASK98 bundle and portfolio workbench evidence');
  assert.deepEqual(producer.env, {
    OPENGUARD_TASK98_CAPTURE: capture,
    PYTHONPATH: 'application/backend:application',
    GIT_ALLOW_PROTOCOL: 'file',
  });
  assert.match(producer.run, /^python -B -m pytest -q -p no:cacheprovider application\/tests\/unit\/test_task98_bundle_and_portfolio\.py$/m);
  assert.match(producer.run, /os\.environ\["OPENGUARD_TASK98_CAPTURE"\].*print\("sha256=" \+ hashlib\.sha256\(raw\)\.hexdigest\(\)\).*>> "\$GITHUB_OUTPUT"/);
  assert.equal(consumer.env.OPENGUARD_V36_CAPTURE, capture);
  assert.equal(consumer.env.OPENGUARD_V36_CAPTURE_MODE, 'live');
  assert.equal(consumer.env.OPENGUARD_V36_CAPTURE_SHA256, '${{ steps.task98_capture.outputs.sha256 }}');
  assert.match(consumer.run, /^node --test tests\/v36-bundle-portfolio-workbench\.test\.mjs$/m);

  const core = workflow.jobs['cross-platform-python-and-selftest'].steps
    .find(step => step.name === 'Run the core Python gates');
  assert.match(core.run, /tests\/unit\/test_task98_bundle_and_portfolio\.py\b/);
  const smoke = workflow.jobs['cross-platform-python-and-selftest'].steps
    .find(step => step.name === 'Smoke-test the offline headless scan');
  assert.match(smoke.run, /openguard\.py bundle samples\/is-number-7\.0\.0-derived\.zip/);
  assert.match(smoke.run, /openguard\.py portfolio samples\/is-number-7\.0\.0-derived\.zip/);
});

test('CI runs v3.7 offline gates and binds the workbench to its own producer', () => {
  const workflow = parse(read('.github/workflows/openguard-ci.yml'));
  const steps = workflow.jobs['frontend-node-and-build'].steps;
  const producer = steps.find(step => step.id === 'task101_capture');
  const consumer = steps.find(step => step.name === 'TypeScript and frontend Node tests');
  const capture = '$' + '{{ runner.temp }}/task101-governance-capture.json';
  const python = workflow.jobs['cross-platform-python-and-selftest'];
  for (const scope of [workflow, ...Object.values(workflow.jobs)]) {
    for (const key of Object.keys(scope.env ?? {})) assert.doesNotMatch(key, /TASK101_CAPTURE|V37_CAPTURE/);
  }
  assert.ok(steps.indexOf(producer) < steps.indexOf(consumer));
  assert.equal(producer.env.OPENGUARD_TASK101_CAPTURE, capture);
  assert.match(producer.run, /test_task101_verify_trends_diffgate\.py::test_task101_live_capture/);
  assert.match(producer.run, /hashlib\.sha256\(raw\)\.hexdigest\(\).*>> "\$GITHUB_OUTPUT"/);
  assert.equal(consumer.env.OPENGUARD_V37_CAPTURE, capture);
  assert.equal(consumer.env.OPENGUARD_V37_CAPTURE_MODE, 'live');
  assert.equal(consumer.env.OPENGUARD_V37_CAPTURE_SHA256, '$' + '{{ steps.task101_capture.outputs.sha256 }}');
  assert.match(consumer.run, /^node --test tests\/v37-trends-diffgate-workbench\.test\.mjs$/m);
  assert.equal(steps.find(step => step.run === 'pnpm exec vite build').env.VITE_ACCOUNT_AUTH, '1');
  const core = python.steps.find(step => step.name === 'Run the core Python gates');
  assert.match(core.run, /--rootdir=\./);
  assert.match(core.run, /backend\/tests\/test_task101_verify_trends_diffgate\.py/);
  const smoke = python.steps.find(step => step.name === 'Smoke-test the offline headless scan');
  for (const token of ['verify-bundle', '--export-tasks', 'diff-gate', '--pr-comment']) {
    assert.ok(smoke.run.includes(token), token);
  }
});

test('CI binds TASK103 snapshots to the v3.8 workbench and both Python hosts', () => {
  const workflow = parse(read('.github/workflows/openguard-ci.yml'));
  const steps = workflow.jobs['frontend-node-and-build'].steps;
  const generate = steps.find(step => step.id === 'task103_capture');
  const consume = steps.find(step => step.name === 'TypeScript and frontend Node tests');
  for (const scope of [workflow, ...Object.values(workflow.jobs)]) {
    for (const name of Object.keys(scope.env ?? {})) assert.doesNotMatch(name, /TASK103_CAPTURE|V38_CAPTURE/);
  }
  const capture = '$' + '{{ runner.temp }}/task103-modern-capture.json';
  assert.ok(steps.indexOf(generate) < steps.indexOf(consume));
  assert.deepEqual(generate.env, {
    OPENGUARD_TASK103_CAPTURE: capture, PYTHONPATH: 'application/backend:application', GIT_ALLOW_PROTOCOL: 'file',
  });
  assert.match(generate.run, /application\/backend\/tests\/test_task103_modern_ecosystems\.py::test_task103_live_capture/);
  assert.match(generate.run, /os\.environ\["OPENGUARD_TASK103_CAPTURE"\].*hashlib\.sha256\(raw\)\.hexdigest\(\).*>> "\$GITHUB_OUTPUT"/);
  assert.equal(consume.env.OPENGUARD_V38_CAPTURE, capture);
  assert.equal(consume.env.OPENGUARD_V38_CAPTURE_MODE, 'live');
  assert.equal(consume.env.OPENGUARD_V38_CAPTURE_SHA256, '$' + '{{ steps.task103_capture.outputs.sha256 }}');
  assert.match(consume.run, /^node --test tests\/v38-modern-ecosystems-workbench\.test\.mjs$/m);
  const python = workflow.jobs['cross-platform-python-and-selftest'];
  assert.deepEqual(python.strategy.matrix.os, ['ubuntu-latest', 'macos-latest']);
  const core = python.steps.find(step => step.name === 'Run the core Python gates');
  assert.match(core.run, /backend\/tests\/test_task103_modern_ecosystems\.py/);
  const smoke = python.steps.find(step => step.name === 'Smoke-test the offline headless scan');
  for (const sample of ['uv.lock', 'poetry.lock', 'Pipfile.lock', 'composer.json', 'composer.lock',
    'packages.lock.json', 'vcpkg.json', 'pkg:composer/', 'pkg:nuget/', 'pkg:generic/', 'verify-bundle']) {
    assert.ok(smoke.run.includes(sample), sample);
  }
});
