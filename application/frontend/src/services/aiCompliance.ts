import { AccountError, readAccountSession } from "./auth";
import { relativePath } from "./dependencyEvidence";
import { ApiError, request } from "./scans";
import { foldedWorkbenchText, workbenchQuery } from "./workbenchQuery";
import { isCount, isHash, isRecord, isText } from "./workbenchWire";

export const aiAssetTypes = ["model", "dataset"] as const;
export const aiRiskLevels = ["high", "review_required", "low"] as const;
export const aiClauseFields = [
  "commercial_use", "derivative_and_retraining", "redistribution_share_alike",
  "attribution_prefix_required", "use_restrictions_rail_aup", "scale_or_gating_conditions",
  "verification_checklist",
] as const;
export const aiUsageFields = ["commercial", "training", "distributed", "redistributed_assets"] as const;
export const aiPolicyTags = [
  "non_commercial", "research_only", "use_restriction", "undeclared_license",
  "ai_license_conflict", "ai_lineage_license_mismatch",
] as const;

export type AiAssetType = typeof aiAssetTypes[number];
export type AiRiskLevel = typeof aiRiskLevels[number];
export type AiPolicyTag = typeof aiPolicyTags[number];
export type AiUsage = Record<typeof aiUsageFields[number], boolean | null>;
type Clause = { condition: string; note: string };
export type AiClauses = Record<Exclude<typeof aiClauseFields[number], "verification_checklist">, Clause> & {
  verification_checklist: string[];
};
type RuleReference = { url: string; git_blob_sha1?: string };
type RulesIdentity = { ruleset_version: string; rules_sha256: string; file_sha256: string };
export type AiLicenseRule = { id: string; aliases: string[]; risk_tags: string[]; reference: RuleReference; clauses: AiClauses };
export type MatchedAiRules = AiClauses & RulesIdentity & { license_id: string; reference: RuleReference };
type Resolution = {
  resolved_license: string;
  risk_level: AiRiskLevel;
  risk_tags: string[];
  checklist: string[];
  rules_matched: MatchedAiRules | null;
};
export type AiLicenseResolution = Resolution & {
  schema_version: "openguard-ai-license-resolution/1";
  formal_effect: "advisory_only";
  disclaimer: string;
  usage: AiUsage;
};
export type AiLicenseCatalog = RulesIdentity & {
  schema_version: "openguard-ai-license-rules/1";
  formal_effect: "advisory_only";
  disclaimer: string;
  total_rules: 20;
  rules: AiLicenseRule[];
  clause_fields: typeof aiClauseFields;
};

export type AiLocation = { evidence_id: string; locator: string; sha256?: string | null; start_line?: number | null; end_line?: number | null; pointer?: string };
type LocalFact = AiLocation & { source_format: string; field: string; value: string | number | boolean;
  schema_version: "openguard-ai-asset-fact/1"; byte_range?: [number, number] };
export type AiEvidence = LocalFact | (AiLocation & { source_format: "reference"; method: string }) |
  (AiLocation & { source_format: "ai_bom_observation"; method: string; observed_field: string; observed_value: string; verification_status: "pending" });
type LicenseClaim = AiLocation & { license_id: string; raw_value: string; source_format: string };
type LicenseConflict = { code: "AI_LICENSE_CONFLICT"; severity: "high"; outcome: "review_required"; non_waivable: true; parties: LicenseClaim[] };
export type AiAsset = Resolution & {
  asset_id: string;
  asset_type: AiAssetType;
  name: string;
  provider: string | null;
  version: string | null;
  root_path: string | null;
  next_action: string;
  alerts: string[];
  review_required: boolean;
  evidence: AiEvidence[];
  coverage_gaps: LocalFact[];
  license_claims: LicenseClaim[];
  conflicts: LicenseConflict[];
  lineage_status: "declared" | "undeclared";
  remote_observation_status: "not_recorded" | "unavailable" | "unverified";
  remote_unverified_observations: { label: "远端观测声明（待核验）"; observation: Record<string, unknown> }[];
};
export type AiLineageEdge = { kind: "derived_from" | "trained_on"; source_asset_id: string; target_asset_id: string | null;
  target_type: AiAssetType; target_ref: string; evidence_ids: string[] };
