import type { Resource, Scan } from "../types/domain";
import { relativePath } from "./dependencyEvidence";
import { filterResources } from "./model";
import { decodeProjectCoverage, resourceRoot, unmappedRoot } from "./projectCoverage";
import { request } from "./scans";
import { familyFromFormats, isSourceFormat, isSourceFormatList, packageFamily, sourceFormatFromPath, type SourceFormat } from "./sourceFormats";
import { foldedWorkbenchText, workbenchQuery } from "./workbenchQuery";
import { isCount, isRecord, isText, isTextList } from "./workbenchWire";

const ecosystems = ["npm", "pypi", "golang", "cargo", "maven", "unknown"] as const;
const verificationStatuses = ["verified", "pending", "rejected", "not_applicable"] as const;
export const filterEcosystems = [...ecosystems, "composer", "nuget", "generic"] as const;
type Ecosystem = typeof filterEcosystems[number];
type ResourceKind = "component" | "ai_asset";
type VerificationStatus = typeof verificationStatuses[number];

export type ResourceQuery = {
  rootPath?: string;
  q?: string;
  limit?: number;
  offset?: number;
  kind?: ResourceKind;
  ecosystem?: Ecosystem;
  sourceFormat?: SourceFormat;
  provider?: string;
  verificationStatus?: VerificationStatus;
};
export type ResourcePageItem = {
  kind: ResourceKind;
  resource: Record<string, unknown> & { id: string };
  source_format: SourceFormat | null;
  source_formats: SourceFormat[];
};
export type ResourcePage = {
  items: ResourcePageItem[];
  total: number;
  total_count: number;
  limit: number;
  offset: number;
  root_path: string | null;
  q: string | null;
  resource_source_formats: Record<string, SourceFormat[]>;
};

