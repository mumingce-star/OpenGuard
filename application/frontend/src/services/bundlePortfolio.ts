import { accountRequestOptions, AccountError, handleAccountResponse } from "./auth";
import { ApiError, request } from "./scans";
import { workbenchQuery } from "./workbenchQuery";
import { isCount, isHash, isNullableText, isRecord, isText, isUtc } from "./workbenchWire";

export const releaseReadinessValues = ["READY", "REVIEW_REQUIRED", "BLOCKED"] as const;
export const portfolioScopes = ["latest", "all"] as const;
export const portfolioRiskTiers = ["blocked", "high", "medium", "low"] as const;
export const portfolioDomains = ["software", "ai", "source_headers", "containers"] as const;
export const portfolioExportFormats = ["json", "markdown"] as const;
export const policyDecisions = ["PASS", "WAIVED", "REVIEW_REQUIRED", "BLOCKED", "UNKNOWN"] as const;

export const bundleMemberPaths = [
  "AI_ASSETS_DISCLOSURE.md",
  "COMPLIANCE_MANIFEST.json",
  "CONTAINER_AUDIT.md",
  "SOURCE_HEADERS_SUMMARY.md",
  "THIRD_PARTY_NOTICES.txt",
  "findings.sarif.json",
  "sbom.cyclonedx.json",
  "sbom.spdx.json",
  "BUNDLE_SHA256SUMS",
] as const;

export type ReleaseReadiness = typeof releaseReadinessValues[number];
export type PortfolioScope = typeof portfolioScopes[number];
export type PortfolioRiskTier = typeof portfolioRiskTiers[number];
export type PortfolioDomain = typeof portfolioDomains[number];
export type PortfolioExportFormat = typeof portfolioExportFormats[number];
export type PolicyDecision = typeof policyDecisions[number];

export const releaseReadinessLabels: Record<ReleaseReadiness, string> = {
  READY: "可发布就绪",
  REVIEW_REQUIRED: "待人工复核",
  BLOCKED: "发布阻断",
};

export const riskTierLabels: Record<PortfolioRiskTier, string> = {
  blocked: "阻断",
  high: "高风险",
  medium: "中风险",
  low: "低风险",
};

export const domainLabels: Record<string, string> = {
  software: "软件依赖",
  ai: "AI 资产",
  source_headers: "源码文件头",
  containers: "容器清单",
  governance: "发布治理",
};

export const reasonLabels: Record<string, string> = {
  policy_blocked: "组织策略阻断",
  non_waivable_blocks: "存在不可豁免阻断项",
  dependency_version_conflicts: "存在依赖版本冲突",
  incompatible_licenses: "存在许可证不兼容",
  root_license_spdx_conflict: "根许可证原件与声明冲突",
  ai_license_conflict: "AI 资产多源许可冲突",
  source_header_conflict: "源码文件头 SPDX 冲突",
  source_header_root_incompatible: "源码文件头与根许可冲突",
  policy_review_required: "组织策略要求人工复核",
  license_review_required: "存在待复核许可证或 Copyleft 义务",
  partial_scan_coverage: "本次扫描为部分完成覆盖",
  copyleft_review_required: "包含 Copyleft 许可需核对义务",
  ai_assets_review_required: "AI 资产存在未声明或待核对项",
  ai_review_required: "AI 资产存在未声明或待核对项",
  source_header_review_required: "源码文件头存在未知或缺失项",
  container_review_required: "容器清单存在未固定镜像或再分发提示",
  upstream_license_texts_missing: "部分上游许可原文缺失待人工补齐",
  CONTAINER_BASE_REDISTRIBUTION_NOTICE: "容器基础镜像或系统包再分发提示",
  CONTAINER_IMAGE_UNPINNED: "容器镜像未固定摘要",
  CONTAINER_DYNAMIC_SOURCE_GAP: "容器动态来源存在覆盖缺口",
  SOURCE_HEADER_CONFLICT: "源码文件内多组 SPDX 冲突",
  SOURCE_HEADER_ROOT_CONFLICT: "源码文件头与根许可冲突",
  SOURCE_HEADER_UNKNOWN: "源码文件头含未知许可表达式",
  AI_LICENSE_CONFLICT: "AI 资产多源许可冲突",
};

export const sourceTypeLabels: Record<string, string> = {
  zip: "ZIP 上传",
  git: "Git 仓库",
  local: "本地目录",
};