export type AiLineageMismatch = AiLineageEdge & { code: "AI_LINEAGE_LICENSE_MISMATCH"; severity: "high";
  upstream_license: string; downstream_license: string };
export const aiSummaryFields = [
  "total_assets", "assets_with_license", "license_conflicts", "undeclared_licenses",
  "lineage_mismatches", "high_risk_assets", "assets_with_coverage_gaps",
] as const;
export type AiSummary = Record<typeof aiSummaryFields[number], number>;
export type AiCompliancePage = {
  schema_version: "openguard-ai-compliance/1";
  scan_id: string;
  summary: AiSummary;
  assets: AiAsset[];
  lineage_edges: AiLineageEdge[];
  lineage_mismatches: AiLineageMismatch[];
  next_action: string;
  limit: number;
  offset: number;
  filtered_total: number;
};
export type AiComplianceQuery = {
  asset_type?: AiAssetType; risk_level?: AiRiskLevel; q?: string; limit?: number; offset?: number;
};

const licenseIdPattern = /^[A-Za-z0-9][A-Za-z0-9._+-]{0,349}$/;
export const isAiLicenseId = (value: unknown): value is string => typeof value === "string" && licenseIdPattern.test(value);
const nullableText = (value: unknown) => value === null || isText(value);
function ensure(condition: unknown): asserts condition {
  if (!condition) throw new Error("AI 合规响应与本次请求或数据契约不一致，请重新读取。");
}
function keys(value: unknown, required: readonly string[], optional: readonly string[] = []): asserts value is Record<string, unknown> {
  ensure(isRecord(value) && required.every(key => Object.hasOwn(value, key)) &&
    Object.keys(value).every(key => required.includes(key) || optional.includes(key)));
}
function one<const T extends readonly string[]>(value: unknown, options: T): value is T[number] {
  return typeof value === "string" && options.includes(value);
}
function strings(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(isText) && new Set(value).size === value.length;
}
const identities = ["ruleset_version", "rules_sha256", "file_sha256"] as const;
function checkIdentity(value: Record<string, unknown>) {
  ensure(isText(value.ruleset_version) && isHash(value.rules_sha256) && isHash(value.file_sha256));
}

function checkReference(value: unknown) {
  keys(value, ["url"], ["git_blob_sha1"]);
  ensure(typeof value.url === "string" && /^https:\/\/[^/]/i.test(value.url));
  const url = new URL(value.url);
  ensure(url.protocol === "https:" && !!url.hostname && !url.username && !url.password &&
    (!Object.hasOwn(value, "git_blob_sha1") || (typeof value.git_blob_sha1 === "string" && /^[0-9a-f]{40}$/.test(value.git_blob_sha1))));
}

function checkClauses(value: Record<string, unknown>) {
  for (const field of aiClauseFields) {
    const clause = value[field];
    if (field === "verification_checklist") ensure(strings(clause));
    else {
      keys(clause, ["condition", "note"]);
      ensure(isText(clause.condition) && isText(clause.note));
    }
  }
}

function checkResolution(value: Record<string, unknown>) {
  ensure(isAiLicenseId(value.resolved_license) && one(value.risk_level, aiRiskLevels) &&
    strings(value.risk_tags) && strings(value.checklist) && value.checklist.length > 0);
  if (value.resolved_license === "UNKNOWN") {
    ensure(value.rules_matched === null && value.risk_level !== "low");
  } else {
    const rule = value.rules_matched;
    keys(rule, ["license_id", ...identities, "reference", ...aiClauseFields]);
    ensure(rule.license_id === value.resolved_license);
    checkIdentity(rule);
    checkReference(rule.reference);
    checkClauses(rule);
  }
}
const resolutionFields = ["resolved_license", "risk_level", "risk_tags", "checklist", "rules_matched"] as const;

export function normalizeAiUsage(value: unknown): AiUsage {
  keys(value, aiUsageFields);
  ensure(aiUsageFields.every(key => value[key] === null || typeof value[key] === "boolean"));
  return value as AiUsage;
}

export function decodeAiLicenseResolution(raw: unknown, submitted?: AiUsage): AiLicenseResolution {
  keys(raw, ["schema_version", "formal_effect", "disclaimer", "usage", ...resolutionFields]);
  ensure(raw.schema_version === "openguard-ai-license-resolution/1" && raw.formal_effect === "advisory_only" && isText(raw.disclaimer));
  const usage = normalizeAiUsage(raw.usage);
  ensure(!submitted || aiUsageFields.every(key => submitted[key] === usage[key]));
  checkResolution(raw);
  return raw as AiLicenseResolution;
}

