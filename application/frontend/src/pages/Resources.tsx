import { ResourceInventoryDownload } from "../components/ResourceInventoryDownload";
import { useEffect, useRef, useState } from "react";
import type { Scan } from "../types/domain";
import { resourceTypes, severityLabels } from "../types/domain";
import { filterResources, resourceCsv } from "../services/model";
import { groupObservedRoots, resourceRoot, unmappedRoot } from "../services/projectCoverage";
import { RootCoverageMap, unknownRootLabel } from "../components/ProjectRootCoverage";
import {
  Header,
  Panel,
  Empty,
  SeverityBadge,
  download,
  copyText,
  DownloadControl,
  Checkbox,
  SearchGlyph,
  useNotice,
} from "../components/ui";
import { EvidenceReader } from "../components/EvidenceReader";
import { DependencyEvidencePanel } from "../components/DependencyEvidencePanel";
import { AIResourceCard } from "../components/AIResourceCard";
import { factVerificationLabels } from "../types/domain";
import { isMonorepoLimit, presentDiagnostic } from "../services/assessmentPresentation";
import "./Resources.css";
export function Resources({
  scan,
  query,
  filter,
  openRisk,
}: {
  scan: Scan;
  query: URLSearchParams;
  filter: (k: string, v: string) => void;
  openRisk: (id: string, resourceId: string) => void;
}) {
  const notify = useNotice();
  const selectResource = (id: string) => filter("resource_id", id);
  const searchInput = useRef<HTMLInputElement>(null);
  useEffect(()=>{const focus=(e:KeyboardEvent)=>{if(searchInput.current&&(e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();searchInput.current.focus();}};window.addEventListener('keydown',focus);return()=>window.removeEventListener('keydown',focus);},[]);
  const canReadDependencies = scan.mode === "api" && (scan.status === "completed" || scan.status === "partial");
  const view = query.get("resource_view");
  const requestedRoot = query.get("root") ?? "";
  const selectedRoot = requestedRoot === unmappedRoot || scan.projectRoots?.some(root => root.root_path === requestedRoot)
    ? requestedRoot : "";
  function chooseRoot(path: string) {
    filter("resource_view", "all");
    filter("root", path);
  }
  const inventoryLink = ["q", "type", "risk", "unknown", "resource_id", "group", "ecosystem", "detected_by"].some(key => !!query.get(key));
  const dependencyView = canReadDependencies && (view === "dependencies" || (view !== "all" && !inventoryLink));
  const inventory = filterResources(scan, query);
  const rows = selectedRoot ? inventory.filter(item =>
    (resourceRoot(scan.resourceRootMap, item.id) ?? unmappedRoot) === selectedRoot) : inventory;
  const resource = rows.find(item => item.id === query.get("resource_id")) ?? rows[0];
  const grouped = canReadDependencies && query.get("group") === "roots";
  const ecosystems = [...new Set(scan.resources.map(item => item.ecosystem || "unknown"))].sort();
  const sources = [...new Set(scan.resources.flatMap(item => item.detectedBy ?? []))].sort();
  const limits = scan.diagnostics?.filter(item => isMonorepoLimit(item.code)) ?? [];
  const aiRows = rows.filter(item => item.type === "Model" || item.type === "Dataset");
  const sections = grouped
    ? groupObservedRoots(rows, scan.resourceRootMap).map(({ directory, rows }) => ({
        key: directory ?? "__missing__", label: directory === null ? unknownRootLabel : directory === "." ? "扫描根目录（.）" : directory, rows,
      }))
    : resourceTypes.filter(type => type !== "Model" && type !== "Dataset")
        .map(type => ({ key: type, label: resourceSectionLabels[type], rows: rows.filter(item => item.type === type) }))
        .filter(section => section.rows.length);
  return (
    <div className="og-v3-resources">
      <Header
        title="第三方资源清单"
        eyebrow={"INVENTORY / " + scan.id}
        description={dependencyView ? "查看本次扫描记录的依赖、证据来源与版本冲突。" : "模型、数据集与其他第三方资源均只展示扫描事实；未知保持未知，Finding 只是待核查线索。"}
        action={
          scan.mode === "api" ? (scan.reportFormats?.includes("resource_inventory") ? <ResourceInventoryDownload key={scan.id} scanId={scan.id} /> : <span>资源清单尚未发布</span>) : <DownloadControl
            onDownload={() =>
              download(
                scan.id + "-filtered-resources.csv",
                resourceCsv(scan, rows),
                "text/csv;charset=utf-8",
                notify,
              )
            }
          >
            <span className="og-resource-export-label">导出筛选结果 <small>CSV（{rows.length}）</small></span>
          </DownloadControl>
        }
      />
      {canReadDependencies && <RootCoverageMap scan={scan} selected={selectedRoot} onSelect={chooseRoot} />}
      {limits.length > 0 && <section className="og-resource-coverage" aria-label="多根扫描覆盖">
        <strong>{scan.status === "partial" ? "扫描部分完成" : "扫描覆盖限制"}</strong>
        <ul>{limits.map((diagnostic, index) => {
          const shown = presentDiagnostic(diagnostic);
          return <li key={index}><strong>{shown.title}</strong><p>{shown.detail}</p><p>{diagnostic.message}</p>
            {diagnostic.evidence_ids?.length ? <EvidenceReader scan={scan} ids={diagnostic.evidence_ids} /> : null}
          </li>;
        })}</ul>
      </section>}
      {canReadDependencies && <nav className="og-tabs" aria-label="资源视图">
        <button type="button" aria-pressed={dependencyView} onClick={() => filter("resource_view", "dependencies")}>依赖证据</button>
        <button type="button" aria-pressed={!dependencyView} onClick={() => filter("resource_view", "all")}>全部资源</button>
      </nav>}
      {dependencyView ? <DependencyEvidencePanel key={scan.id} scan={scan} /> : <>
      <div className="og-filters">
        <label className="og-field og-search-field">
          <span>搜索资源</span>
          <span className="og-search-control"><SearchGlyph /><input
            ref={searchInput}
            type="search"
            value={query.get("q") ?? ""}
            onChange={(e) => filter("q", e.target.value)}
            placeholder="名称、版本、来源…"
          /><kbd>⌘K</kbd></span>
        </label>
        <label className="og-field">
          类型
          <select
            aria-label="类型"
            value={query.get("type") ?? ""}
            onChange={(e) => filter("type", e.target.value)}
          >
            <option value="">全部类型</option>
            {resourceTypes.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </label>
        <label className="og-field">
          风险筛选
          <select
            aria-label="风险筛选"
            value={query.get("risk") ?? ""}
            onChange={(e) => filter("risk", e.target.value)}
          >
            <option value="">全部资源</option>
            <option value="any">有关联风险</option>
            {Object.entries(severityLabels).map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
        </label>
        <Checkbox
            checked={query.get("unknown") === "1"}
            onChange={(e) => filter("unknown", e.target.checked ? "1" : "")}
          >
          仅许可待确认
        </Checkbox>
      </div>
      {canReadDependencies && <div className="og-resource-group-controls">
        <Checkbox checked={grouped} onChange={event => filter("group", event.target.checked ? "roots" : "")}>
          按权威根目录分组
        </Checkbox>
        <label className="og-field">包生态<select value={query.get("ecosystem") ?? ""} onChange={event => filter("ecosystem", event.target.value)}>
          <option value="">全部生态</option>
          {ecosystems.map(item => <option key={item} value={item}>{item === "unknown" ? "生态未记录" : item}</option>)}
        </select></label>
        <label className="og-field">证据发现方式<select value={query.get("detected_by") ?? ""} onChange={event => filter("detected_by", event.target.value)}>
          <option value="">全部发现方式</option>
          {sources.map(source => <option key={source} value={source}>{source}</option>)}
          {scan.resources.some(item => !item.detectedBy?.length) && <option value="__missing__">发现方式未记录</option>}
        </select></label>
      </div>}
      <p className="og-list-context">当前筛选显示 {rows.length} / {scan.resources.length} 项资源<span>筛选不改变扫描事实与许可核验状态</span></p>
      {!grouped && aiRows.length > 0 && <Panel
        title={`模型与数据集资源卡片 · ${aiRows.length}`}
        caption="Resource、Profile 与 Evidence 分层展示；Profile 缺失不会由名称、Logo、provider 或 source URL 补造。"
      >
        <div className="og-ai-resource-grid">
          {aiRows.map(item => (
            <AIResourceCard key={item.id} scan={scan} resource={item} onEvidence={() => selectResource(item.id)} />
          ))}
        </div>
      </Panel>}
      <div className="og-v3-resource-grid"><Panel
        title={grouped ? "按权威根目录分组" : "其他资源 · " + sections.reduce((total, section) => total + section.rows.length, 0) + " / " + scan.resources.length}
        caption={grouped ? "目录来自扫描响应的权威归属映射。"
          : scan.mode === "api" ? "筛选仅影响当前页面，下载包含完整资源清单" : "全量任务快照 · CSV 仅包含当前筛选结果"}
      >
        {!sections.length ? (
          <Empty title={grouped ? "没有符合条件的资源" : "没有符合条件的其他资源"} detail="尝试调整搜索和筛选条件。" />
        ) : (
          <div className="og-resource-list">
            {sections.map(section => <ResourceSection key={section.key} label={section.label} rows={section.rows} scan={scan} select={selectResource} selected={resource?.id}/>)}
          </div>
        )}
      </Panel>
      {resource && (
        <aside className="og-v3-inspector" aria-label="资源证据速览"><header><h2>{resource.name} @ {resource.version??'版本未获取'} 证据速览</h2><button type="button" onClick={()=>void copyText(resource.id,notify)}>复制 资源 ID</button></header><div className="og-v3-inspector-body"><div className="og-v3-kv-grid"><div><small>Package URL</small><strong>{'未提供独立 PURL'}</strong></div><div><small>精确定位位置</small><strong>{(()=>{const e=scan.evidence.find(e=>resource.evidenceIds.includes(e.id));return e?`${e.path??e.label}${e.startLine?': L'+e.startLine:''}`:'未提供';})()}</strong></div><div><small>扫描观测许可</small><strong>{resource.license??'未知'} · {factVerificationLabels[resource.licenseVerification??'unknown']}</strong></div><div><small>关联原始线索</small><strong>{resource.evidenceIds.length} 条引用</strong></div></div>
          <EvidenceReader key={resource.id} scan={scan} ids={resource.evidenceIds} />
          <p className="og-v3-boundary">核验边界：清单中的许可声明不代表完整原文或授权证明，未知与待核验状态保持不变。</p>
          <details><summary>完整资源身份与来源</summary>
          <dl className="og-meta">
            <dt>资源 ID</dt>
            <dd className="og-wrap-id">{resource.id}</dd>
            <dt>类型</dt>
            <dd>{resource.type === "Model" ? "模型" : resource.type === "Dataset" ? "数据集" : resource.type}</dd>
            {resource.ecosystem && resource.ecosystem !== "unknown" && <>
              <dt>生态</dt>
              <dd>{resource.ecosystem}</dd>
            </>}
            <dt>权威根目录</dt>
            <dd><code>{resourceRoot(scan.resourceRootMap, resource.id) ?? unknownRootLabel}</code></dd>
            <dt>发现方式</dt>
            <dd>{resource.detectedBy?.join("、") || "未记录"}</dd>
            <dt>provider</dt>
            <dd>{resource.provider ?? "未获取"}</dd>
            <dt>版本</dt>
            <dd>{resource.version ?? "未获取"}</dd>
            <dt>来源</dt>
            <dd>{resource.origin ?? "未获取"}</dd>
            <dt>扫描观测许可</dt>
            <dd>
              {resource.license ?? "未获取"} · {factVerificationLabels[resource.licenseVerification ?? "unknown"]}
            </dd>
            <dt>授权状态</dt>
            <dd>{factVerificationLabels[resource.authorizationStatus ?? "unknown"]}</dd>
          </dl></details>
          <h3>相关待核查线索</h3>
          {scan.risks
            .filter((r) => r.resourceId === resource.id)
            .map((r) => (
              <button
                className="og-risk-preview"
                key={r.id}
                type="button"
                onClick={() => openRisk(r.id, resource.id)}
              >
                <SeverityBadge value={r.severity} />
                <strong>{r.title}</strong>
              </button>
            ))}
          </div></aside>
      )}</div>
      </>}
    </div>
  );
}
const resourceSectionLabels: Record<string, string> = { Package: "代码组件", Model: "模型", Dataset: "数据集", API: "接口", Service: "服务", Asset: "素材" };

function ResourceSection({ label, rows, scan, select, selected }: { label: string; rows: Scan["resources"]; scan: Scan; select: (id: string) => void; selected?:string }) {
  const [open, setOpen] = useState(true), [page, setPage] = useState(0);
  const key=rows.map(r=>r.id).join('|');
  useEffect(()=>setPage(0),[key]);
  const current=Math.min(page,Math.max(0,Math.ceil(rows.length/10)-1)),visible=rows.slice(current*10,current*10+10);
  return <section className="og-resource-section"><button className="og-risk-preview" aria-expanded={open} onClick={() => setOpen(v => !v)}><div><strong>{label}</strong><small>{rows.length} 项资源</small></div><span>{open ? "收起" : "展开"}</span></button>{open && <><div className="og-resource-head"><span>名称 / 版本</span><span>观测许可</span><span>来源</span><span>线索</span></div>{visible.map(r => <button className={'og-resource-row'+(selected===r.id?' is-selected':'')} aria-pressed={selected===r.id} key={r.id} onClick={() => select(r.id)}><div><strong>{r.name}</strong><small>{r.version ?? "版本未获取"}</small></div><span>{r.license ?? "许可未获取"}<small>{factVerificationLabels[r.licenseVerification ?? "unknown"]}</small></span><span title={r.origin??''}>{r.origin ?? "来源未获取"}<small>{scan.evidence.filter(e => r.evidenceIds.includes(e.id)).map(e => e.path ?? e.url ?? e.label).join("；") || "证据不足"}</small></span><span>{scan.risks.filter(x => x.resourceId === r.id).length} →</span></button>)}<footer className="og-v3-panel-foot"><span>显示第 {current*10+1}–{current*10+visible.length} 项，共 {rows.length} 项</span><div className="og-actions"><button disabled={current===0} onClick={()=>setPage(current-1)}>上一页</button><button disabled={(current+1)*10>=rows.length} onClick={()=>setPage(current+1)}>下一页 →</button></div></footer></>}</section>;
}
