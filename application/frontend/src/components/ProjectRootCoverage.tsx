import { ScanModeBadge } from "./ScanModeNotice";
import { familyLabel, packageFamily, sourceFormatFromPath, isSourceFormat } from "../services/sourceFormats";
import type { Scan } from "../types/domain";
import { resourceRoot, unmappedRoot } from "../services/projectCoverage";

const statusLabels = { ok: "已有覆盖", partial: "部分覆盖", unobserved: "未观测" };
export const unknownRootLabel = "未记录权威根归属（不猜测目录）";

export function RootCoverageMap({ scan, selected, onSelect }: {
  scan: Scan;
  selected: string;
  onSelect: (path: string) => void;
}) {
  const unbound = scan.resources.filter(item => resourceRoot(scan.resourceRootMap, item.id) === null).length;
  const roots = scan.projectRoots ?? [];
  const families = new Map<string, Set<string>>();
  for (const item of scan.resources) {
    const directory = resourceRoot(scan.resourceRootMap, item.id);
    if (!directory || item.type !== "Package") continue;
    const group = families.get(directory) ?? new Set<string>();
    group.add(packageFamily(item));
    families.set(directory, group);
  }
  return <section className="og-v32-card og-v32-coverage" data-dense-roots={roots.length >= 8} aria-labelledby="root-map-title">
    <div className="og-v32-card-heading">
      <div><h2 id="root-map-title">多根扫描覆盖图</h2><ScanModeBadge mode={scan.scanMode} /></div>
      {selected && <button type="button" onClick={() => onSelect("")}>清除根目录筛选</button>}
    </div>
    {scan.projectRootInventoryComplete !== true && <p className="og-v32-note" role="status">
      历史或未完整记录覆盖目录清单。下方仅展示有证据记录的目录。
    </p>}
    {!roots.length && <p>当前未读取到根目录覆盖记录。</p>}
    <div className="og-v32-root-grid">{roots.map(root => {
      const known = families.get(root.root_path);
      const family = known?.size === 1 ? [...known][0] : root.ecosystem ?? "unknown";
      const formats = root.manifest_paths.map(sourceFormatFromPath).filter(isSourceFormat);
      const ratio = root.resource_count ? root.licensed_resource_count / root.resource_count : null;
      return <button type="button" key={root.root_path} aria-pressed={selected === root.root_path}
        data-root-path={root.root_path} className="og-v32-root" onClick={() => onSelect(root.root_path)}>
        <span className="og-v32-root-heading"><strong><code>{root.root_path}</code></strong>
          <span className="og-v32-tag" data-tone={root.status}>{statusLabels[root.status]} · {root.status}</span>
        </span>
        <span>{root.name} · {familyLabel(family, formats)}</span>
        <span className="og-v32-root-files">{root.manifest_paths.length ? root.manifest_paths.join("、") : "未记录清单路径"}</span>
        <svg className="og-v32-track" viewBox="0 0 100 5" preserveAspectRatio="none" aria-hidden="true">
          <rect width="100" height="5" fill="var(--og-v32-line)" />
          {ratio !== null && <rect width={ratio * 100} height="5" fill="var(--og-v32-green)" />}
        </svg>
        <span>声明许可 {root.licensed_resource_count}/{root.resource_count} · 发现 {root.finding_count}</span>
      </button>;
    })}</div>
    {unbound > 0 && <button type="button" className="og-v32-unmapped" aria-pressed={selected === unmappedRoot}
      onClick={() => onSelect(unmappedRoot)}>{unknownRootLabel} · {unbound} 项</button>}
  </section>;
}
