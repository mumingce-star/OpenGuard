import type { Scan } from "../types/domain";
import type { ResourceGraphView } from "../types/p1Graph";
import { resourceRoot } from "./projectCoverage";

export function topologyRows(scan: Scan, view: ResourceGraphView, ecosystem: string, findingsOnly: boolean) {
  const resources = new Map(scan.resources.map(item => [item.id, item]));
  const nodes = new Map(view.nodes.map(item => [item.id, item]));
  const outgoing = new Map<string, string[]>();
  for (const edge of view.edges) {
    const targets = outgoing.get(edge.source) ?? [];
    targets.push(edge.target);
    outgoing.set(edge.source, targets);
  }
  return view.nodes.flatMap(node => {
    if (node.kind !== "component" && node.kind !== "ai_asset") return [];
    const resource = resources.get(node.source_id);
    if (!resource) return [];
    const eco = resource.ecosystem || "unknown";
    if (ecosystem && eco !== ecosystem) return [];
    const related = (outgoing.get(node.id) ?? []).flatMap(id => {
      const fact = nodes.get(id);
      return fact ? [fact] : [];
    });
    const findings = related.filter(item => item.kind === "finding");
    if (findingsOnly && !findings.length) return [];
    const obligations = new Set([...related, ...findings.flatMap(item => (outgoing.get(item.id) ?? [])
      .map(id => nodes.get(id)))].filter(item => item?.kind === "obligation").map(item => item!.id));
    return [{
      nodeId: node.id, name: resource.name, ecosystem: eco, root: resourceRoot(scan.resourceRootMap, resource.id),
      licenses: [...new Set(related.filter(item => item.kind === "license_observation").map(item => item.label))],
      findings: findings.length, obligations: obligations.size,
    }];
  }).sort((left, right) => right.findings - left.findings || left.name.localeCompare(right.name) || left.nodeId.localeCompare(right.nodeId));
}

export function clipSvgLabel(value: string, length: number) {
  const chars = Array.from(value);
  return chars.length > length ? chars.slice(0, length - 1).join("") + "…" : value;
}

export function serializeGraphSvg(svg: SVGSVGElement) {
  const copy = svg.cloneNode(true) as SVGSVGElement;
  copy.setAttributeNS("http://www.w3.org/2000/xmlns/", "xmlns", "http://www.w3.org/2000/svg");
  const viewBox = copy.getAttribute("viewBox")?.split(/[ ,]+/).map(Number);
  if (!viewBox || viewBox.length !== 4 || viewBox.some(value => !Number.isFinite(value))
    || viewBox[2] <= 0 || viewBox[3] <= 0) throw new Error("当前图谱尺寸无效。");
  copy.setAttribute("width", String(viewBox[2]));
  copy.setAttribute("height", String(viewBox[3]));
  return new XMLSerializer().serializeToString(copy);
}