export function labelReason(code: string): string {
  return Object.hasOwn(reasonLabels, code) ? reasonLabels[code] : code;
}

export function labelDomain(domain: string): string {
  return Object.hasOwn(domainLabels, domain) ? domainLabels[domain] : domain;
}

export function labelSourceType(sourceType: string): string {
  return Object.hasOwn(sourceTypeLabels, sourceType) ? sourceTypeLabels[sourceType] : sourceType;
}

export type DistributionBundleSummary = {
  component_count: number;
  conflict_count: number;
  incompatible_count: number;
  copyleft_count: number;
  ai_asset_count: number;
  ai_conflict_count: number;
  source_header_files: number;
  source_header_conflict_count: number;
  container_manifest_count: number;
  container_image_count: number;
  container_unpinned_count: number;
  verified_root_license_files_count: number;
  verified_copyright_notice_count: number;
  upstream_text_missing_count: number;
};

export type DistributionBundlePreview = {
  schema_version: "openguard-distribution-bundle-preview/1";
  bundle_schema_version: "openguard-distribution-bundle/1";
  tool_version: string;
  scan_mode: string;
  input: {
    kind: string;
    name: string;
    sha256: string | null;
    root_digest: string | null;
  };
  target_license: string | null;
  release_readiness: ReleaseReadiness;
  blocking_reasons: string[];
  review_reasons: string[];
  summary: DistributionBundleSummary;
  members: string[];
};

export type DistributionBundleOptions = {
  targetLicense?: string;
  policyVersionId?: string;
};

export type PortfolioProjectMetrics = {
  component_count: number;
  conflict_count: number;
  incompatible_count: number;
  copyleft_count: number;
  strong_copyleft_count: number;
  ai_asset_count: number;
  ai_conflict_count: number;
  source_header_files: number;
  source_header_conflict_count: number;
  source_header_root_conflict_count: number;
  container_manifest_count: number;
  container_image_count: number;
  container_unpinned_count: number;
  container_high_risk_count: number;
};

export type PortfolioHotspotCode = {
  domain: string;
  code: string;
};

export type PortfolioProjectRow = {
  project_key: string;
  project_name: string;
  scan_id: string | null;
  source_type: string | null;
  source: string | null;
  status: string;
  created_at: string | null;
  target_license: string | null;
  policy_decision: PolicyDecision;
  release_readiness: ReleaseReadiness;
  risk_tier: PortfolioRiskTier;
  blocking_reasons: string[];
  review_reasons: string[];
  metrics: PortfolioProjectMetrics;
  license_counts: Record<string, number>;
  hotspot_codes: PortfolioHotspotCode[];
};

export type PortfolioDomainTotals = {
  components: number;
  conflicts: number;
  incompatible: number;
  copyleft: number;
  ai_assets: number;
  ai_conflicts: number;
  source_header_files: number;
  source_header_conflicts: number;
  container_manifests: number;
  container_images: number;
  container_unpinned: number;
};

export type PortfolioSummary = {
  total_projects: number;
  total_scans_considered: number;
  dedup_mode: "latest_per_project" | "all_scans";
  scans_limit_reached?: boolean;
  readiness_counts: { ready: number; review_required: number; blocked: number };
  risk_tier_counts: { blocked: number; high: number; medium: number; low: number };
  policy_pass_count: number;
  policy_pass_rate: number | null;
  domain_totals: PortfolioDomainTotals;
};

export type PortfolioLicenseEntry = {
  license_id: string;
  count: number;
  project_count: number;
};

export type PortfolioTopRiskProject = {
  project_key: string;
  project_name: string;
  scan_id: string | null;
  risk_tier: PortfolioRiskTier;
  release_readiness: ReleaseReadiness;
  blocking_reasons: string[];
};

export type PortfolioHotspot = {
  domain: string;
  code: string;
  affected_projects: number;
  total_occurrences: number;
};

export type PortfolioPolicySummary = {
  fail_on: string[];
  triggered: string[];
  exit_code: number;
};

export type PortfolioDocument = {
  schema_version: "openguard-portfolio/1";
  summary: PortfolioSummary;
  license_distribution: PortfolioLicenseEntry[];
  top_risk_projects: PortfolioTopRiskProject[];
  hotspots: PortfolioHotspot[];
  projects: PortfolioProjectRow[];
  policy: PortfolioPolicySummary;
};

