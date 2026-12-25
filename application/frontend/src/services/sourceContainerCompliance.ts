import { AccountError } from "./auth";
import { relativePath } from "./dependencyEvidence";
import { ApiError, request } from "./scans";
import { workbenchQuery } from "./workbenchQuery";
import { isCount, isHash, isNullableText, isRecord, isText } from "./workbenchWire";

export const sourceHeaderStatuses = ["ok", "conflict", "root_conflict", "unknown", "missing"] as const;
export const sourceHeaderPolicyTags = [
  "source_header_conflict", "source_header_root_conflict", "source_header_unknown", "source_header_missing",
] as const;
export const containerManifestTypes = ["dockerfile", "compose"] as const;
export const containerRiskLevels = ["high", "medium", "low", "review_required"] as const;
export const containerPinningStatuses = ["exempt", "digest_pinned", "tag_only", "floating_tag"] as const;
export const containerRiskPolicyTags = [
  "unpinned_image", "dynamic_source_gap", "redistribution_notice", "unknown_base_image",
] as const;
export const containerBaseFamilies = [
  "scratch", "distroless", "alpine", "debian", "ubuntu", "python", "node",
  "golang", "rust", "openjdk", "nginx", "postgres", "redis", "UNKNOWN",
] as const;

export const pinnedContainerRulesSha256 = "c15e8d8e721ad12d7989b4df87ed2b0ec1fe788e124acb455f25cbb927b00e3f";
export const pinnedContainerFileSha256 = "6697f8a3b50012ae3e4196a5518a76a76f3b8ddd4f0efd6ffd71290f97fd8327";

export type SourceHeaderStatus = typeof sourceHeaderStatuses[number];
export type SourceHeaderPolicyTag = typeof sourceHeaderPolicyTags[number];
export type ContainerManifestType = typeof containerManifestTypes[number];
export type ContainerRiskLevel = typeof containerRiskLevels[number];
export type ContainerPinningStatus = typeof containerPinningStatuses[number];
export type ContainerRiskPolicyTag = typeof containerRiskPolicyTags[number];

export type SourceHeaderDeclaration = {
  line: number;
  raw_value: string;
  canonical_expression: string | null;
  supported: boolean;
  evidence_id: string;
};

export type SourceHeaderCopyright = {
  line: number;
  text: string;
  evidence_id: string;
};

export type SourceHeaderFile = {
  locator: string;
  extension: string;
  sha256: string;
  status: SourceHeaderStatus;
  resolved_license: string | null;
  spdx_declarations: SourceHeaderDeclaration[];
  copyright_notices: SourceHeaderCopyright[];
  compatibility_status: string | null;
  compatibility_rule_id: string | null;
  alerts: string[];
  evidence_ids: string[];
};

export type SourceHeaderFinding = {
  code: "SOURCE_HEADER_CONFLICT" | "SOURCE_HEADER_ROOT_CONFLICT" | "SOURCE_HEADER_UNKNOWN";
  rule_id: string;
  severity: "error" | "warning" | "note";
  non_waivable: boolean;
  locator: string;
  sha256: string;
  start_line: number;
  end_line: number;
  resolved_license: string | null;
  target_license: string | null;
  compatibility_status: string | null;
  declarations: SourceHeaderDeclaration[];
  evidence_ids: string[];
  message: string;
};

export type SourceHeaderDiagnostic = {
  code: string;
  scanned_files: number;
  omitted_files: number;
  message: string;
};

export type SourceHeaderSummary = {
  total_source_files: number;
  files_with_spdx: number;
  files_with_copyright: number;
  missing_header_files: number;
  spdx_coverage_ratio: number;
  ok_files: number;
  conflict_files: number;
  root_conflict_files: number;
  unknown_files: number;
  total_bytes_read: number;
  truncated: boolean;
  diagnostics: SourceHeaderDiagnostic[];
  license_counts: Record<string, number>;
};

export type SourceHeadersPage = {
  schema_version: "openguard-source-headers/1";
  scan_id: string;
  target_license: { license: string | null; source: string; status: string };
  summary: SourceHeaderSummary;
  filtered_total: number;
  limit: number;
  offset: number;
  files: SourceHeaderFile[];
  findings: SourceHeaderFinding[];
  next_action: string;
};