export function decodeAiLicenseCatalog(raw: unknown): AiLicenseCatalog {
  keys(raw, ["schema_version", "formal_effect", "disclaimer", ...identities, "total_rules", "rules", "clause_fields"]);
  ensure(raw.schema_version === "openguard-ai-license-rules/1" && raw.formal_effect === "advisory_only" && isText(raw.disclaimer)
    && raw.total_rules === 20 && Array.isArray(raw.rules) && raw.rules.length === raw.total_rules
    && Array.isArray(raw.clause_fields) && raw.clause_fields.length === aiClauseFields.length &&
    aiClauseFields.every((field, index) => field === (raw.clause_fields as unknown[])[index]));
  checkIdentity(raw);
  const names = new Map<string, string>();
  const ids = new Set<string>();
  for (const rule of raw.rules) {
    keys(rule, ["id", "aliases", "risk_tags", "reference", "clauses"]);
    ensure(isAiLicenseId(rule.id) && rule.id !== "UNKNOWN" && strings(rule.aliases) && strings(rule.risk_tags));
    ensure(!ids.has(rule.id));
    ids.add(rule.id);
    for (const name of [rule.id, ...rule.aliases]) {
      const folded = foldedWorkbenchText(name.trim());
      ensure(!names.has(folded) || names.get(folded) === rule.id);
      names.set(folded, rule.id);
    }
    checkReference(rule.reference);
    keys(rule.clauses, aiClauseFields);
    checkClauses(rule.clauses);
  }
  return raw as unknown as AiLicenseCatalog;
}

const pointFields = ["evidence_id", "locator"] as const;
const coordinateFields = ["sha256", "start_line", "end_line", "pointer"] as const;
function checkLocation(value: Record<string, unknown>) {
  const { sha256, start_line: start, end_line: end } = value;
  const isLine = (n: unknown): n is number => isCount(n) && n > 0;
  ensure(isText(value.evidence_id) && relativePath(value.locator) && (sha256 == null || isHash(sha256)) &&
    (start == null || isLine(start)) && (end == null || isLine(end)) &&
    (!isLine(start) || !isLine(end) || end >= start) &&
    (!Object.hasOwn(value, "pointer") || isText(value.pointer)));
  ensure(coordinateFields.every(key => !Object.hasOwn(value, key) || value[key] !== undefined));
}

function checkLocalFact(value: unknown): asserts value is LocalFact {
  keys(value, [...pointFields, "sha256", "start_line", "end_line", "source_format", "schema_version", "field", "value"],
    ["pointer", "byte_range"]);
  checkLocation(value);
  ensure(value.schema_version === "openguard-ai-asset-fact/1" && isText(value.source_format) && isHash(value.sha256)
    && !["reference", "ai_bom_observation"].includes(value.source_format) && isText(value.field)
    && (typeof value.value === "string" || typeof value.value === "boolean" || Number.isSafeInteger(value.value)));
  if (Object.hasOwn(value, "byte_range")) {
    const range = value.byte_range;
    ensure(Array.isArray(range) && range.length === 2 && isCount(range[0]) && isCount(range[1]) && range[0] < range[1]);
  }
}

function checkEvidence(value: unknown): asserts value is AiEvidence {
  ensure(isRecord(value));
  if (value.source_format === "reference" || value.source_format === "ai_bom_observation") {
    const observed = value.source_format === "ai_bom_observation";
    keys(value, [...pointFields, "source_format", "method", ...(observed ? ["observed_field", "observed_value", "verification_status"] : [])], coordinateFields);
    checkLocation(value);
    ensure(isText(value.method) && (!observed || (one(value.observed_field, ["type", "reported_license", "derived_from", "trained_on"])
      && isText(value.observed_value) && value.verification_status === "pending")));
  } else checkLocalFact(value);
}

function checkClaim(value: unknown): asserts value is LicenseClaim {
  keys(value, [...pointFields, "sha256", "start_line", "end_line", "license_id", "raw_value", "source_format"], ["pointer"]);
  checkLocation(value);
  ensure(isAiLicenseId(value.license_id) && isText(value.raw_value) && isText(value.source_format) && isHash(value.sha256));
}

