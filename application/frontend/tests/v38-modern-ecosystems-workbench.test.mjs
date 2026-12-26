import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runtime } from "./runtime.mjs";

const digest = bytes => createHash("sha256").update(bytes).digest("hex");
const raw = readFileSync(process.env.OPENGUARD_V38_CAPTURE);
function capture(bytes, mode, hash) {
  assert.ok(["live", "sealed"].includes(mode));
  if (mode === "sealed") {
    assert.equal(bytes.length, 198957);
    hash = "ccb8cf407e5df7634a9244081f7bffd09001502dd88e330966a66985504cd2d7";
  }
  assert.match(hash ?? "", /^[a-f0-9]{64}$/);
  assert.equal(digest(bytes), hash);
  const document = JSON.parse(bytes);
  assert.equal(document.schema, "task103-asgi/1");
  return document;
}
const fixture = capture(raw, process.env.OPENGUARD_V38_CAPTURE_MODE ?? "sealed", process.env.OPENGUARD_V38_CAPTURE_SHA256);
const lab = runtime();
const svc = name => lab.load("services/" + name + ".ts");
const formats = svc("sourceFormats");
const query = svc("resourceQuery");
const deps = svc("dependencyEvidence");
const portfolio = svc("bundlePortfolio");
function body(key) {
  const record = fixture.responses[key];
  assert.equal(record.http_status, 200);
  assert.ok(record.size > 0);
  assert.match(record.sha256, /^[a-f0-9]{64}$/);
  return record.body;
}
const path = "/api/v1/scans/" + fixture.scan_id;
const limits = { limit: 100, offset: 0 };
const rows = body("resources");
const evidence = body("dependencies");
const families = {
  "composer-json": ["composer.json", "composer"],
  "composer-lock": ["composer.lock", "composer"],
  "nuget-lock": ["packages.lock.json", "nuget"],
  vcpkg: ["vcpkg.json", "generic"],
  uv: ["uv.lock", "pypi"], poetry: ["poetry.lock", "pypi"], pipfile: ["Pipfile.lock", "pypi"],
};
function toResource({ resource: row }) {
  return { id: row.id, type: "Package", name: row.name, version: row.version, origin: row.purl,
    ecosystem: row.ecosystem, evidenceIds: row.evidence_ids };
}

test("capture requires the producing step's exact digest", () => {
  assert.throws(() => capture(raw, "live", undefined));
  assert.throws(() => capture(raw, "live", digest(raw).toUpperCase()));
  assert.throws(() => capture(raw, "", digest(raw)));
  const changed = Buffer.from(raw);
  changed[0] ^= 1;
  assert.throws(() => capture(changed, "live", digest(raw)));
  assert.throws(() => capture(changed, "sealed", digest(changed)));
  assert.equal(capture(raw, "live", digest(raw)).scan_id, fixture.scan_id);
});

for (const [key, [filename, family]] of Object.entries(families)) {
  test("server source and coordinate binding for " + filename, () => {
    assert.equal(formats.sourceFormatFromPath("project/" + filename + ":/entry/0"), key);
    const group = query.validateResourcePage(body(key), { ...limits, sourceFormat: key });
    assert.ok(group.total > 0);
    for (const row of group.items) {
      assert.equal(row.source_format, key);
      assert.equal(formats.packageFamily(toResource(row)), family);
      if (family !== "pypi") {
        assert.equal(row.resource.ecosystem, "unknown");
        assert.equal(formats.familyFromFormats(row.source_formats), family);
      }
    }
    assert.throws(() => query.validateResourcePage(body(key), { ...limits, sourceFormat: "pnpm" }));
  });
}

test("all bounded filters use own properties and ignore malformed paths", () => {
  for (const key of ["constructor", "toString", "__proto__", "prototype", "COMPOSER-LOCK"]) {
    assert.equal(formats.isSourceFormat(key), false);
    assert.equal(formats.familyLabel(key), "生态未记录");
    assert.equal(formats.familyFromFormats([key]), null);
    assert.equal(formats.sourceFormatFromPath(key), null);
    assert.throws(() => query.validateResourcePage(rows, { ...limits, sourceFormat: key }));
  }
  for (const key of ["./composer.json", "file:///vcpkg.json", "a/../poetry.lock", "bad\\uv.lock", "/packages.lock.json"]) {
    assert.equal(formats.sourceFormatFromPath(key), null);
  }
  assert.equal(formats.familyFromFormats(["composer-lock", "nuget-lock"]), null);
  assert.equal(formats.familyLabel("generic", ["spdx-json"]), "通用包");
});

test("evidence retains two hashes and matches every source, including conflicting declarations", () => {
  const response = deps.validateDependencyEvidencePage(evidence, fixture.scan_id, { limit: 100, format: "all" });
  assert.equal(response.total, 20);
  const net = response.items.find(row => row.name === "Drawing.Core");
  assert.equal(net.evidence.length, 2);
  assert.equal(new Set(net.evidence.map(row => row.locator)).size, 2);
  assert.equal(new Set(net.evidence.map(row => row.source_sha256)).size, 1);
  assert.ok(net.evidence.every(r => r.verification_status === "pending" && r.source_format === "nuget-lock"));
  const conflict = response.items.find(row => row.name === "octave/renderer").conflicts[0];
  assert.equal(conflict.status, "confirmed");
  assert.equal(conflict.declaration.evidence[0].file_path, "store/composer.json");
  assert.equal(conflict.lock.evidence[0].file_path, "store/composer.lock");
  assert.equal(conflict.lock.version, "v2.1.0");
  assert.throws(() => deps.validateDependencyEvidencePage(evidence, "scn_other", { limit: 100, format: "all" }));
});