export type SourceHeadersQuery = {
  status?: SourceHeaderStatus;
  extension?: string;
  q?: string;
  target_license?: string;
  limit?: number;
  offset?: number;
};

export type ContainerStageOrService = {
  kind: "stage" | "service";
  name: string;
  raw_ref: string | null;
  start_line: number;
  end_line: number;
  evidence_id: string;
  stage_index?: number;
  stage_role?: string;
  is_internal_stage_ref?: boolean;
  build_context?: string | null;
  linked_dockerfile?: string | null;
  linked_dockerfile_found?: boolean;
};

export type ContainerSystemPackage = {
  stage_name: string;
  manager: string;
  package: string;
  start_line: number;
  end_line: number;
  evidence_id: string;
  notice_matched: boolean;
  license_hint: string | null;
  redistribution_risk: string | null;
};

export type ContainerCoverageGap = {
  code: string;
  detail: string;
  start_line: number | null;
  end_line: number | null;
  evidence_id: string;
};

export type ContainerManifest = {
  path: string;
  sha256: string;
  manifest_type: ContainerManifestType;
  evidence_id: string;
  stages_or_services: ContainerStageOrService[];
  packages: ContainerSystemPackage[];
  linked_manifests: string[];
  coverage_gaps: ContainerCoverageGap[];
};

export type ContainerRuleMatched = {
  family: string;
  ruleset_version: string;
  rules_sha256: string;
  file_sha256: string;
  reference: { url: string };
};

export type ContainerImage = {
  image_id: string;
  manifest_path: string;
  manifest_type: ContainerManifestType;
  stage_or_service: string | null;
  stage_role: string;
  raw_ref: string;
  registry: string | null;
  image_name: string;
  tag: string | null;
  digest: string | null;
  pinned: boolean;
  pinning_status: ContainerPinningStatus;
  has_dynamic_gap: boolean;
  base_family: string;
  base_os_family: string | null;
  risk_level: ContainerRiskLevel;
  risk_tags: string[];
  license_summary: string;
  checklist: string[];
  rule_matched: ContainerRuleMatched | null;
  alerts: string[];
  sha256: string;
  start_line: number;
  end_line: number;
  evidence_ids: string[];
};

export type ContainerFinding = {
  code: "CONTAINER_IMAGE_UNPINNED" | "CONTAINER_BASE_REDISTRIBUTION_NOTICE" | "CONTAINER_DYNAMIC_SOURCE_GAP";
  severity: "error" | "warning" | "note";
  manifest_path: string;
  manifest_type: ContainerManifestType;
  stage_or_service: string | null;
  image_id: string | null;
  image_ref: string | null;
  base_family: string | null;
  sha256: string;
  start_line: number | null;
  end_line: number | null;
  evidence_ids: string[];
  message: string;
  pinning_status?: ContainerPinningStatus;
  package?: string;
  manager?: string;
  license_hint?: string | null;
  gap_code?: string;
};

export type ContainerSummary = {
  total_manifests: number;
  dockerfile_count: number;
  compose_count: number;
  total_stages_or_services: number;
  external_image_count: number;
  unpinned_image_count: number;
  floating_tag_count: number;
  unknown_base_image_count: number;
  dynamic_gap_count: number;
  redistribution_notice_count: number;
  policy_blocked_count: number;
};

export type ContainerCompliancePage = {
  schema_version: "openguard-container-compliance/1";
  scan_id: string;
  ruleset_version: string;
  summary: ContainerSummary;
  filtered_total: number;
  limit: number;
  offset: number;
  manifests: ContainerManifest[];
  images: ContainerImage[];
  findings: ContainerFinding[];
  next_action: string;
};

export type ContainerComplianceQuery = {
  manifest_type?: ContainerManifestType;
  risk_level?: ContainerRiskLevel;
  q?: string;
  limit?: number;
  offset?: number;
};