function checkAsset(value: unknown): asserts value is AiAsset {
  keys(value, ["asset_id", "asset_type", "name", "provider", "version", "root_path", ...resolutionFields, "alerts", "next_action",
    "review_required", "evidence", "coverage_gaps", "license_claims", "conflicts", "lineage_status",
    "remote_observation_status", "remote_unverified_observations"]);
  checkResolution(value);
  ensure(isText(value.asset_id) && isText(value.name) && one(value.asset_type, aiAssetTypes)
    && nullableText(value.provider) && nullableText(value.version) && (value.root_path === null || value.root_path === "" || relativePath(value.root_path))
    && strings(value.alerts) && isText(value.next_action) && value.review_required === (value.risk_level !== "low")
    && one(value.lineage_status, ["declared", "undeclared"]) &&
    one(value.remote_observation_status, ["not_recorded", "unavailable", "unverified"])
    && Array.isArray(value.evidence) && Array.isArray(value.coverage_gaps) && Array.isArray(value.license_claims)
    && Array.isArray(value.conflicts) && Array.isArray(value.remote_unverified_observations));
  const evidence = new Map<string, AiEvidence>();
  for (const row of value.evidence) {
    checkEvidence(row);
    ensure(!evidence.has(row.evidence_id));
    evidence.set(row.evidence_id, row);
  }
  for (const gap of value.coverage_gaps) {
    checkLocalFact(gap);
    const original = evidence.get(gap.evidence_id);
    ensure(gap.field === "coverage_gap" && !!original && "field" in original &&
      original.field === gap.field && original.value === gap.value && original.locator === gap.locator && original.sha256 === gap.sha256);
  }
  const claims = new Map<string, LicenseClaim>();
  for (const claim of value.license_claims) {
    checkClaim(claim);
    const original = evidence.get(claim.evidence_id);
    ensure(!claims.has(claim.evidence_id) && !!original && "field" in original &&
      ["license", "license_name", "license_link"].includes(original.field) &&
      original.value === claim.raw_value && original.locator === claim.locator && original.sha256 === claim.sha256 &&
      original.source_format === claim.source_format && original.pointer === claim.pointer &&
      original.start_line === claim.start_line && original.end_line === claim.end_line);
    claims.set(claim.evidence_id, claim);
  }
  const knownLicenses = new Set([...claims.values()].map(claim => claim.license_id).filter(id => id !== "UNKNOWN"));
  ensure(value.conflicts.length === (knownLicenses.size > 1 ? 1 : 0) &&
    value.resolved_license === (knownLicenses.size === 1 ? [...knownLicenses][0] : "UNKNOWN"));
  for (const conflict of value.conflicts) {
    keys(conflict, ["code", "severity", "outcome", "non_waivable", "parties"]);
    ensure(conflict.code === "AI_LICENSE_CONFLICT" && conflict.severity === "high"
      && conflict.outcome === "review_required" && conflict.non_waivable === true && value.risk_level === "high"
      && Array.isArray(conflict.parties) && conflict.parties.length === claims.size);
    const seen = new Set<string>();
    for (const party of conflict.parties) {
      checkClaim(party);
      const original = claims.get(party.evidence_id);
      ensure(!!original && !seen.has(party.evidence_id) && Object.keys(party).every(key =>
        party[key as keyof LicenseClaim] === original[key as keyof LicenseClaim]));
      seen.add(party.evidence_id);
    }
  }
  ensure((value.remote_observation_status === "unverified") === (value.remote_unverified_observations.length > 0));
  for (const row of value.remote_unverified_observations) {
    keys(row, ["label", "observation"]);
    ensure(row.label === "远端观测声明（待核验）" && isRecord(row.observation));
  }
}

const edgeFields = ["kind", "source_asset_id", "target_asset_id", "target_type", "target_ref", "evidence_ids"] as const;
function checkEdge(value: Record<string, unknown>) {
  ensure(one(value.kind, ["derived_from", "trained_on"]) && isText(value.source_asset_id)
    && nullableText(value.target_asset_id) && value.target_asset_id !== value.source_asset_id &&
    value.target_type === (value.kind === "derived_from" ? "model" : "dataset") && isText(value.target_ref)
    && strings(value.evidence_ids) && value.evidence_ids.length > 0);
}
const edgeIdentity = (edge: AiLineageEdge) => JSON.stringify([edge.kind, edge.source_asset_id, edge.target_asset_id, edge.target_ref]);

