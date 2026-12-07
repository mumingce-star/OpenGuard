import { recordedResourceFormats } from "../services/resourceQuery";
import { sourceFormatLabels, type SourceFormat } from "../services/sourceFormats";
import { defaultTargets } from "../services/licenseCompatibility";
import type { Scan } from "../types/domain";

export type BarPoint = { label: string; value: number; display?: string; tone?: string };
const spdx = new Set(defaultTargets.filter(id => id !== "PROPRIETARY"));

export function HorizontalBars({ points, label, maximum }: { points: readonly BarPoint[]; label: string; maximum?: number }) {
  const max = Math.max(1, maximum ?? Math.max(0, ...points.map(point => point.value)));
  return <div role="group" aria-label={label} className="og-v32-bars">
    {points.map(point => <div className="og-v32-bar" key={point.label}>
      <span>{point.label}</span>
      <svg viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
        <rect width="100" height="8" rx="1" fill="var(--og-v32-line)" />
        <rect width={point.value / max * 100} height="8" rx="1" fill={point.tone ?? "var(--og-v32-green)"} />
      </svg>
      <strong>{point.display ?? point.value}</strong>
    </div>)}
  </div>;
}

export function OverviewDistributions({ scan, onRoot }: { scan: Scan; onRoot: (path: string) => void }) {
  const packages = scan.resources.filter(item => item.type === "Package");
  const ecosystems = ["npm", "pypi", "golang", "cargo", "maven"];
  const counts = ecosystems.map(label => ({ label, value: packages.filter(item => item.ecosystem === label).length }));
  const other = packages.length - counts.reduce((total, row) => total + row.value, 0);
  const declarationRows = new Map(scan.declarationSnapshot?.resources.map(item => [item.resource_id, item]));
  const values = new Map<string, number>();
  for (const resource of packages) {
    const observed = declarationRows.get(resource.id);
    const tokens = observed?.normalized_ids.length ? observed.normalized_ids : resource.license ? [resource.license] : [];
    for (const token of new Set(tokens)) {
      if (spdx.has(token)) values.set(token, (values.get(token) ?? 0) + 1);
    }
  }
  const licenses = [...values].map(([label, value]) => ({ label, value }))
    .sort((left, right) => right.value - left.value || left.label.localeCompare(right.label)).slice(0, 8);
  const roots = scan.projectRoots ?? [];
  return <>
    <section className="og-v32-root-ribbon" aria-label="多根覆盖速览">
      <strong>多根覆盖速览</strong>
      {roots.map(root => <button type="button" key={root.root_path} onClick={() => onRoot(root.root_path)}>
        <code>{root.root_path}</code> · {root.resource_count} 项 · {root.status}
      </button>)}
      {!roots.length && <span>未读取到根目录记录</span>}
      {scan.projectRootInventoryComplete !== true && <span>历史或未完整记录覆盖目录清单</span>}
    </section>
    <div className="og-v32-two">
      <section className="og-v32-card">
        <h2>五生态与组件覆盖</h2>
        <p>本次扫描的 {packages.length} 个代码组件。单条以组件总数为基准。</p>
        <HorizontalBars points={other ? [...counts, { label: "生态未记录或超出五生态", value: other }] : counts}
          maximum={packages.length} label="各生态组件数量" />
      </section>
      <section className="og-v32-card">
        <h2>Top declared SPDX 许可证分布</h2>
        <p>展示最多 8 个已观测 SPDX。复合声明按各原子计数，适用性仍待核验。</p>
        {licenses.length ? <HorizontalBars points={licenses} label="规范 SPDX 声明计数" /> : <p>本次没有可展示的规范 SPDX 声明。</p>}
      </section>
    </div>
  </>;
}

export function SourceFormatOverview({ scan }: { scan: Scan }) {
  const evidence = new Map(scan.evidence.map(item => [item.id, item.path]));
  const counts = new Map<SourceFormat, number>();
  let observed = 0;
  for (const resource of scan.resources) {
    const formats = recordedResourceFormats(resource, evidence);
    if (formats.length) observed++;
    for (const format of formats) counts.set(format, (counts.get(format) ?? 0) + 1);
  }
  const items = [...counts].sort(([left, a], [right, b]) => b - a || left.localeCompare(right));
  return <section className="og-v32-card og-v33-source-summary" aria-label="来源格式分布">
    <div><h2>来源格式分布</h2><p>已加载扫描中 {observed}/{scan.resources.length} 项关联可识别格式。同一资源可来自多个格式。</p></div>
    {items.length > 0 ? <dl>{items.map(([format, count]) => <div key={format} data-source-format={format}>
      <dt>{sourceFormatLabels[format]}</dt><dd>{count}</dd></div>)}</dl> : <p>当前快照未记录可识别的来源格式。</p>}
  </section>;
}