export type ContainerBaseImageRule = {
  family: string;
  aliases: string[];
  base_os_family: string;
  redistribution_risk: ContainerRiskLevel;
  license_summary: string;
  verification_checklist: string[];
  reference: { url: string };
};

export type ContainerPackageNotice = {
  package: string;
  aliases: string[];
  managers: string[];
  license_hint: string;
  redistribution_risk: ContainerRiskLevel;
  summary: string;
  verification_checklist: string[];
  reference: { url: string };
};

export type ContainerRulesCatalog = {
  schema_version: "openguard-container-compliance-rules/1";
  ruleset_version: string;
  rules_sha256: string;
  file_sha256: string;
  formal_effect: "advisory_only";
  disclaimer: string;
  total_base_image_rules: 13;
  total_package_notices: 13;
  base_image_rules: ContainerBaseImageRule[];
  package_notices: ContainerPackageNotice[];
};

const scanIdPattern = /^scn_(?:[0-9a-hjkmnp-tv-z]{26}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/;
const extensionPattern = /^\.?[A-Za-z0-9]{1,16}$/;
const imageIdPattern = /^cnt_[0-9a-f]{24}$/;

function ensure(condition: unknown): asserts condition {
  if (!condition) throw new Error("源码文件头或容器合规响应与接口契约不一致，请重新读取。");
}

function keys(value: unknown, required: readonly string[], optional: readonly string[] = []): asserts value is Record<string, unknown> {
  ensure(isRecord(value) && required.every(k => Object.hasOwn(value, k)) &&
    Object.keys(value).every(k => required.includes(k) || optional.includes(k)));
}

function one<const T extends readonly string[]>(value: unknown, options: T): value is T[number] {
  return typeof value === "string" && options.includes(value);
}

function uniqueStrings(value: unknown, max = 500): value is string[] {
  return Array.isArray(value) && value.length <= max && value.every(isText) && new Set(value).size === value.length;
}

function positiveLine(value: unknown): value is number {
  return isCount(value) && value >= 1;
}

function checkHttpsRef(value: unknown) {
  keys(value, ["url"]);
  ensure(typeof value.url === "string" && /^https:\/\/[^/]/i.test(value.url));
  const parsed = new URL(value.url);
  ensure(parsed.protocol === "https:" && !!parsed.hostname && !parsed.username && !parsed.password);
}

function decodeDeclaration(raw: unknown): SourceHeaderDeclaration {
  keys(raw, ["line", "raw_value", "canonical_expression", "supported", "evidence_id"]);
  ensure(positiveLine(raw.line) && isText(raw.raw_value) && isNullableText(raw.canonical_expression) &&
    typeof raw.supported === "boolean" && isText(raw.evidence_id));
  return raw as SourceHeaderDeclaration;
}

function decodeCopyright(raw: unknown): SourceHeaderCopyright {
  keys(raw, ["line", "text", "evidence_id"]);
  ensure(positiveLine(raw.line) && isText(raw.text) && isText(raw.evidence_id));
  return raw as SourceHeaderCopyright;
}

function decodeSourceHeaderFile(raw: unknown): SourceHeaderFile {
  keys(raw, [
    "locator", "extension", "sha256", "status", "resolved_license", "spdx_declarations",
    "copyright_notices", "compatibility_status", "compatibility_rule_id", "alerts", "evidence_ids",
  ]);
  ensure(relativePath(raw.locator) && isText(raw.extension) && isHash(raw.sha256) &&
    one(raw.status, sourceHeaderStatuses) && isNullableText(raw.resolved_license) &&
    Array.isArray(raw.spdx_declarations) && Array.isArray(raw.copyright_notices) &&
    isNullableText(raw.compatibility_status) && isNullableText(raw.compatibility_rule_id) &&
    uniqueStrings(raw.alerts) && uniqueStrings(raw.evidence_ids));
  raw.spdx_declarations.forEach(decodeDeclaration);
  raw.copyright_notices.forEach(decodeCopyright);
  if (raw.status === "conflict") ensure(raw.resolved_license === null && raw.alerts.includes("SOURCE_HEADER_CONFLICT"));
  if (raw.status === "missing") ensure(raw.spdx_declarations.length === 0 && raw.resolved_license === null);
  return raw as SourceHeaderFile;
}

function decodeSourceHeaderFinding(raw: unknown): SourceHeaderFinding {
  keys(raw, [
    "code", "rule_id", "severity", "non_waivable", "locator", "sha256", "start_line", "end_line",
    "resolved_license", "target_license", "compatibility_status", "declarations", "evidence_ids", "message",
  ]);
  ensure(one(raw.code, ["SOURCE_HEADER_CONFLICT", "SOURCE_HEADER_ROOT_CONFLICT", "SOURCE_HEADER_UNKNOWN"]) &&
    isText(raw.rule_id) && one(raw.severity, ["error", "warning", "note"]) && typeof raw.non_waivable === "boolean" &&
    relativePath(raw.locator) && isHash(raw.sha256) && positiveLine(raw.start_line) && positiveLine(raw.end_line) &&
    raw.end_line >= raw.start_line && isNullableText(raw.resolved_license) && isNullableText(raw.target_license) &&
    isNullableText(raw.compatibility_status) && Array.isArray(raw.declarations) &&
    uniqueStrings(raw.evidence_ids) && raw.evidence_ids.length > 0 && isText(raw.message));
  raw.declarations.forEach(decodeDeclaration);
  if (raw.code === "SOURCE_HEADER_CONFLICT") ensure(raw.non_waivable === true && raw.severity === "error");
  return raw as SourceHeaderFinding;
}

export function decodeSourceHeadersPage(
  raw: unknown,
  scanId: string,
  expected?: Pick<SourceHeadersQuery, "limit" | "offset" | "status">,
): SourceHeadersPage {
  keys(raw, [
    "schema_version", "scan_id", "target_license", "summary", "filtered_total",
    "limit", "offset", "files", "findings", "next_action",
  ]);
  ensure(raw.schema_version === "openguard-source-headers/1" && raw.scan_id === scanId && isText(raw.next_action));
  keys(raw.target_license, ["license", "source", "status"]);
  ensure(isNullableText(raw.target_license.license) && isText(raw.target_license.source) && isText(raw.target_license.status));
  keys(raw.summary, [
    "total_source_files", "files_with_spdx", "files_with_copyright", "missing_header_files",
    "spdx_coverage_ratio", "ok_files", "conflict_files", "root_conflict_files", "unknown_files",
    "total_bytes_read", "truncated", "diagnostics", "license_counts",
  ]);
  const s = raw.summary;
  for (const field of [
    "total_source_files", "files_with_spdx", "files_with_copyright", "missing_header_files",
    "ok_files", "conflict_files", "root_conflict_files", "unknown_files", "total_bytes_read",
  ] as const) ensure(isCount(s[field]));
  ensure(typeof s.spdx_coverage_ratio === "number" && Number.isFinite(s.spdx_coverage_ratio) &&
    s.spdx_coverage_ratio >= 0 && s.spdx_coverage_ratio <= 1 && typeof s.truncated === "boolean");
  ensure(Array.isArray(s.diagnostics));
  for (const diag of s.diagnostics) {
    keys(diag, ["code", "scanned_files", "omitted_files", "message"]);
    ensure(isText(diag.code) && isCount(diag.scanned_files) && isCount(diag.omitted_files) && isText(diag.message));
  }
  ensure(isRecord(s.license_counts) && Object.entries(s.license_counts).every(([k, v]) => isText(k) && isCount(v)));
  ensure((s.files_with_spdx as number) + (s.missing_header_files as number) === (s.total_source_files as number));
  ensure(isCount(raw.filtered_total) && isCount(raw.limit) && raw.limit >= 1 && raw.limit <= 200 && isCount(raw.offset));
  ensure(Array.isArray(raw.files) && Array.isArray(raw.findings));
  if (expected?.limit !== undefined) ensure(raw.limit === expected.limit);
  if (expected?.offset !== undefined) ensure(raw.offset === expected.offset);
  ensure(raw.files.length === Math.min(raw.limit, Math.max(0, raw.filtered_total - raw.offset)));
  const files = raw.files.map(decodeSourceHeaderFile);
  for (let i = 1; i < files.length; i++) ensure(files[i - 1].locator < files[i].locator);
  if (expected?.status) ensure(files.every(file => file.status === expected.status));
  raw.findings.forEach(decodeSourceHeaderFinding);
  return raw as SourceHeadersPage;
}

function decodeStageOrService(raw: unknown): ContainerStageOrService {
  keys(
    raw,
    ["kind", "name", "raw_ref", "start_line", "end_line", "evidence_id"],
    ["stage_index", "stage_role", "is_internal_stage_ref", "build_context", "linked_dockerfile", "linked_dockerfile_found"],
  );
  ensure(one(raw.kind, ["stage", "service"]) && isText(raw.name) && isNullableText(raw.raw_ref) &&
    positiveLine(raw.start_line) && positiveLine(raw.end_line) && raw.end_line >= raw.start_line && isText(raw.evidence_id));
  if (Object.hasOwn(raw, "stage_index")) ensure(isCount(raw.stage_index));
  if (Object.hasOwn(raw, "stage_role")) ensure(isText(raw.stage_role));
  if (Object.hasOwn(raw, "is_internal_stage_ref")) ensure(typeof raw.is_internal_stage_ref === "boolean");
  if (Object.hasOwn(raw, "build_context")) ensure(isNullableText(raw.build_context));
  if (Object.hasOwn(raw, "linked_dockerfile")) ensure(raw.linked_dockerfile === null || relativePath(raw.linked_dockerfile));
  if (Object.hasOwn(raw, "linked_dockerfile_found")) ensure(typeof raw.linked_dockerfile_found === "boolean");
  return raw as ContainerStageOrService;
}

function decodeContainerPackage(raw: unknown): ContainerSystemPackage {
  keys(raw, [
    "stage_name", "manager", "package", "start_line", "end_line",
    "evidence_id", "notice_matched", "license_hint", "redistribution_risk",
  ]);
  ensure(isText(raw.stage_name) && isText(raw.manager) && isText(raw.package) &&
    positiveLine(raw.start_line) && positiveLine(raw.end_line) && raw.end_line >= raw.start_line &&
    isText(raw.evidence_id) && typeof raw.notice_matched === "boolean" &&
    isNullableText(raw.license_hint) && isNullableText(raw.redistribution_risk));
  return raw as ContainerSystemPackage;
}

function decodeContainerManifest(raw: unknown): ContainerManifest {
  keys(raw, [
    "path", "sha256", "manifest_type", "evidence_id",
    "stages_or_services", "packages", "linked_manifests", "coverage_gaps",
  ]);
  ensure(relativePath(raw.path) && isHash(raw.sha256) && one(raw.manifest_type, containerManifestTypes) &&
    isText(raw.evidence_id) && Array.isArray(raw.stages_or_services) && Array.isArray(raw.packages) &&
    Array.isArray(raw.linked_manifests) && raw.linked_manifests.every(relativePath) && Array.isArray(raw.coverage_gaps));
  raw.stages_or_services.forEach(decodeStageOrService);
  raw.packages.forEach(decodeContainerPackage);
  for (const gap of raw.coverage_gaps) {
    keys(gap, ["code", "detail", "start_line", "end_line", "evidence_id"]);
    ensure(isText(gap.code) && isText(gap.detail) && isText(gap.evidence_id) &&
      (gap.start_line === null || positiveLine(gap.start_line)) &&
      (gap.end_line === null || positiveLine(gap.end_line)));
  }
  return raw as ContainerManifest;
}

function decodeContainerImage(raw: unknown): ContainerImage {
  keys(raw, [
    "image_id", "manifest_path", "manifest_type", "stage_or_service", "stage_role",
    "raw_ref", "registry", "image_name", "tag", "digest", "pinned", "pinning_status",
    "has_dynamic_gap", "base_family", "base_os_family", "risk_level", "risk_tags",
    "license_summary", "checklist", "rule_matched", "alerts", "sha256",
    "start_line", "end_line", "evidence_ids",
  ]);
  ensure(typeof raw.image_id === "string" && imageIdPattern.test(raw.image_id) &&
    relativePath(raw.manifest_path) && one(raw.manifest_type, containerManifestTypes) &&
    isText(raw.stage_or_service) && isText(raw.stage_role) && isText(raw.raw_ref) &&
    isNullableText(raw.registry) && isText(raw.image_name) && isNullableText(raw.tag) &&
    isNullableText(raw.digest) && typeof raw.pinned === "boolean" &&
    one(raw.pinning_status, containerPinningStatuses) && typeof raw.has_dynamic_gap === "boolean" &&
    isText(raw.base_family) && isNullableText(raw.base_os_family) &&
    one(raw.risk_level, containerRiskLevels) && uniqueStrings(raw.risk_tags) &&
    isText(raw.license_summary) && uniqueStrings(raw.checklist) &&
    uniqueStrings(raw.alerts) && isHash(raw.sha256) &&
    positiveLine(raw.start_line) && positiveLine(raw.end_line) && raw.end_line >= raw.start_line &&
    uniqueStrings(raw.evidence_ids) && raw.evidence_ids.length > 0);
  if (raw.rule_matched !== null) {
    keys(raw.rule_matched, ["family", "ruleset_version", "rules_sha256", "file_sha256", "reference"]);
    ensure(isText(raw.rule_matched.family) && isText(raw.rule_matched.ruleset_version) &&
      raw.rule_matched.rules_sha256 === pinnedContainerRulesSha256 &&
      raw.rule_matched.file_sha256 === pinnedContainerFileSha256);
    checkHttpsRef(raw.rule_matched.reference);
  }
  return raw as ContainerImage;
}

function decodeContainerFinding(raw: unknown): ContainerFinding {
  keys(
    raw,
    [
      "code", "severity", "manifest_path", "manifest_type", "stage_or_service",
      "image_id", "image_ref", "base_family", "sha256", "start_line", "end_line", "evidence_ids", "message",
    ],
    ["pinning_status", "package", "manager", "license_hint", "gap_code"],
  );
  ensure(one(raw.code, ["CONTAINER_IMAGE_UNPINNED", "CONTAINER_BASE_REDISTRIBUTION_NOTICE", "CONTAINER_DYNAMIC_SOURCE_GAP"]) &&
    one(raw.severity, ["error", "warning", "note"]) && relativePath(raw.manifest_path) &&
    one(raw.manifest_type, containerManifestTypes) && isNullableText(raw.stage_or_service) &&
    (raw.image_id === null || (typeof raw.image_id === "string" && imageIdPattern.test(raw.image_id))) &&
    isNullableText(raw.image_ref) && isNullableText(raw.base_family) && isHash(raw.sha256) &&
    (raw.start_line === null || positiveLine(raw.start_line)) &&
    (raw.end_line === null || positiveLine(raw.end_line)) &&
    uniqueStrings(raw.evidence_ids) && raw.evidence_ids.length > 0 && isText(raw.message));
  return raw as ContainerFinding;
}

export function decodeContainerCompliancePage(
  raw: unknown,
  scanId: string,
  expected?: Pick<ContainerComplianceQuery, "limit" | "offset" | "manifest_type" | "risk_level">,
): ContainerCompliancePage {
  keys(raw, [
    "schema_version", "scan_id", "ruleset_version", "summary", "filtered_total",
    "limit", "offset", "manifests", "images", "findings", "next_action",
  ]);
  ensure(raw.schema_version === "openguard-container-compliance/1" && raw.scan_id === scanId &&
    isText(raw.ruleset_version) && isText(raw.next_action));
  keys(raw.summary, [
    "total_manifests", "dockerfile_count", "compose_count", "total_stages_or_services",
    "external_image_count", "unpinned_image_count", "floating_tag_count", "unknown_base_image_count",
    "dynamic_gap_count", "redistribution_notice_count", "policy_blocked_count",
  ]);
  const s = raw.summary;
  for (const field of Object.keys(s)) ensure(isCount(s[field]));
  ensure((s.dockerfile_count as number) + (s.compose_count as number) === (s.total_manifests as number));
  ensure(isCount(raw.filtered_total) && isCount(raw.limit) && raw.limit >= 1 && raw.limit <= 200 && isCount(raw.offset));
  ensure(Array.isArray(raw.manifests) && Array.isArray(raw.images) && Array.isArray(raw.findings));
  if (expected?.limit !== undefined) ensure(raw.limit === expected.limit);
  if (expected?.offset !== undefined) ensure(raw.offset === expected.offset);
  ensure(raw.images.length === Math.min(raw.limit, Math.max(0, raw.filtered_total - raw.offset)));
  raw.manifests.forEach(decodeContainerManifest);
  const images = raw.images.map(decodeContainerImage);
  if (expected?.manifest_type) ensure(images.every(item => item.manifest_type === expected.manifest_type));
  if (expected?.risk_level) ensure(images.every(item => item.risk_level === expected.risk_level));
  raw.findings.forEach(decodeContainerFinding);
  return raw as ContainerCompliancePage;
}

export function decodeContainerRulesCatalog(raw: unknown): ContainerRulesCatalog {
  keys(raw, [
    "schema_version", "ruleset_version", "rules_sha256", "file_sha256", "formal_effect",
    "disclaimer", "total_base_image_rules", "total_package_notices", "base_image_rules", "package_notices",
  ]);
  ensure(raw.schema_version === "openguard-container-compliance-rules/1" && isText(raw.ruleset_version) &&
    raw.rules_sha256 === pinnedContainerRulesSha256 && raw.file_sha256 === pinnedContainerFileSha256 &&
    raw.formal_effect === "advisory_only" && isText(raw.disclaimer) &&
    raw.total_base_image_rules === 13 && raw.total_package_notices === 13 &&
    Array.isArray(raw.base_image_rules) && raw.base_image_rules.length === 13 &&
    Array.isArray(raw.package_notices) && raw.package_notices.length === 13);
  const families = new Set<string>();
  for (const row of raw.base_image_rules) {
    keys(row, ["family", "aliases", "base_os_family", "redistribution_risk", "license_summary", "verification_checklist", "reference"]);
    ensure(isText(row.family) && !families.has(row.family) && Array.isArray(row.aliases) && row.aliases.every(isText) &&
      isText(row.base_os_family) && one(row.redistribution_risk, containerRiskLevels) &&
      isText(row.license_summary) && uniqueStrings(row.verification_checklist) && row.verification_checklist.length > 0);
    checkHttpsRef(row.reference);
    families.add(row.family);
  }
  const pkgs = new Set<string>();
  for (const row of raw.package_notices) {
    keys(row, ["package", "aliases", "managers", "license_hint", "redistribution_risk", "summary", "verification_checklist", "reference"]);
    ensure(isText(row.package) && !pkgs.has(row.package) && Array.isArray(row.aliases) && row.aliases.every(isText) &&
      uniqueStrings(row.managers) && row.managers.length > 0 && isText(row.license_hint) &&
      one(row.redistribution_risk, containerRiskLevels) && isText(row.summary) &&
      uniqueStrings(row.verification_checklist) && row.verification_checklist.length > 0);
    checkHttpsRef(row.reference);
    pkgs.add(row.package);
  }
  return raw as ContainerRulesCatalog;
}

export async function readSourceHeaders(
  scanId: string,
  query: SourceHeadersQuery = {},
  signal?: AbortSignal,
): Promise<SourceHeadersPage> {
  if (!scanIdPattern.test(scanId)) throw new Error("扫描编号无效，无法读取源码文件头合规。");
  const params = new URLSearchParams();
  if (query.status !== undefined) {
    if (!one(query.status, sourceHeaderStatuses)) throw new Error("源码文件头状态筛选无效。");
    params.set("status", query.status);
  }
  if (query.extension !== undefined && query.extension.trim()) {
    const ext = query.extension.trim();
    if (!extensionPattern.test(ext)) throw new Error("源码扩展名格式无效。");
    params.set("extension", ext);
  }
  if (query.q !== undefined) {
    const cleaned = workbenchQuery(query.q).text;
    if (cleaned) params.set("q", cleaned);
  }
  if (query.target_license !== undefined && query.target_license.trim()) {
    params.set("target_license", query.target_license.trim());
  }
  if (query.limit !== undefined) {
    if (!isCount(query.limit) || query.limit < 1 || query.limit > 200) throw new Error("源码文件头分页每页数量无效。");
    params.set("limit", String(query.limit));
  }
  if (query.offset !== undefined) {
    if (!isCount(query.offset)) throw new Error("源码文件头分页偏移量无效。");
    params.set("offset", String(query.offset));
  }
  const suffix = params.size ? "?" + params : "";
  const raw = await request("/scans/" + encodeURIComponent(scanId) + "/source-headers" + suffix, { method: "GET", cache: "no-store" }, signal, 200);
  return decodeSourceHeadersPage(raw, scanId, query);
}

export async function readContainerCompliance(
  scanId: string,
  query: ContainerComplianceQuery = {},
  signal?: AbortSignal,
): Promise<ContainerCompliancePage> {
  if (!scanIdPattern.test(scanId)) throw new Error("扫描编号无效，无法读取容器合规。");
  const params = new URLSearchParams();
  if (query.manifest_type !== undefined) {
    if (!one(query.manifest_type, containerManifestTypes)) throw new Error("容器清单类型筛选无效。");
    params.set("manifest_type", query.manifest_type);
  }
  if (query.risk_level !== undefined) {
    if (!one(query.risk_level, containerRiskLevels)) throw new Error("容器风险级别筛选无效。");
    params.set("risk_level", query.risk_level);
  }
  if (query.q !== undefined) {
    const cleaned = workbenchQuery(query.q).text;
    if (cleaned) params.set("q", cleaned);
  }
  if (query.limit !== undefined) {
    if (!isCount(query.limit) || query.limit < 1 || query.limit > 200) throw new Error("容器合规分页每页数量无效。");
    params.set("limit", String(query.limit));
  }
  if (query.offset !== undefined) {
    if (!isCount(query.offset)) throw new Error("容器合规分页偏移量无效。");
    params.set("offset", String(query.offset));
  }
  const suffix = params.size ? "?" + params : "";
  const raw = await request("/scans/" + encodeURIComponent(scanId) + "/container-compliance" + suffix, { method: "GET", cache: "no-store" }, signal, 200);
  return decodeContainerCompliancePage(raw, scanId, query);
}

function stableRuleJson(value: unknown): string {
  if (Array.isArray(value)) return "[" + value.map(stableRuleJson).join(",") + "]";
  if (isRecord(value)) return "{" + Object.keys(value).sort()
    .map(k => JSON.stringify(k) + ":" + stableRuleJson(value[k])).join(",") + "}";
  return JSON.stringify(value);
}

export async function readContainerRulesCatalog(signal?: AbortSignal): Promise<ContainerRulesCatalog> {
  const raw = await request("/rules/container-compliance", { method: "GET", cache: "no-store" }, signal, 200);
  const catalog = decodeContainerRulesCatalog(raw);
  const bytes = new TextEncoder().encode(stableRuleJson({
    base_image_rules: catalog.base_image_rules,
    package_notices: catalog.package_notices,
  }));
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  ensure(Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("") === catalog.rules_sha256);
  signal?.throwIfAborted();
  return catalog;
}

export function sourceContainerError(error: unknown): string {
  if (error instanceof AccountError || error instanceof ApiError) {
    if (error.status === 401) return "当前会话未登录，请重新登录后查看。";
    if (error.status === 403) return "当前账户无权访问该记录，请核对登录账号。";
    if (error.status === 404) return "未找到对应扫描记录，请返回扫描历史确认。";
    if (error.status === 409) return "扫描尚未就绪，请在扫描进度完成后重试。";
    if (error.status === 400) return "筛选参数或分页条件无效，请核对输入后重试。";
    if (error.status === 429) return "请求过于频繁，请稍候一分钟后再重试。";
    if (error.status >= 500) return "服务暂不可用，请稍后重试。";
  }
  return error instanceof Error ? error.message : "无法读取合规数据，请重试。";
}