export type PortfolioOverviewPage = PortfolioDocument & {
  limit: number;
  offset: number;
  filtered_total: number;
};

export type PortfolioQuery = {
  scope?: PortfolioScope;
  risk_tier?: PortfolioRiskTier;
  domain?: PortfolioDomain;
  q?: string;
  limit?: number;
  offset?: number;
  target_license?: string;
  policy_version_id?: string;
};

const apiBase = (import.meta.env.VITE_API_BASE_URL || "/api/v1").replace(/\/$/, "");
const scanIdPattern = /^scn_(?:[0-9a-hjkmnp-tv-z]{26}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/;
const policyIdPattern = /^[A-Za-z0-9._:-]{1,128}$/;

function ensure(condition: unknown): asserts condition {
  if (!condition) throw new Error("合规分发归档或项目组合响应与接口契约不一致，请重新读取。");
}

function keys(
  value: unknown,
  required: readonly string[],
  optional: readonly string[] = [],
): asserts value is Record<string, unknown> {
  ensure(
    isRecord(value) &&
      required.every(k => Object.hasOwn(value, k)) &&
      Object.keys(value).every(k => required.includes(k) || optional.includes(k)),
  );
}

function one<const T extends readonly string[]>(value: unknown, options: T): value is T[number] {
  return typeof value === "string" && options.includes(value);
}

function uniqueStrings(value: unknown, max = 200): value is string[] {
  return Array.isArray(value) && value.length <= max && value.every(isText) && new Set(value).size === value.length;
}

function isNullableHash(value: unknown): value is string | null {
  return value === null || isHash(value);
}

function isNullableScanId(value: unknown): value is string | null {
  return value === null || (typeof value === "string" && scanIdPattern.test(value));
}

export function decodeDistributionBundlePreview(raw: unknown): DistributionBundlePreview {
  keys(raw, [
    "schema_version",
    "bundle_schema_version",
    "tool_version",
    "scan_mode",
    "input",
    "target_license",
    "release_readiness",
    "blocking_reasons",
    "review_reasons",
    "summary",
    "members",
  ]);
  ensure(
    raw.schema_version === "openguard-distribution-bundle-preview/1" &&
      raw.bundle_schema_version === "openguard-distribution-bundle/1" &&
      isText(raw.tool_version) &&
      isText(raw.scan_mode) &&
      isNullableText(raw.target_license) &&
      one(raw.release_readiness, releaseReadinessValues) &&
      uniqueStrings(raw.blocking_reasons) &&
      uniqueStrings(raw.review_reasons) &&
      uniqueStrings(raw.members),
  );
  if (raw.release_readiness === "BLOCKED") ensure(raw.blocking_reasons.length > 0);
  else ensure(raw.blocking_reasons.length === 0);
  if (raw.release_readiness === "READY") ensure(raw.review_reasons.length === 0);

  keys(raw.input, ["kind", "name", "sha256", "root_digest"]);
  ensure(
    isText(raw.input.kind) &&
      isText(raw.input.name) &&
      isNullableHash(raw.input.sha256) &&
      isNullableHash(raw.input.root_digest),
  );

  const expectedMembers = [...bundleMemberPaths].sort();
  const actualMembers = [...raw.members].sort();
  ensure(
    actualMembers.length === expectedMembers.length &&
      actualMembers.every((member, index) => member === expectedMembers[index]),
  );

  const summaryKeys = [
    "component_count",
    "conflict_count",
    "incompatible_count",
    "copyleft_count",
    "ai_asset_count",
    "ai_conflict_count",
    "source_header_files",
    "source_header_conflict_count",
    "container_manifest_count",
    "container_image_count",
    "container_unpinned_count",
    "verified_root_license_files_count",
    "verified_copyright_notice_count",
    "upstream_text_missing_count",
  ] as const;
  keys(raw.summary, summaryKeys);
  for (const field of summaryKeys) ensure(isCount(raw.summary[field]));
  return raw as DistributionBundlePreview;
}

function decodeProjectMetrics(raw: unknown): PortfolioProjectMetrics {
  const metricKeys = [
    "component_count",
    "conflict_count",
    "incompatible_count",
    "copyleft_count",
    "strong_copyleft_count",
    "ai_asset_count",
    "ai_conflict_count",
    "source_header_files",
    "source_header_conflict_count",
    "source_header_root_conflict_count",
    "container_manifest_count",
    "container_image_count",
    "container_unpinned_count",
    "container_high_risk_count",
  ] as const;
  keys(raw, metricKeys);
  for (const field of metricKeys) ensure(isCount(raw[field]));
  return raw as PortfolioProjectMetrics;
}

function decodePortfolioProject(raw: unknown): PortfolioProjectRow {
  keys(raw, [
    "project_key",
    "project_name",
    "scan_id",
    "source_type",
    "source",
    "status",
    "created_at",
    "target_license",
    "policy_decision",
    "release_readiness",
    "risk_tier",
    "blocking_reasons",
    "review_reasons",
    "metrics",
    "license_counts",
    "hotspot_codes",
  ]);
  ensure(
    isText(raw.project_key) &&
      isText(raw.project_name) &&
      isNullableScanId(raw.scan_id) &&
      isNullableText(raw.source_type) &&
      isNullableText(raw.source) &&
      isText(raw.status) &&
      (raw.created_at === null || isUtc(raw.created_at)) &&
      isNullableText(raw.target_license) &&
      one(raw.policy_decision, policyDecisions) &&
      one(raw.release_readiness, releaseReadinessValues) &&
      one(raw.risk_tier, portfolioRiskTiers) &&
      uniqueStrings(raw.blocking_reasons) &&
      uniqueStrings(raw.review_reasons) &&
      isRecord(raw.license_counts) &&
      Object.entries(raw.license_counts).every(([k, v]) => isText(k) && isCount(v)) &&
      Array.isArray(raw.hotspot_codes),
  );
  if (raw.release_readiness === "BLOCKED") ensure(raw.blocking_reasons.length > 0 && raw.risk_tier === "blocked");
  decodeProjectMetrics(raw.metrics);
  for (const item of raw.hotspot_codes) {
    keys(item, ["domain", "code"]);
    ensure(isText(item.domain) && isText(item.code));
  }
  return raw as PortfolioProjectRow;
}

function decodePortfolioBase(raw: unknown, allowPaging: boolean): PortfolioDocument {
  keys(
    raw,
    ["schema_version", "summary", "license_distribution", "top_risk_projects", "hotspots", "projects", "policy"],
    allowPaging ? ["limit", "offset", "filtered_total"] : [],
  );
  ensure(raw.schema_version === "openguard-portfolio/1");

  keys(
    raw.summary,
    [
      "total_projects",
      "total_scans_considered",
      "dedup_mode",
      "readiness_counts",
      "risk_tier_counts",
      "policy_pass_count",
      "policy_pass_rate",
      "domain_totals",
    ],
    ["scans_limit_reached"],
  );
  const s = raw.summary;
  const totalProjects = s.total_projects;
  const validPassRate =
    totalProjects === 0
      ? s.policy_pass_rate === null
      : typeof s.policy_pass_rate === "number" &&
        Number.isFinite(s.policy_pass_rate) &&
        s.policy_pass_rate >= 0 &&
        s.policy_pass_rate <= 100;
  ensure(
    isCount(totalProjects) &&
      isCount(s.total_scans_considered) &&
      one(s.dedup_mode, ["latest_per_project", "all_scans"]) &&
      isCount(s.policy_pass_count) &&
      (s.policy_pass_count as number) <= (totalProjects as number) &&
      validPassRate &&
      (s.scans_limit_reached === undefined || typeof s.scans_limit_reached === "boolean"),
  );
  keys(s.readiness_counts, ["ready", "review_required", "blocked"]);
  const rc = s.readiness_counts;
  ensure(
    isCount(rc.ready) &&
      isCount(rc.review_required) &&
      isCount(rc.blocked) &&
      (rc.ready as number) + (rc.review_required as number) + (rc.blocked as number) === (s.total_projects as number),
  );
  keys(s.risk_tier_counts, ["blocked", "high", "medium", "low"]);
  const tc = s.risk_tier_counts;
  ensure(
    isCount(tc.blocked) &&
      isCount(tc.high) &&
      isCount(tc.medium) &&
      isCount(tc.low) &&
      (tc.blocked as number) + (tc.high as number) + (tc.medium as number) + (tc.low as number) ===
        (s.total_projects as number),
  );
  const totalKeys = [
    "components",
    "conflicts",
    "incompatible",
    "copyleft",
    "ai_assets",
    "ai_conflicts",
    "source_header_files",
    "source_header_conflicts",
    "container_manifests",
    "container_images",
    "container_unpinned",
  ] as const;
  keys(s.domain_totals, totalKeys);
  for (const field of totalKeys) ensure(isCount(s.domain_totals[field]));

  ensure(Array.isArray(raw.license_distribution));
  for (const entry of raw.license_distribution) {
    keys(entry, ["license_id", "count", "project_count"]);
    ensure(isText(entry.license_id) && isCount(entry.count) && isCount(entry.project_count));
  }

  ensure(Array.isArray(raw.top_risk_projects));
  for (const item of raw.top_risk_projects) {
    keys(item, ["project_key", "project_name", "scan_id", "risk_tier", "release_readiness", "blocking_reasons"]);
    ensure(
      isText(item.project_key) &&
        isText(item.project_name) &&
        isNullableScanId(item.scan_id) &&
        one(item.risk_tier, portfolioRiskTiers) &&
        one(item.release_readiness, releaseReadinessValues) &&
        uniqueStrings(item.blocking_reasons),
    );
  }

  ensure(Array.isArray(raw.hotspots));
  for (const spot of raw.hotspots) {
    keys(spot, ["domain", "code", "affected_projects", "total_occurrences"]);
    ensure(isText(spot.domain) && isText(spot.code) && isCount(spot.affected_projects) && isCount(spot.total_occurrences));
  }

  ensure(Array.isArray(raw.projects));
  raw.projects.forEach(decodePortfolioProject);

  keys(raw.policy, ["fail_on", "triggered", "exit_code"]);
  ensure(
    uniqueStrings(raw.policy.fail_on) &&
      uniqueStrings(raw.policy.triggered) &&
      isCount(raw.policy.exit_code),
  );
  return raw as PortfolioDocument;
}

export function decodePortfolioDocument(raw: unknown): PortfolioDocument {
  return decodePortfolioBase(raw, false);
}

export function decodePortfolioOverview(
  raw: unknown,
  expected?: Pick<PortfolioQuery, "scope" | "risk_tier" | "limit" | "offset">,
): PortfolioOverviewPage {
  decodePortfolioBase(raw, true);
  const record = raw as Record<string, unknown>;
  ensure(
    isCount(record.filtered_total) &&
      isCount(record.limit) &&
      (record.limit as number) >= 1 &&
      (record.limit as number) <= 200 &&
      isCount(record.offset),
  );
  const limit = record.limit as number;
  const offset = record.offset as number;
  const filteredTotal = record.filtered_total as number;
  const projects = record.projects as PortfolioProjectRow[];
  ensure(projects.length === Math.min(limit, Math.max(0, filteredTotal - offset)));
  if (expected?.limit !== undefined) ensure(limit === expected.limit);
  if (expected?.offset !== undefined) ensure(offset === expected.offset);
  if (expected?.scope !== undefined) {
    const mode = (record.summary as PortfolioSummary).dedup_mode;
    ensure(mode === (expected.scope === "all" ? "all_scans" : "latest_per_project"));
  }
  if (expected?.risk_tier !== undefined) {
    ensure(projects.every(row => row.risk_tier === expected.risk_tier));
  }
  return record as unknown as PortfolioOverviewPage;
}

function buildBundlePath(scanId: string, format: "preview" | "zip", options: DistributionBundleOptions = {}): string {
  if (!scanIdPattern.test(scanId)) throw new Error("扫描编号无效，无法读取合规分发归档包。");
  const params = new URLSearchParams();
  if (format === "preview") params.set("format", "preview");
  if (options.targetLicense?.trim()) params.set("target_license", options.targetLicense.trim());
  if (options.policyVersionId !== undefined && options.policyVersionId.trim()) {
    const pid = options.policyVersionId.trim();
    if (!policyIdPattern.test(pid)) throw new Error("策略版本标识格式无效。");
    params.set("policy_version_id", pid);
  }
  const suffix = params.size ? "?" + params : "";
  return "/scans/" + encodeURIComponent(scanId) + "/distribution-bundle" + suffix;
}

export async function readDistributionBundlePreview(
  scanId: string,
  options: DistributionBundleOptions = {},
  signal?: AbortSignal,
): Promise<DistributionBundlePreview> {
  const path = buildBundlePath(scanId, "preview", options);
  const raw = await request(path, { method: "GET", cache: "no-store" }, signal, 200);
  return decodeDistributionBundlePreview(raw);
}

export async function downloadDistributionBundle(
  scanId: string,
  options: DistributionBundleOptions = {},
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string; sha256: string; releaseReadiness: ReleaseReadiness }> {
  const path = buildBundlePath(scanId, "zip", options);
  const response = await fetch(apiBase + path, accountRequestOptions({ method: "GET", cache: "no-store", signal }));
  handleAccountResponse(response.status);
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new ApiError(response.status, "合规分发归档包导出失败（HTTP " + response.status + "）。", payload?.error?.code);
  }
  const mediaType = response.headers.get("content-type")?.split(";")[0].trim();
  if (mediaType !== "application/zip") {
    throw new Error("归档响应类型与 ZIP 格式不一致，已停止下载。");
  }
  const readiness = response.headers.get("x-openguard-release-readiness");
  if (!one(readiness, releaseReadinessValues)) {
    throw new Error("归档响应缺少有效的发布就绪状态头，已停止下载。");
  }
  const digestHeader = response.headers.get("content-digest");
  if (!digestHeader) {
    throw new Error("归档响应缺少 Content-Digest 摘要校验头，已停止下载。");
  }
  const bytes = await response.arrayBuffer();
  const view = new Uint8Array(bytes);
  if (view.length < 4 || view[0] !== 0x50 || view[1] !== 0x4b || view[2] !== 0x03 || view[3] !== 0x04) {
    throw new Error("下载内容缺少有效 ZIP 文件头，已停止保存。");
  }
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  const b64 = btoa(String.fromCharCode(...hash));
  if (digestHeader !== "sha-256=:" + b64 + ":") {
    throw new Error("归档 SHA-256 完整性校验失败，已停止保存。");
  }
  const sha256Hex = Array.from(hash, byte => byte.toString(16).padStart(2, "0")).join("");
  signal?.throwIfAborted();
  return {
    blob: new Blob([bytes], { type: "application/zip" }),
    filename: "openguard-bundle-" + scanId + ".zip",
    sha256: sha256Hex,
    releaseReadiness: readiness,
  };
}