test("new filters join the existing resource request and preserve abort signals", async () => {
  const sample = body("composer-lock");
  const page = structuredClone(sample);
  page.filters.ecosystem = "composer";
  const controller = new AbortController();
  lab.setFetch(async (url, init) => {
    const request = new URL(url, "http://localhost");
    assert.equal(request.pathname, path + "/resources");
    assert.equal(request.searchParams.get("source_format"), "composer-lock");
    assert.equal(request.searchParams.get("ecosystem"), "composer");
    assert.equal(init.signal.aborted, false);
    return Response.json(page);
  });
  const actual = await query.readResourcePage(fixture.scan_id, {
    ...limits, sourceFormat: "composer-lock", ecosystem: "composer",
  }, controller.signal);
  assert.equal(actual.total, sample.total_count);
  let transportSignal;
  lab.setFetch((_, init) => new Promise((_, reject) => {
    transportSignal = init.signal;
    init.signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
  }));
  const pending = query.readResourcePage(fixture.scan_id, { ...limits, sourceFormat: "uv" }, controller.signal);
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });
  assert.equal(transportSignal.aborted, true);
});

test("server filters cannot relabel a different package or detach the resource map", () => {
  const reject = change => {
    const page = structuredClone(body("nuget-lock"));
    change(page, page.items[0]);
    assert.throws(() => query.validateResourcePage(page, { ...limits, sourceFormat: "nuget-lock" }));
  };
  reject((page, row) => { row.resource.purl = "pkg:nuget/Wrong@1.0.0"; });
  reject((page, row) => { row.resource.ecosystem = "nuget"; });
  reject((page, row) => { row.resource.version = "9.9.9"; });
  reject((page, row) => { page.resource_source_formats[row.resource.id] = ["constructor"]; });
  reject((page, row) => { row.source_formats = ["nuget-lock", "nuget-lock"]; });
  const scan = { resources: rows.items.map(toResource) };
  const page = query.validateResourcePage(rows, limits);
  assert.equal(query.resourcesFromPage(scan, page).length, rows.total);
  const stale = structuredClone(scan);
  stale.resources.find(item => item.origin?.startsWith("pkg:composer/")).origin = null;
  assert.throws(() => query.resourcesFromPage(stale, page));
});

test("local inventory filtering uses the same PURL and file facts", () => {
  const scan = { resources: rows.items.map(toResource), risks: [], evidence: evidence.items.flatMap(row =>
    row.evidence.map(e => ({ id: e.evidence_id, path: e.locator }))) };
  const filtered = query.snapshotResourceFilters(scan, new URLSearchParams("ecosystem=nuget&source_format=nuget-lock"), "");
  assert.deepEqual(Array.from(filtered, x => x.name).sort(), ["Colour", "Drawing.Core"]);
  assert.equal(query.snapshotResourceFilters(scan, new URLSearchParams("source_format=constructor"), "").length, 0);
});

test("lower bounds stay unpinned, exact overrides preserve their package URL", () => {
  const group = body("vcpkg").items.map(toResource);
  assert.equal(group.find(x => x.name === "zlib").version, null);
  assert.equal(group.find(x => x.name === "zlib").origin, "pkg:generic/zlib");
  assert.equal(group.find(x => x.name === "fmt").origin, "pkg:generic/fmt@10.2.1");
  assert.match(formats.sourceGapLabels.vcpkg_version_not_locked, /下限.*基线/);
  assert.match(formats.sourceGapLabels.license_expression_unresolved, /许可/);
  assert.equal(formats.packageFamily({ ecosystem: "unknown", name: "fmt", version: "1#3",
    origin: "pkg:generic/fmt@1%233" }), "generic");
  assert.equal(formats.packageFamily({ ecosystem: "unknown", name: "fmt", version: "\ud800",
    origin: "pkg:generic/fmt" }), "unknown");
});

test("compatibility and portfolio use the correct target context", () => {
  const compatibility = body("compatibility");
  assert.equal(compatibility.target.license, "MIT");
  assert.ok(compatibility.target_assessments.some(item => item.name === "octave/renderer" && item.status === "INCOMPATIBLE"));
  assert.equal(body("overview").summary.domain_totals.components, 27);
  const trends = portfolio.decodeTrends(body("trends"));
  assert.equal(trends.projects[0].points.at(-1).dependency_count, 20);
  const tasks = body("remediation-tasks").items;
  assert.ok(tasks.some(item => item.priority === "P0_BLOCKED" && item.target === "composer:octave/renderer"));
});

test("download projections keep both coordinate sets and separate integrity from readiness", () => {
  const { cyclonedx, spdx, bundle } = fixture.downloads;
  for (const result of [cyclonedx, spdx]) {
    assert.equal(result.identity_mismatches, 0);
    assert.equal(result.forbidden_gaps.length, 0);
    assert.equal(result.purls, 25);
    assert.equal(result.edges, 13);
  }
  assert.equal(cyclonedx.nodes, spdx.nodes + 1);
  assert.equal(bundle.members_checked, 9);
  assert.equal(bundle.integrity, true);
  assert.equal(bundle.strict, false);
  assert.equal(bundle.governance_status, "BLOCKED");
});