function normalizeQuery(options: AiComplianceQuery) {
  const { asset_type, risk_level, q, limit = 50, offset = 0 } = options;
  ensure((asset_type === undefined || one(asset_type, aiAssetTypes)) && (risk_level === undefined || one(risk_level, aiRiskLevels)) &&
    isCount(limit) && limit >= 1 && limit <= 100 && isCount(offset));
  return { asset_type, risk_level, search: workbenchQuery(q), limit, offset };
}

export function decodeAiCompliancePage(raw: unknown, scanId: string, options: AiComplianceQuery = {}): AiCompliancePage {
  const expected = normalizeQuery(options);
  keys(raw, ["schema_version", "scan_id", "summary", "assets", "lineage_edges", "lineage_mismatches",
    "next_action", "limit", "offset", "filtered_total"]);
  ensure(raw.schema_version === "openguard-ai-compliance/1" && isText(scanId) && raw.scan_id === scanId && isText(raw.next_action)
    && raw.limit === expected.limit && raw.offset === expected.offset && isCount(raw.filtered_total)
    && Array.isArray(raw.assets) && raw.assets.length === Math.min(expected.limit, Math.max(0, raw.filtered_total - expected.offset))
    && Array.isArray(raw.lineage_edges) && Array.isArray(raw.lineage_mismatches));
  const summary = raw.summary;
  keys(summary, aiSummaryFields);
  ensure(aiSummaryFields.every(key => isCount(summary[key])));
  const counts = summary as AiSummary;
  ensure(counts.total_assets >= raw.filtered_total
    && counts.assets_with_license + counts.license_conflicts + counts.undeclared_licenses === counts.total_assets
    && counts.high_risk_assets <= counts.total_assets && counts.assets_with_coverage_gaps <= counts.total_assets
    && counts.lineage_mismatches >= raw.lineage_mismatches.length);
  if (!expected.asset_type && !expected.risk_level && expected.search.text === null) ensure(counts.total_assets === raw.filtered_total);
  const assets = new Map<string, AiAsset>();
  let previous = "";
  for (const asset of raw.assets) {
    checkAsset(asset);
    ensure(asset.asset_id > previous && (!expected.asset_type || asset.asset_type === expected.asset_type)
      && (!expected.risk_level || asset.risk_level === expected.risk_level)
      && (expected.search.canonical === null || [asset.name, asset.provider, asset.resolved_license, asset.root_path]
        .some(value => foldedWorkbenchText(value ?? "").includes(expected.search.canonical!))));
    assets.set(asset.asset_id, asset);
    previous = asset.asset_id;
  }
  const edges = new Map<string, AiLineageEdge>();
  const declared = new Set<string>();
  for (const value of raw.lineage_edges) {
    keys(value, edgeFields);
    checkEdge(value);
    const edge = value as AiLineageEdge;
    const source = assets.get(edge.source_asset_id);
    const target = edge.target_asset_id && assets.get(edge.target_asset_id);
    ensure(!!source && (!target || target.asset_type === edge.target_type) && !edges.has(edgeIdentity(edge))
      && edge.evidence_ids.every(id => source.evidence.some(row => row.evidence_id === id)));
    edges.set(edgeIdentity(edge), edge);
    declared.add(edge.source_asset_id);
  }
  for (const asset of assets.values()) ensure((asset.lineage_status === "declared") === declared.has(asset.asset_id));
  const mismatches = new Set<string>();
  for (const value of raw.lineage_mismatches) {
    keys(value, [...edgeFields, "code", "severity", "upstream_license", "downstream_license"]);
    checkEdge(value);
    const mismatch = value as AiLineageMismatch;
    const key = edgeIdentity(mismatch);
    const edge = edges.get(key);
    const target = mismatch.target_asset_id && assets.get(mismatch.target_asset_id);
    ensure(!!edge && !!mismatch.target_asset_id && !mismatches.has(key) && mismatch.code === "AI_LINEAGE_LICENSE_MISMATCH" &&
      mismatch.severity === "high" && isAiLicenseId(mismatch.upstream_license) && mismatch.upstream_license !== "UNKNOWN"
      && mismatch.downstream_license === assets.get(mismatch.source_asset_id)?.resolved_license &&
      (!target || target.resolved_license === mismatch.upstream_license) && edge.evidence_ids.every(id => mismatch.evidence_ids.includes(id)));
    mismatches.add(key);
  }
  return raw as unknown as AiCompliancePage;
}