export async function readPortfolioOverview(
  query: PortfolioQuery = {},
  signal?: AbortSignal,
): Promise<PortfolioOverviewPage> {
  const params = new URLSearchParams();
  if (query.scope !== undefined) {
    if (!one(query.scope, portfolioScopes)) throw new Error("聚合范围参数无效。");
    params.set("scope", query.scope);
  }
  if (query.risk_tier !== undefined) {
    if (!one(query.risk_tier, portfolioRiskTiers)) throw new Error("风险等级筛选参数无效。");
    params.set("risk_tier", query.risk_tier);
  }
  if (query.domain !== undefined) {
    if (!one(query.domain, portfolioDomains)) throw new Error("合规域筛选参数无效。");
    params.set("domain", query.domain);
  }
  if (query.q !== undefined) {
    const cleaned = workbenchQuery(query.q).text;
    if (cleaned) params.set("q", cleaned);
  }
  if (query.limit !== undefined) {
    if (!isCount(query.limit) || query.limit < 1 || query.limit > 200) throw new Error("分页数量须在 1 至 200 之间。");
    params.set("limit", String(query.limit));
  }
  if (query.offset !== undefined) {
    if (!isCount(query.offset)) throw new Error("分页偏移量无效。");
    params.set("offset", String(query.offset));
  }
  if (query.target_license?.trim()) params.set("target_license", query.target_license.trim());
  if (query.policy_version_id !== undefined && query.policy_version_id.trim()) {
    const pid = query.policy_version_id.trim();
    if (!policyIdPattern.test(pid)) throw new Error("策略版本标识格式无效。");
    params.set("policy_version_id", pid);
  }
  const suffix = params.size ? "?" + params : "";
  const raw = await request("/portfolio/overview" + suffix, { method: "GET", cache: "no-store" }, signal, 200);
  return decodePortfolioOverview(raw, query);
}

