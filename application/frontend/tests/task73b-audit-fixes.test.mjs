import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import { loadPanel, scanId, validReport } from './license-compatibility-fixture.mjs';
import { runtime } from './runtime.mjs';

const app = runtime();
const api = app.load('services/licenseCompatibility.ts');
const { LicenseCompatibilityPanel, LicenseCompatibilityView } = loadPanel();

function workbenchScan(project) {
  const { adaptApiScan } = app.load('services/scans.ts');
  const status = { scan_id: scanId, status: 'completed', stage: 'completed', progress: 100, errors: [] };
  const list = { items: [], total: 0 };
  const run = project === undefined ? null : { id: scanId, status: 'completed', project,
    licenses: [], remediations: [], components: [], evidence: [], ai_assets: [], findings: [] };
  return adaptApiScan(scanId, status, list, list, [], run);
}

function usageView(project) {
  const scan = workbenchScan(project);
  const { usageSource } = LicenseCompatibilityPanel({ scan }).props;
  const report = validReport();
  return renderToStaticMarkup(React.createElement(LicenseCompatibilityView, {
    report, usageSource, loading: false, error: null, targetChoice: '', statusFilter: '',
    onTargetChange() {}, onStatusFilterChange() {}, onRetry() {},
  }));
}

test('workbench distinguishes absent or explicit declarations from effective compatibility assumptions', () => {
  assert.match(usageView({}), /源码修改：用途尚未声明 · 当前按默认否试算/);
  assert.match(usageView(undefined), /源码修改：声明来源未获取 · 本次按否试算/);
  const html = usageView({ usage: { commercial: false, distributed: true, modified: false } });
  assert.match(html, /商业用途：声明为否 · 本次按是试算/);
  assert.match(html, /对外分发：是/);
  assert.match(html, /源码修改：否/);
  assert.match(html, /网络服务：用途尚未声明 · 当前按默认否试算/);
});

test('compatibility decoder accepts 101 non-BMP code points and rejects 201', () => {
  const report = validReport();
  const version = '𝟙'.repeat(101);
  assert.equal(version.length, 202);
  report.target_assessments[0].version = version;
  assert.equal(api.validateLicenseCompatibility(report, scanId).target_assessments[0].version, version);
  report.target_assessments[0].version = '𝟙'.repeat(201);
  assert.throws(() => api.validateLicenseCompatibility(report, scanId));
});

test('unusable lock declaration has an explicit workbench rule label', () => {
  assert.equal(api.compatibilityRuleLabel('COMPAT-DEPENDENCY-DECLARATION-REJECTED'), '锁文件许可声明未采纳');
});

const pageCode = ts.transpileModule(readFileSync(new URL('../src/pages/ReportV2.tsx', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
}).outputText;

function collect(node, predicate) {
  if (node == null) return [];
  if (Array.isArray(node)) return node.flatMap(child => collect(child, predicate));
  if (typeof node !== 'object') return [];
  return [...(predicate(node) ? [node] : []), ...collect(node.props.children, predicate)];
}

function mountReport() {
  const slots = [], effects = [], navigations = [], reports = [], notices = [];
  let index, dirty = true, tree, queue;
  const hooks = {
    useState(initial) {
      const i = index++;
      if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial;
      return [slots[i], next => {
        const value = typeof next === 'function' ? next(slots[i]) : next;
        if (!Object.is(slots[i], value)) { slots[i] = value; dirty = true; }
      }];
    },
    useRef(initial) { return slots[index++] ??= { current: initial }; },
    useEffect(effect, deps) {
      const i = index++;
      if (!effects[i] || deps.some((v, j) => !Object.is(v, effects[i].deps[j]))) {
        queue.push(() => {
          effects[i]?.cleanup?.();
          effects[i] = { deps, cleanup: effect() };
        });
      }
    },
  };
  function deferredRecord(entries, args) {
    return new Promise((resolve, reject) => entries.push({ args, resolve, reject }));
  }
  const jsx = (type, props) => ({ type, props });
  const services = {
    react: hooks, 'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'fragment' },
    '../services/reportV2': { readReportReferences: () => [], reportCreateKeyScope: () => 'standard',
      loadReportAssessmentChoices: async () => ({ items: [{ id: 'A', version: 1 }, { id: 'B', version: 2 }], selectedId: 'A' }),
      reportCreateControl: () => ({ label: 'archive' }), reportP2ContextUrl: () => null,
      createReportV2: (...args) => deferredRecord(reports, args) },
    '../services/noticeDrafts': { createNoticeDraft: (...args) => deferredRecord(notices, args) },
    '../services/remediationTasks': { listAllTasks: async () => [] },
    '../components/ui': { useNotice: () => () => {}, ActionButton: 'button' }, '../services/scans': {},
  };
  const exports = {};
  vm.runInNewContext(pageCode, { exports, require: name => services[name], crypto, AbortController });
  const props = { scan: { mode: 'api', id: scanId }, query: new URLSearchParams(), open: (...args) => navigations.push(args) };
  async function settle() {
    for (let pass = 0; pass < 25; pass++) {
      if (dirty) {
        dirty = false; index = 0; queue = [];
        tree = exports.ReportV2(props);
        queue.forEach(run => run());
      }
      await new Promise(setImmediate);
      if (!dirty) return;
    }
    assert.fail('report page failed to settle');
  }
  return { settle, navigations, reports, notices,
    saveRef: () => collect(tree, n => n.type === 'details' && n.props.className === 'og-archive-save')[0].props.ref,
    unmount: () => effects.forEach(e => e.cleanup?.()),
    click: name => {
      const button = collect(tree, n => n.type === 'button' && n.props.onClick?.name === name)[0];
      assert.ok(button && !button.props.disabled, name);
      return button.props.onClick();
    },
    select: value => {
      const control = collect(tree, n => n.type === 'select' && !n.props.name)[0];
      assert.ok(control && !control.props.disabled);
      control.props.onChange({ target: { value } });
    },
  };
}

test('late archive succeeds on server without navigating after unmount', async () => {
  const page = mountReport();
  await page.settle();
  const saved = page.click('create');
  assert.equal(page.reports[0].args[1], 'A');
  page.unmount();
  page.reports[0].resolve({ snapshot_id: 'fixed-A' });
  await saved;
  assert.deepEqual(page.navigations, []);
});

test('unmount commit detaches the save section before passive cleanups', async () => {
  const page = mountReport();
  await page.settle();
  const ref = page.saveRef();
  const section = { isConnected: true };
  ref.current = section;
  const saved = page.click('create');
  ref.current = null;
  section.isConnected = false;
  page.reports[0].resolve({ snapshot_id: 'fixed-after-detach' });
  await saved;
  assert.deepEqual(page.navigations, []);
  page.unmount();
});

test('late NOTICE cannot attach to another assessment or a new generation of the original selection', async () => {
  for (const sequence of [['B'], ['B', 'A']]) {
    const page = mountReport();
    await page.settle();
    const pending = page.click('createNotice');
    assert.equal(page.notices[0].args[1], 'A');
    for (const next of sequence) { page.select(next); await page.settle(); }
    page.notices[0].resolve({ draft_id: 'notice-A', content_hash: 'a'.repeat(64), entries: [], coverage_gaps: [] });
    await pending; await page.settle();
    const saving = page.click('create');
    assert.equal(page.reports[0].args[1], sequence.at(-1));
    assert.equal(page.reports[0].args[4].length, 0);
    page.reports[0].resolve({ snapshot_id: 'fixed-current' });
    await saving;
    assert.deepEqual(page.navigations, [[sequence.at(-1), 'fixed-current']]);
  }
});