export async function readAiCompliance(scanId: string, options: AiComplianceQuery = {}, signal?: AbortSignal) {
  ensure(/^scn_(?:[0-9a-hjkmnp-tv-z]{26}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/.test(scanId));
  const { asset_type, risk_level, search, limit, offset } = normalizeQuery(options);
  const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (asset_type) query.set("asset_type", asset_type);
  if (risk_level) query.set("risk_level", risk_level);
  if (search.text) query.set("q", search.text);
  const wire = await request("/scans/" + encodeURIComponent(scanId) + "/ai-compliance?" + query,
    { method: "GET", cache: "no-store" }, signal, 200);
  return decodeAiCompliancePage(wire, scanId, options);
}

function stableRuleJson(value: unknown): string {
  if (Array.isArray(value)) return "[" + value.map(stableRuleJson).join(",") + "]";
  if (isRecord(value)) return "{" + Object.keys(value).sort()
    .map(key => JSON.stringify(key) + ":" + stableRuleJson(value[key])).join(",") + "}";
  return JSON.stringify(value);
}

export async function readAiLicenseCatalog(signal?: AbortSignal) {
  const catalog = decodeAiLicenseCatalog(await request("/rules/ai-licenses", { method: "GET", cache: "no-store" }, signal, 200));
  const bytes = new TextEncoder().encode(stableRuleJson(catalog.rules));
  const result = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  ensure(Array.from(result, byte => byte.toString(16).padStart(2, "0")).join("") === catalog.rules_sha256);
  signal?.throwIfAborted();
  return catalog;
}

export async function resolveAiLicense(license: string, usage: AiUsage, signal?: AbortSignal) {
  const normalized = typeof license === "string" ? license.trim() : "";
  if (!normalized || Array.from(normalized).length > 350) throw new Error("请输入 1 至 350 个字符的许可标识。");
  normalizeAiUsage(usage);
  const body = JSON.stringify({ license: normalized, usage });
  // Same-origin POST supplies Origin in the browser; request adds the session CSRF header.
  return decodeAiLicenseResolution(await request("/rules/ai-licenses/resolve",
    { method: "POST", headers: { "Content-Type": "application/json" }, body, cache: "no-store" }, signal, 200), usage);
}

export function needsAiSessionRefresh(failure: unknown) {
  return failure instanceof ApiError && failure.status === 403 &&
    (failure.code === "auth_csrf_rejected" || failure.code === "origin_rejected");
}

export async function refreshAiLicenseSession() {
  return !!(await readAccountSession()).user;
}

export function aiComplianceError(failure: unknown) {
  if (failure instanceof ApiError || failure instanceof AccountError) {
    if (failure.status === 401) return "请登录工作台后继续查看或试算。";
    if (failure.code === "origin_rejected") return "请返回工作台的同源页面，刷新会话后重新提交。";
    if (failure.code === "auth_csrf_rejected") return "会话校验已失效。请刷新会话，核对输入后重新提交。";
    const copy: Record<number, string> = {
      400: "请核对筛选条件、关键词长度和分页范围。",
      403: "当前账户无法执行此操作。请核对会话和访问范围。",
      404: "当前账户未找到这份扫描。请在扫描历史中核对任务。",
      409: "扫描结果尚未就绪。请查看扫描进度，完成后再读取。",
      413: "试算输入过大。请缩短许可标识后重试。",
      422: "试算内容未通过校验。请核对许可标识和四项用途。",
      429: "读取或试算次数较多。请稍等一分钟后重试。",
      503: "AI 许可目录暂不可用。请稍后重新读取。",
    };
    return copy[failure.status] ?? "AI 合规服务未完成请求。请检查工作台后端后重试。";
  }
  return failure instanceof Error ? failure.message : "AI 合规数据读取失败，请重试。";
}
