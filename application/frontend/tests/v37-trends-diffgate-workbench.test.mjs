import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
import ts from "typescript";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { runtime } from "./runtime.mjs";

const sealedDigest = "a9cbdbd3383d4b747d3d621a6bf62da8a86b1eca009905a398e031b319611a67";
const digest = (bytes, encoding = "hex") => createHash("sha256").update(bytes).digest(encoding);
const raw = readFileSync(process.env.OPENGUARD_V37_CAPTURE);
function bind(bytes, mode, hash) {
  assert.ok(["live", "sealed"].includes(mode));
  if (mode === "sealed") assert.equal(bytes.length, 24257);
  const expected = mode === "sealed" ? sealedDigest : hash;
  assert.match(expected ?? "", /^[0-9a-f]{64}$/);
  assert.equal(digest(bytes), expected);
  return JSON.parse(bytes);
}
const fixtures = bind(raw, process.env.OPENGUARD_V37_CAPTURE_MODE ?? "sealed", process.env.OPENGUARD_V37_CAPTURE_SHA256);
const machine = runtime();
const api = machine.load("services/bundlePortfolio.ts");
const path = name => new URL("../src/" + name, import.meta.url);
const read = name => readFileSync(path(name), "utf8");

function actual(data, type = "application/json", contentDigest) {
  const body = typeof data === "string" ? data : JSON.stringify(data);
  return new Response(body, {
    headers: { "Content-Type": type, "Content-Digest": contentDigest ?? "sha-256=:" + digest(body, "base64") + ":" },
  });
}

for (const [label, sha] of [["missing", undefined], ["wrong", "0".repeat(64)], ["noncanonical", digest(raw).toUpperCase()]]) {
  test("producer digest rejects " + label, () => {
    assert.throws(() => bind(raw, "live", sha));
    assert.ok(bind(raw, "live", digest(raw)).responses.trends);
  });
}

for (const [key, fn] of [
  ["trends", "decodeTrends"], ["waivers-expiring", "decodeWaiverRadar"], ["remediation-tasks", "decodeRemediationTasks"],
]) {
  test(key + " accepts the actual account response and its empty counterpart", () => {
    for (const domain of ["responses", "empty"]) {
      const data = fixtures[domain][key];
      assert.deepEqual(api[fn](data), data);
      assert.throws(() => api[fn]({ ...data, extra: "spoof" }));
      assert.throws(() => api[fn]({ ...data, summary: {} }));
    }
  });
}

test("all three views verify raw bytes, same-origin authentication and cancellation", async () => {
  const controller = new AbortController();
  const observed = [];
  machine.setFetch(async (url, options) => {
    assert.equal(options.signal, controller.signal);
    assert.equal(options.cache, "no-store");
    observed.push(url);
    return actual(fixtures.responses[url.split("?")[0].split("/").at(-1)]);
  });
  const trends = await api.readPortfolioTrends({}, controller.signal);
  assert.ok(trends.projects.some(project => project.points.some(p => p.policy_decision === "WAIVED")));
  const radar = await api.readExpiringWaivers(30, controller.signal);
  assert.deepEqual(Array.from(radar.items, item => item.status), ["EXPIRED", "EXPIRING_SOON", "ACTIVE_SAFE"]);
  assert.ok(radar.items.every(item => item.projects.length === 1));
  await api.readRemediationTasks({}, controller.signal);
  assert.equal(observed.length, 3);
  controller.abort();
  await assert.rejects(api.readPortfolioTrends({}, controller.signal));
  assert.equal(observed.length, 3);
});

test("trend decoder rejects nonmonotonic points, fabricated totals and inherited enum keys", () => {
  for (const mutation of [
    p => p.points.reverse(), p => p.points[1].delta.dependency_delta++,
    p => p.points[0].policy_decision = "constructor", p => p.change = "__proto__",
    p => p.points[0].scan_id = p.points[1].scan_id,
  ]) {
    const data = structuredClone(fixtures.responses.trends);
    mutation(data.projects.find(project => project.points.length === 2));
    assert.throws(() => api.decodeTrends(data));
  }
});

