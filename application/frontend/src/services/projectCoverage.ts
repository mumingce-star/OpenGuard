import type { ProjectRootCoverage, Resource, Scan } from "../types/domain";
import { isCount, isNullableText, isRecord, isText, isTextList } from "./workbenchWire";
import { relativePath } from "./dependencyEvidence";

const coverageKeys = ["project_roots", "resource_root_map", "project_root_inventory_complete"] as const;
const knownEcosystems = new Set(["npm", "pypi", "golang", "cargo", "maven", "unknown"]);
export const unmappedRoot = "/unmapped";

export function decodeProjectCoverage(raw: unknown): Pick<Scan, "projectRoots" | "resourceRootMap" | "projectRootInventoryComplete"> {
  if (!isRecord(raw) || !coverageKeys.some(key => Object.hasOwn(raw, key))) return {};
  function invalid(): never { throw new Error("多根覆盖响应不符合接口约定。"); }
  if (!Array.isArray(raw.project_roots) || !isRecord(raw.resource_root_map) ||
    typeof raw.project_root_inventory_complete !== "boolean") invalid();

  const paths = new Set<string>();
  const projectRoots: ProjectRootCoverage[] = raw.project_roots.map(value => {
    if (!isRecord(value)) return invalid();
    const { root_id, root_path, name, ecosystem, manifest_paths, resource_count, licensed_resource_count,
      unlicensed_resource_count, finding_count, status } = value;
    if (!isNullableText(root_id) || !isText(name) || !(root_path === "." || relativePath(root_path)) ||
      paths.has(root_path) || !(ecosystem === null || (typeof ecosystem === "string" && knownEcosystems.has(ecosystem))) ||
      !isTextList(manifest_paths) || !manifest_paths.every(relativePath) ||
      !isCount(resource_count) || !isCount(licensed_resource_count) || !isCount(unlicensed_resource_count) ||
      licensed_resource_count + unlicensed_resource_count !== resource_count || !isCount(finding_count) ||
      !(status === "ok" || status === "partial" || status === "unobserved")) return invalid();
    paths.add(root_path);
    return { root_id, root_path, name, ecosystem, manifest_paths, resource_count, licensed_resource_count,
      unlicensed_resource_count, finding_count, status };
  });

  const bindings = Object.entries(raw.resource_root_map).map(([id, path]) => {
    if (!isText(id) || typeof path !== "string" || !paths.has(path)) return invalid();
    return [id, path] as const;
  });
  return { projectRoots, resourceRootMap: Object.fromEntries(bindings), projectRootInventoryComplete: raw.project_root_inventory_complete };
}

export function resourceRoot(map: Scan["resourceRootMap"], resourceId: string) {
  return map && Object.hasOwn(map, resourceId) ? map[resourceId] : null;
}

export function groupObservedRoots(resources: readonly Resource[], map: Scan["resourceRootMap"]) {
  const groups = new Map<string | null, Resource[]>();
  for (const resource of resources) {
    const path = resourceRoot(map, resource.id);
    const rows = groups.get(path) ?? [];
    rows.push(resource);
    groups.set(path, rows);
  }
  const confirmed = [...groups.keys()].filter((key): key is string => key !== null).sort();
  return [...confirmed, null].filter(directory => groups.has(directory))
    .map(directory => ({ directory, rows: groups.get(directory)! }));
}
