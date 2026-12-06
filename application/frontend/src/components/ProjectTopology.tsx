import { useState, type Ref } from "react";
import type { Scan } from "../types/domain";
import type { ResourceGraphView } from "../types/p1Graph";
import { clipSvgLabel, topologyRows } from "../services/topology";

const pageSize = 12;
const laneX = [18, 338, 666];
const rowY = (index: number) => 54 + index * 64;
const frame = { stroke: "#b9cec1", fill: "#fbfdfb" };
const nodeText = "#18342a";
const mutedText = "#50665d";

export function ProjectTopology({ scan, view, svgRef, onFocus }: {
  scan: Scan; view: ResourceGraphView; svgRef: Ref<SVGSVGElement>; onFocus: (id: string) => void;
}) {
  const [ecosystem, setEcosystem] = useState("");
  const [findingsOnly, setFindingsOnly] = useState(false);
  const [page, setPage] = useState(0);
  const rows = topologyRows(scan, view, ecosystem, findingsOnly);
  const visible = rows.slice(page * pageSize, page * pageSize + pageSize);
  const knownRoots = scan.projectRoots ?? [];
  const roots = knownRoots.map(root => ({
    path: root.root_path, label: root.root_path, note: root.status + " · " + root.resource_count + " 个资源",
  }));
  const groups = scan.resources.some(resource => !Object.hasOwn(scan.resourceRootMap ?? {}, resource.id))
    ? [...roots, { path: null, label: "未记录权威根归属", note: "保留已发现资源" }] : roots;
  const height = rowY(Math.max(groups.length, visible.length, 1)) + 4;
  function connector(fromX: number, fromY: number, toX: number, toY: number, style: "dashed" | "solid") {
    const middle = (fromX + toX) / 2;
    return <path d={"M " + fromX + " " + fromY + " C " + middle + " " + fromY + ", " + middle + " " + toY + ", " + toX + " " + toY}
      fill="none" stroke="#63927a" strokeWidth={1.4} strokeDasharray={style === "dashed" ? "5 4" : undefined} />;
  }

  return <section className="og-v32-card" aria-labelledby="topology-title">
    <h2 id="topology-title">全局项目冲突与覆盖拓扑图</h2>
    <p>使用权威根归属和保存的图谱关系。实线连接记录根，虚线汇总扫描观测、发现及义务。</p>
    {scan.projectRootInventoryComplete !== true && <p className="og-v32-note">历史或未完整记录覆盖目录清单。</p>}
    <div className="og-v32-fields">
      <label className="og-field">图谱生态<select value={ecosystem} onChange={event => { setEcosystem(event.target.value); setPage(0); }}>
        <option value="">全部生态</option>
        {["npm", "pypi", "golang", "cargo", "maven", "unknown"].map(eco =>
          <option key={eco} value={eco}>{eco === "unknown" ? "生态未记录" : eco}</option>)}
      </select></label>
      <label className="og-v32-checkbox"><input type="checkbox" checked={findingsOnly}
        onChange={event => { setFindingsOnly(event.target.checked); setPage(0); }} />仅看含风险组件</label>
    </div>
    <p role="status">显示 {visible.length} 个代表资源，筛选匹配 {rows.length} 个。点击节点下钻。</p>
    <div className="og-v32-map-scroll" tabIndex={0} aria-label="全局拓扑画布">
      <svg ref={svgRef} viewBox={"0 0 988 " + height} className="og-v32-topology" aria-label="按根、资源和证据分列" role="group" fontFamily="system-ui, sans-serif">
        <title>{scan.project} · 全局根覆盖拓扑</title>
        <rect width="988" height={height} rx="8" fill="#f2f7f2" />
        {["项目根覆盖", "组件与生态", "许可观测、冲突与义务"].map((name, index) =>
          <text key={name} x={laneX[index]} y="30" fill={nodeText} fontSize="15" fontWeight="700">{name}</text>)}
        {visible.map((row, index) => {
          const rootIndex = groups.findIndex(group => group.path === row.root);
          const y = rowY(index) + 25;
          return <g key={row.nodeId} aria-hidden="true">
            {rootIndex !== -1 && connector(laneX[0] + 200, rowY(rootIndex) + 25, laneX[1], y, "solid")}
            {(row.licenses.length > 0 || row.findings > 0 || row.obligations > 0) && connector(laneX[1] + 216, y, laneX[2], y, "dashed")}
          </g>;
        })}
        {groups.map((group, index) => <g key={group.path ?? "/unmapped"} transform={"translate(" + laneX[0] + "," + rowY(index) + ")"}>
          <rect width="200" height="50" rx="6" {...frame} />
          <text x="11" y="20" fill={nodeText} fontSize="14" fontWeight="700">{clipSvgLabel(group.label, 23)}</text>
          <text x="11" y="39" fill={mutedText} fontSize="12">{group.note}</text><title>{group.label}</title>
        </g>)}
        {visible.map((row, index) => <g key={row.nodeId}>
          <g className="og-v32-svg-node" transform={"translate(" + laneX[1] + "," + rowY(index) + ")"}
            role="button" tabIndex={0} aria-label={"查看组件 " + row.name} onClick={() => onFocus(row.nodeId)}
            onKeyDown={event => {
              if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onFocus(row.nodeId); }
            }}>
            <rect width="216" height="50" rx="6" {...frame} />
            <text x="11" y="20" fill={nodeText} fontSize="14" fontWeight="700">{clipSvgLabel(row.name, 25)}</text>
            <text x="11" y="39" fill={mutedText} fontSize="12">{row.ecosystem} · {row.findings} 项发现</text>
            <title>{row.name}</title>
          </g>
          <g transform={"translate(" + laneX[2] + "," + rowY(index) + ")"}>
            <rect width="300" height="50" rx="6" {...frame} />
            <text x="11" y="20" fill={nodeText} fontSize="14">{clipSvgLabel(row.licenses.join(" / ") || "许可观测未记录", 34)}</text>
            <text x="11" y="39" fill={row.findings > 0 ? "#97303b" : mutedText}
              fontSize="12">已关联 {row.findings} 项发现、{row.obligations} 项义务</text>
            <title>{row.licenses.join(" / ") || "许可观测未记录"}</title>
          </g>
        </g>)}
      </svg>
    </div>
    {!rows.length && <p>当前筛选没有可下钻资源。请检查生态、覆盖和风险筛选。</p>}
    {rows.length > pageSize && <nav className="og-actions" aria-label="拓扑资源分页">
      <button type="button" disabled={page === 0} onClick={() => setPage(value => value - 1)}>上一组资源</button>
      <span>{page + 1} / {Math.ceil(rows.length / pageSize)}</span>
      <button type="button" disabled={(page + 1) * pageSize >= rows.length} onClick={() => setPage(value => value + 1)}>下一组资源</button>
    </nav>}
  </section>;
}