export async function downloadPortfolioExport(
  format: PortfolioExportFormat,
  options: { scope?: PortfolioScope; target_license?: string; policy_version_id?: string } = {},
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  if (!one(format, portfolioExportFormats)) throw new Error("项目组合导出格式仅支持 json 或 markdown。");
  const params = new URLSearchParams({ format, download: "true" });
  if (options.scope !== undefined) {
    if (!one(options.scope, portfolioScopes)) throw new Error("聚合范围参数无效。");
    params.set("scope", options.scope);
  }
  if (options.target_license?.trim()) params.set("target_license", options.target_license.trim());
  if (options.policy_version_id !== undefined && options.policy_version_id.trim()) {
    const pid = options.policy_version_id.trim();
    if (!policyIdPattern.test(pid)) throw new Error("策略版本标识格式无效。");
    params.set("policy_version_id", pid);
  }
  const media = format === "markdown" ? "text/markdown" : "application/json";
  const response = await fetch(
    apiBase + "/portfolio/export?" + params,
    accountRequestOptions({ method: "GET", cache: "no-store", signal }),
  );
  handleAccountResponse(response.status);
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new ApiError(response.status, "项目组合报告导出失败（HTTP " + response.status + "）。", payload?.error?.code);
  }
  const actualMedia = response.headers.get("content-type")?.split(";")[0].trim();
  if (actualMedia !== media) {
    throw new Error("组合报告响应类型与所选格式不一致，已停止下载。");
  }
  const digestHeader = response.headers.get("content-digest");
  if (!digestHeader) {
    throw new Error("组合报告响应缺少 Content-Digest 摘要校验头，已停止下载。");
  }
  const bytes = await response.arrayBuffer();
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  const b64 = btoa(String.fromCharCode(...hash));
  if (digestHeader !== "sha-256=:" + b64 + ":") {
    throw new Error("组合报告 SHA-256 完整性校验失败，已停止保存。");
  }
  signal?.throwIfAborted();
  const blob = new Blob([bytes], { type: media });
  const text = await blob.text();
  if (format === "json") {
    decodePortfolioDocument(JSON.parse(text));
  } else if (!text.trim().startsWith("# ")) {
    throw new Error("导出的 Markdown 报告内容为空或格式无效，已停止保存。");
  }
  return {
    blob,
    filename: format === "markdown" ? "openguard-portfolio-overview.md" : "openguard-portfolio-overview.json",
  };
}