test("waiver state and task labels use own properties and verified totals", () => {
  for (const trap of ["constructor", "__proto__", "toString"]) {
    const radar = structuredClone(fixtures.responses["waivers-expiring"]);
    radar.items[0].status = trap;
    assert.throws(() => api.decodeWaiverRadar(radar));
    const task = structuredClone(fixtures.responses["remediation-tasks"]);
    task.items[0].priority = trap;
    assert.throws(() => api.decodeRemediationTasks(task));
    assert.equal(api.labelDomain(trap), trap);
  }
  const task = structuredClone(fixtures.responses["remediation-tasks"]);
  task.items[1].task_id = task.items[0].task_id;
  assert.throws(() => api.decodeRemediationTasks(task));
});

for (const [format, media] of [["csv", "text/csv"], ["markdown", "text/markdown"], ["json", "application/json"]]) {
  test("download exact captured " + format + " with required Content-Digest", async () => {
    const record = fixtures.downloads[format];
    machine.setFetch(async url => {
      const params = new URL(url, "http://localhost").searchParams;
      assert.equal(params.get("format"), format);
      assert.equal(params.get("download"), "true");
      return actual(record.body, media, record.content_digest);
    });
    const file = await api.downloadRemediationTasks(format);
    assert.equal(await file.blob.text(), record.body);
    if (format === "csv") assert.match(record.body, /'=[0-9]\+[0-9]/);
    machine.setFetch(async () => new Response(record.body, { headers: { "Content-Type": media } }));
    await assert.rejects(api.downloadRemediationTasks(format), /Content-Digest/);
    machine.setFetch(async () => actual(record.body + "!", media, record.content_digest));
    await assert.rejects(api.downloadRemediationTasks(format), /SHA-256/);
    machine.setFetch(async () => actual(record.body, "text/html", record.content_digest));
    await assert.rejects(api.downloadRemediationTasks(format));
  });
}

test("enforce range, filter and digest checks before displaying data", async () => {
  let requests = 0;
  machine.setFetch(async () => { requests++; return actual(fixtures.responses.trends, "application/json", "invalid"); });
  await assert.rejects(api.readExpiringWaivers(0));
  await assert.rejects(api.readExpiringWaivers(366));
  await assert.rejects(api.readRemediationTasks({ priority: "__proto__" }));
  await assert.rejects(api.readPortfolioTrends({ limit_points: -1 }));
  assert.equal(requests, 0);
  await assert.rejects(api.readPortfolioTrends(), /SHA-256/);
  assert.equal(requests, 1);
});

test("inline SVG, scan table and expiry labels render real proof-backed rows", async () => {
  const source = read("pages/PortfolioActivity.tsx");
  const code = ts.transpileModule(source, { compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
  } }).outputText;
  const jsx = await import("react/jsx-runtime");
  const module = { exports: {} };
  const modules = {
    react: React, "react/jsx-runtime": jsx, "../services/bundlePortfolio": api,
    "../components/ui": { Empty: ({ title }) => React.createElement("p", null, title) },
    "../services/workbenchAttachment": {},
  };
  vm.runInNewContext(code, { module, exports: module.exports, require: name => modules[name] });
  const component = module.exports;
  const payload = structuredClone(fixtures.responses.trends);
  payload.projects[0].project_name = "<script>unsafe</script>";
  const html = renderToStaticMarkup(React.createElement(component.TrendsView, { data: payload, openScan() {} }));
  for (const term of ["<svg", "aria-label", "逐次扫描明细", "已豁免", "&lt;script&gt;"]) assert.ok(html.includes(term), term);
  assert.ok(!html.includes("<script>"));
  const radar = renderToStaticMarkup(React.createElement(component.WaiversView, { radar: fixtures.responses["waivers-expiring"], openScan() {} }));
  for (const term of ["已过期", "即将到期", "有效期内", "widget"]) assert.ok(radar.includes(term));
  assert.match(source, /AbortController/);
});

test("command examples bind to actual CLI flags and the checked-in Action", () => {
  const launcher = readFileSync(new URL("../../../deployment/launcher.py", import.meta.url), "utf8");
  const examples = read("components/ChangeGateCommands.tsx");
  for (const command of ["verify-bundle", "diff-gate", "portfolio"]) assert.ok(examples.includes("openguard.py " + command));
  for (const flag of examples.match(/--[a-z-]+/g)) assert.ok(launcher.includes("add_argument('" + flag + "'"), flag);
  const guide = read("pages/DevOpsGuide.tsx");
  assert.match(guide, /mode: diff-gate/);
  assert.match(guide, /pr-comment-path/);
  assert.match(guide, /ChangeGateCommands/);
});
