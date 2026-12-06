import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const require = createRequire(import.meta.url);
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');

function ui() {
  const module = { exports: {} };
  const jsx = read('../src/components/ui.tsx');
  const source = ts.transpileModule(jsx, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInNewContext(source, { module, exports: module.exports,
    require: id => id.startsWith('.') ? {} : require(id) });
  return module.exports;
}

test('loading announces read progress, and read failures announce the actual error with a retry action', () => {
  const { LoadingDots, ReadFailure, Empty } = ui();
  const loading = renderToStaticMarkup(React.createElement(LoadingDots, { label: '正在读取任务' }));
  assert.match(loading, /role="status" aria-live="polite"/);
  const retry = () => {};
  const markup = renderToStaticMarkup(React.createElement(ReadFailure, { title: '历史读取失败', error: '连接中断', retry }));
  assert.match(markup, /role="alert">连接中断/);
  assert.match(markup, /<button type="button">重试读取<\/button>/);
  assert.match(renderToStaticMarkup(React.createElement(Empty, { title: '尚无扫描' })), /尚无扫描/);
});

test('workspace and diff use explicit read-only loading, retry and empty branches', () => {
  const shell = read('../src/App.tsx');
  const diff = read('../src/pages/ScanDiff.tsx');
  assert.match(shell, /<LoadingDots label="正在读取任务/);
  assert.match(shell, /<ReadFailure[^>]+retry=\{reload\}/);
  assert.match(shell, /<Empty title="尚未选择扫描任务"/);
  assert.match(diff, /<LoadingDots label="正在读取真实扫描历史/);
  assert.match(diff, /<ReadFailure title="历史读取失败" error=\{historyError\} retry=\{\(\) => setHistoryAttempt/);
  assert.match(diff, /<Empty title="没有可对比的扫描历史"/);
});

test('diff and resource state improvements retain navigation and version boundaries', () => {
  const app = read('../src/App.tsx');
  assert.match(app, /restoreFocus=\{\(\) => !dismissedForNavigation.current\}/);
  assert.match(app, /heading.focus\(\{ preventScroll: true \}\)/);
  assert.doesNotMatch(read('../src/pages/Resources.tsx'), /!aiRows\.length/);
  assert.match(read('../src/pages/Graph.tsx'), /function navigateNode/);
  assert.match(read('../src/pages/Remediation.tsx'), /没有可用 Formal Assessment/);
});