export function portfolioQueryFromSearch(search: URLSearchParams): PortfolioQuery {
  const scopeRaw = search.get("scope");
  const scope: PortfolioScope = scopeRaw === "all" ? "all" : "latest";
  const riskRaw = search.get("risk_tier");
  const risk_tier = one(riskRaw, portfolioRiskTiers) ? riskRaw : undefined;
  const domainRaw = search.get("domain");
  const domain = one(domainRaw, portfolioDomains) ? domainRaw : undefined;
  const q = search.get("q")?.trim() || undefined;
  const limitNum = Number(search.get("limit") || "25");
  const limit = Number.isSafeInteger(limitNum) && limitNum >= 1 && limitNum <= 200 ? limitNum : 25;
  const offsetNum = Number(search.get("offset") || "0");
  const offset = Number.isSafeInteger(offsetNum) && offsetNum >= 0 ? offsetNum : 0;
  return { scope, risk_tier, domain, q, limit, offset };
}

export function portfolioSearch(query: PortfolioQuery): URLSearchParams {
  const params = new URLSearchParams();
  if (query.scope && query.scope !== "latest") params.set("scope", query.scope);
  if (query.risk_tier) params.set("risk_tier", query.risk_tier);
  if (query.domain) params.set("domain", query.domain);
  if (query.q?.trim()) params.set("q", query.q.trim());
  if (query.limit && query.limit !== 25) params.set("limit", String(query.limit));
  if (query.offset && query.offset > 0) params.set("offset", String(query.offset));
  return params;
}

export function bundlePortfolioError(error: unknown): string {
  if (error instanceof AccountError || error instanceof ApiError) {
    if (error.status === 401) return "当前会话未登录，请重新登录后继续操作。";
    if (error.status === 403) return "当前账户无权访问该记录，请核对登录账号。";
    if (error.status === 404) return "未找到对应扫描记录，请返回扫描历史确认。";
    if (error.status === 409) return "扫描尚未完成或状态不支持导出，请稍后重试。";
    if (error.status === 413) return "扫描规模超出无损 SBOM 归档导出上限。";
    if (error.status === 400) return "请求参数无效，请检查筛选条件后重试。";
    if (error.status === 429) return "请求过于频繁，请稍候一分钟后再试。";
    if (error.status >= 500) return "合规服务或底层证据存储暂不可用，请稍后重试。";
  }
  return error instanceof Error ? error.message : "无法读取合规分发归档或项目组合数据，请重试。";
}