const pageKeys = [
  "filters", "items", "limit", "offset", "project_root_inventory_complete", "project_roots",
  "q", "resource_root_map", "resource_source_formats", "root_path", "total", "total_count",
];
const commonKeys = ["confidence", "detected_by", "evidence_ids", "id", "license_expression_id", "name", "source_url", "version"];
const resourceKeys = {
  component: [...commonKeys, "component_type", "ecosystem", "purl"],
  ai_asset: [...commonKeys, "asset_type", "authorization_status", "provider"],
};
const id = /^(?:cmp|ast|scn)_(?:[0-9a-hjkmnp-tv-z]{26}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;

export class ResourcePaginationUnavailable extends Error {}
function invalid(): never { throw new Error("资源分页响应与本次筛选或冻结资源结构不匹配。"); }
function hasKeys(value: unknown, keys: readonly string[]): value is Record<string, unknown> {
  return isRecord(value) && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
}
const nullableString = (value: unknown) => value === null || typeof value === "string";

function normalize(options: ResourceQuery) {
  const { limit = 50, offset = 0, rootPath = null, kind = null, ecosystem = null,
    provider = null, verificationStatus = null } = options;
  if (!isCount(limit) || limit < 1 || limit > 100 || !isCount(offset) || offset > 100000 ||
    !(rootPath === null || rootPath === "." || relativePath(rootPath)) ||
    !(kind === null || kind === "component" || kind === "ai_asset") ||
    (ecosystem !== null && !filterEcosystems.includes(ecosystem)) ||
    (options.sourceFormat !== undefined && !isSourceFormat(options.sourceFormat)) ||
    (provider !== null && (!isText(provider) || Array.from(provider).length > 200)) ||
    (verificationStatus !== null && !verificationStatuses.includes(verificationStatus))) {
    throw new Error("资源分页或筛选参数无效。");
  }
  const search = workbenchQuery(options.q);
  return { limit, offset, rootPath, search, filters: { kind, ecosystem, provider, verification_status: verificationStatus } };
}

export function validateResourcePage(raw: unknown, options: ResourceQuery = {}): ResourcePage {
  const expected = normalize(options);
  if (!hasKeys(raw, pageKeys)) return invalid();
  const { items, filters, resource_source_formats: formatMap } = raw;
  if (!hasKeys(filters, Object.keys(expected.filters))
    || !Object.entries(expected.filters).every(([key, value]) => filters[key] === value)
    || raw.limit !== expected.limit || raw.offset !== expected.offset || raw.root_path !== expected.rootPath
    || raw.q !== expected.search.canonical || !isCount(raw.total_count) || !isCount(raw.total) || !Array.isArray(items)
    || items.length !== raw.total || raw.total !== Math.min(expected.limit, Math.max(raw.total_count - expected.offset, 0))
    || !isRecord(formatMap) || Object.keys(formatMap).length !== items.length) return invalid();
  decodeProjectCoverage(raw);

  let previous = "";
  const ids = new Set<string>();
  for (const item of items) {
    if (!hasKeys(item, ["kind", "resource", "source_format", "source_formats"]) ||
      !(item.kind === "component" || item.kind === "ai_asset") ||
      !hasKeys(item.resource, resourceKeys[item.kind]) ||
      !isText(item.resource.id) || !id.test(item.resource.id) ||
      !item.resource.id.startsWith(item.kind === "component" ? "cmp_" : "ast_") ||
      !isText(item.resource.name) || !nullableString(item.resource.version) || !nullableString(item.resource.source_url)
      || !nullableString(item.resource.license_expression_id) || !isTextList(item.resource.evidence_ids)
      || !isTextList(item.resource.detected_by) || typeof item.resource.confidence !== "number"
      || !Number.isFinite(item.resource.confidence) || item.resource.confidence < 0 || item.resource.confidence > 1
      || !isSourceFormatList(item.source_formats)
      || item.source_format !== (item.source_formats.length === 1 ? item.source_formats[0] : null)) return invalid();
    const resource = item.resource;
    if (item.kind === "component" && (!isText(resource.component_type) || !nullableString(resource.purl)
      || !ecosystems.some(value => value === resource.ecosystem))) return invalid();
    if (item.kind === "ai_asset" && (!isText(resource.asset_type) || !nullableString(resource.provider)
      || !verificationStatuses.some(value => value === resource.authorization_status))) return invalid();
    if (options.sourceFormat && !item.source_formats.includes(options.sourceFormat)) return invalid();
    if (expected.filters.kind && item.kind !== expected.filters.kind) return invalid();
    const family = packageFamily({ name: item.resource.name, ecosystem: resource.ecosystem as string,
      origin: resource.purl as string | null, version: resource.version as string | null });
    if (expected.filters.ecosystem && (item.kind !== "component" || family !== expected.filters.ecosystem)) return invalid();
    const sourceFamily = familyFromFormats(item.source_formats);
    if (sourceFamily && (item.kind !== "component" || family !== sourceFamily)) return invalid();
    const order = item.kind + "/" + item.resource.id;
    if (order <= previous || ids.has(item.resource.id)) return invalid();
    previous = order;
    ids.add(item.resource.id);
    const binding = formatMap[item.resource.id];
    if (!Object.hasOwn(formatMap, item.resource.id) || !isSourceFormatList(binding) || binding.length !== item.source_formats.length
      || !binding.every((format, index) => format === (item.source_formats as SourceFormat[])[index])) return invalid();
  }
  return raw as unknown as ResourcePage;
}

export async function readResourcePage(scanId: string, options: ResourceQuery, signal?: AbortSignal) {
  if (!id.test(scanId) || !scanId.startsWith("scn_")) return invalid();
  const normalized = normalize(options);
  const query = new URLSearchParams({ limit: String(normalized.limit), offset: String(normalized.offset) });
  if (normalized.rootPath !== null) query.set("root_path", normalized.rootPath);
  if (options.sourceFormat) query.set("source_format", options.sourceFormat);
  if (normalized.search.text !== null) query.set("q", normalized.search.text);
  for (const [key, value] of Object.entries(normalized.filters)) if (value !== null) query.set(key, value);
  const raw = await request("/scans/" + encodeURIComponent(scanId) + "/resources?" + query,
    { method: "GET", cache: "no-store" }, signal, 200);
  if (isRecord(raw) && !Object.hasOwn(raw, "total_count") && Array.isArray(raw.items) &&
    raw.total === raw.items.length && raw.items.every(item => hasKeys(item, ["kind", "resource"]))) {
    throw new ResourcePaginationUnavailable("此接口只提供全量快照，已切换为本页客户端分页。");
  }
  return validateResourcePage(raw, options);
}

export function resourcesFromPage(scan: Pick<Scan, "resources">, page: ResourcePage): Resource[] {
  const known = new Map(scan.resources.map(resource => [resource.id, resource]));
  return page.items.map(item => {
    const resource = known.get(item.resource.id);
    if (!resource || resource.name !== item.resource.name || resource.version !== item.resource.version ||
      (familyFromFormats(item.source_formats) && resource.origin !== item.resource.purl)) {
      throw new Error("资源分页与已加载的扫描快照不一致，请重新打开此扫描。");
    }
    return { ...resource, sourceFormats: item.source_formats };
  });
}

export function snapshotResourceFilters(scan: Scan, query: URLSearchParams, selectedRoot: string): Resource[] {
  const params = new URLSearchParams(query);
  const family = params.get("ecosystem");
  const selectedFormat = params.get("source_format");
  params.delete("ecosystem");
  params.delete("q");
  const keyword = workbenchQuery(query.get("q")).canonical;
  const evidence = new Map(scan.evidence.map(item => [item.id, item.path]));
  return filterResources(scan, params).filter(resource => {
    if (family && packageFamily(resource) !== family) return false;
    if (selectedFormat && (!isSourceFormat(selectedFormat) ||
        !recordedResourceFormats(resource, evidence).includes(selectedFormat))) return false;
    if (selectedRoot && (resourceRoot(scan.resourceRootMap, resource.id) ?? unmappedRoot) !== selectedRoot) return false;
    if (!keyword) return true;
    return [resource.name, resource.version, resource.origin, resource.name + "@" + (resource.version ?? ""),
      ...resource.evidenceIds.map(eid => evidence.get(eid))]
      .some(value => value && foldedWorkbenchText(value).includes(keyword));
  });
}

export function inventoryWindow(total: number, limit: number, offset: number, returned: number) {
  const end = offset + returned;
  return { first: returned > 0 ? offset + 1 : 0, last: returned > 0 ? end : 0,
    previous: offset > 0 ? Math.max(0, offset - limit) : null,
    next: returned > 0 && end < total && end <= 100000 ? end : null };
}

export function recordedResourceFormats(resource: Resource, evidencePaths: ReadonlyMap<string, string | undefined>) {
  const fromPaths = () => resource.evidenceIds.map(id => sourceFormatFromPath(evidencePaths.get(id)))
    .filter((format): format is SourceFormat => format !== null);
  return resource.sourceFormats ?? [...new Set(fromPaths())].sort();
}
