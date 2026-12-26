import { AiComplianceWorkbench } from "../components/AiComplianceWorkbench";
import { SourceHeadersWorkbench } from "../components/SourceHeadersWorkbench";
import { ContainerComplianceWorkbench } from "../components/ContainerComplianceWorkbench";
import { ScanModeBadge } from "../components/ScanModeNotice";
import { ResourceFormatBadges } from "../components/ResourceFormatBadges";
import { useDebouncedText } from "../hooks/useDebouncedText";
import { filterEcosystems, inventoryWindow, readResourcePage, recordedResourceFormats, ResourcePaginationUnavailable,
  resourcesFromPage, snapshotResourceFilters, type ResourceQuery } from "../services/resourceQuery";
import { constraintScopeNote, familyLabel, isSourceFormat, packageFamily, sourceFormatLabels, type SourceFormat } from "../services/sourceFormats";
import { ResourceInventoryDownload } from "../components/ResourceInventoryDownload";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Resource, Scan } from "../types/domain";
import { resourceTypes, severityLabels } from "../types/domain";
import { resourceCsv } from "../services/model";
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
function licenseText(value?: string | null) {
  return !value || ["NOASSERTION", "NONE", "UNKNOWN"].includes(value) ? "许可待确认" : value;
}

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
  function changeFilter(name: string, value: string) {
    filter("resource_offset", "");
    filter("resource_id", "");
    filter(name, value);
  }
  function chooseRoot(path: string) {
    filter("resource_view", "all");
    changeFilter("root", path);
  }
  const inventoryLink = ["q", "type", "risk", "unknown", "resource_id", "group", "root", "ecosystem", "source_format", "detected_by", "resource_limit", "resource_offset"].some(key => !!query.get(key));
  const aiView = canReadDependencies && view === "ai-compliance";
  const sourceHeadersView = canReadDependencies && view === "source-headers";
  const containerView = canReadDependencies && view === "container-compliance";
  const specializedView = aiView || sourceHeadersView || containerView;
  const dependencyView = canReadDependencies && !specializedView && (view === "dependencies" || (view !== "all" && !inventoryLink));
  const inputQ = Array.from(query.get("q") ?? "").slice(0, 200).join("");
  const keyword = useDebouncedText(inputQ);
  const pageSize = query.get("resource_limit") === "50" ? 50 : 25;
  const fromRoute = Number(query.get("resource_offset") ?? 0);
  const wantedOffset = Number.isSafeInteger(fromRoute) && fromRoute >= 0 && fromRoute <= 100000 ? fromRoute : 0;
  const wantedEco = query.get("ecosystem");
  const ecosystem = filterEcosystems.find(value => value === wantedEco);
  const rawFormat = query.get("source_format");
  const sourceFormat = isSourceFormat(rawFormat) ? rawFormat : undefined;
  const wantedType = query.get("type");
  const hasLocalFilters = Boolean(query.get("risk") || query.get("unknown") === "1" ||
    query.get("detected_by") || selectedRoot === unmappedRoot || (wantedType && wantedType !== "Package") ||
    (wantedEco && !ecosystem) || (rawFormat && !sourceFormat));

  const [attempt, setAttempt] = useState(0);
  const [localOverride, setLocalOverride] = useState(false);
  const [loaded, setLoaded] = useState<{ key: string; rows?: Resource[]; total?: number; error?: string; unavailable?: string }>();
  const useServer = canReadDependencies && !specializedView && !dependencyView && !hasLocalFilters && !localOverride;
  const kind = wantedType === "Package" ? "component" : undefined;
  const options = useMemo<ResourceQuery>(() => ({
    limit: pageSize, offset: wantedOffset, rootPath: selectedRoot || undefined, kind, ecosystem, sourceFormat, q: keyword,
  }), [pageSize, wantedOffset, selectedRoot, kind, ecosystem, sourceFormat, keyword]);
  const requestKey = JSON.stringify([scan.id, scan.finishedAt, options, attempt]);
  useEffect(() => {
    if (!useServer || inputQ !== keyword) return;
    const controller = new AbortController();
    void readResourcePage(scan.id, options, controller.signal).then(response => {
      if (!controller.signal.aborted) setLoaded({ key: requestKey, rows: resourcesFromPage(scan, response), total: response.total_count });
    }).catch(failure => {
      if (controller.signal.aborted) return;
      const message = failure instanceof Error ? failure.message : "无法读取资源分页。";
      setLoaded(failure instanceof ResourcePaginationUnavailable
        ? { key: requestKey, unavailable: message } : { key: requestKey, error: message });
    });
    return () => controller.abort();
  }, [useServer, inputQ, keyword, scan, options, requestKey]);

  const current = loaded?.key === requestKey && inputQ === keyword ? loaded : undefined;
  const local = !useServer || Boolean(current?.unavailable);
  const localRows = local && !specializedView && !dependencyView ? snapshotResourceFilters(scan, new URLSearchParams({
    ...Object.fromEntries(query), q: keyword,
  }), selectedRoot) : [];
  const offset = local ? Math.min(wantedOffset, Math.floor(Math.max(0, localRows.length - 1) / pageSize) * pageSize) : wantedOffset;
  const rows = local ? localRows.slice(offset, offset + pageSize) : current?.rows ?? [];
  const total = local ? localRows.length : current?.total ?? 0;
  const page = inventoryWindow(total, pageSize, offset, rows.length);
  const selectedId = query.get("resource_id");
  const exactResource = rows.find(item => item.id === selectedId);
  const offPageResource = selectedId && !exactResource ? scan.resources.find(item => item.id === selectedId) : undefined;
  const resource = exactResource || offPageResource || rows[0];
  const evidencePaths = useMemo(() => new Map(scan.evidence.map(item => [item.id, item.path])), [scan.evidence]);
  const formats = (item: Resource) => recordedResourceFormats(item, evidencePaths);
  const busy = useServer && !current;
  function switchPage(next: number) {
    filter("resource_id", "");
    filter("resource_offset", next === 0 ? "" : String(next));
  }
  const grouped = canReadDependencies && query.get("group") === "roots";
  const ecosystems = [...new Set(scan.resources.filter(item => item.type === "Package").map(packageFamily))].sort();
  const observedFormats = [...new Set(scan.resources.flatMap(formats))].sort();
  if (sourceFormat && !observedFormats.includes(sourceFormat)) observedFormats.push(sourceFormat);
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
        description={dependencyView ? "按来源核对声明版本、锁定记录和冲突证据。" : "按项目根、包生态和来源文件筛选，选择资源查看许可与证据。"}
        action={
          scan.mode === "api" ? (scan.reportFormats?.includes("resource_inventory") ? <ResourceInventoryDownload key={scan.id} scanId={scan.id} /> : <span>资源清单尚未发布</span>) : <DownloadControl
            onDownload={() =>
              download(
                scan.id + "-filtered-resources.csv",
                resourceCsv(scan, localRows),
                "text/csv;charset=utf-8",
                notify,
              )
            }
          >
            <span className="og-resource-export-label">导出筛选结果 <small>CSV（{localRows.length}）</small></span>
          </DownloadControl>
        }
      />
      <ScanModeBadge mode={scan.scanMode} />
      {canReadDependencies && !specializedView && <RootCoverageMap scan={scan} selected={selectedRoot} onSelect={chooseRoot} />}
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
        <button type="button" aria-pressed={!dependencyView && !specializedView} onClick={() => filter("resource_view", "all")}>全部资源</button>
        <button type="button" aria-pressed={aiView} onClick={() => filter("resource_view", "ai-compliance")}>AI 资产合规</button>
        <button type="button" aria-pressed={sourceHeadersView} onClick={() => filter("resource_view", "source-headers")}>源码文件头</button>
        <button type="button" aria-pressed={containerView} onClick={() => filter("resource_view", "container-compliance")}>容器合规</button>
      </nav>}
      {aiView ? <AiComplianceWorkbench key={scan.id} scan={scan} openResource={id => {
        filter("resource_view", "all");
        selectResource(id);
      }} /> : sourceHeadersView ? <SourceHeadersWorkbench key={scan.id} scan={scan} />
        : containerView ? <ContainerComplianceWorkbench key={scan.id} scan={scan} />
        : dependencyView ? <DependencyEvidencePanel key={scan.id} scan={scan} /> : <>
      <div className="og-filters">
        <label className="og-field og-search-field">
          <span>搜索资源</span>
          <span className="og-search-control"><SearchGlyph /><input
            ref={searchInput}
            type="search"
            value={query.get("q") ?? ""}
            onChange={(e) => changeFilter("q", e.target.value)}
            maxLength={200}
            placeholder="名称、版本、PURL 或证据路径"
          /><kbd>⌘K</kbd></span>
        </label>
        <label className="og-field">
          类型
          <select
            aria-label="类型"
            value={query.get("type") ?? ""}
            onChange={(e) => changeFilter("type", e.target.value)}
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
            onChange={(e) => changeFilter("risk", e.target.value)}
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
            onChange={(e) => changeFilter("unknown", e.target.checked ? "1" : "")}
          >
          仅许可待确认
        </Checkbox>
      </div>
      {canReadDependencies && <div className="og-resource-group-controls">
        <Checkbox checked={grouped} onChange={event => filter("group", event.target.checked ? "roots" : "")}>
          按权威根目录分组
        </Checkbox>
        <label className="og-field">包生态<select value={query.get("ecosystem") ?? ""} onChange={event => changeFilter("ecosystem", event.target.value)}>
          <option value="">全部生态</option>
          {ecosystems.map(item => <option key={item} value={item}>{familyLabel(item, observedFormats)}</option>)}
        </select></label>
        <label className="og-field">来源格式<select value={sourceFormat ?? ""} onChange={event => changeFilter("source_format", event.target.value)}>
          <option value="">全部格式</option>
          {observedFormats.filter(isSourceFormat).map(key => <option key={key} value={key}>{sourceFormatLabels[key]}</option>)}
        </select></label>
        <label className="og-field">证据发现方式<select value={query.get("detected_by") ?? ""} onChange={event => changeFilter("detected_by", event.target.value)}>
          <option value="">全部发现方式</option>
          {sources.map(source => <option key={source} value={source}>{source}</option>)}
          {scan.resources.some(item => !item.detectedBy?.length) && <option value="__missing__">发现方式未记录</option>}
        </select></label>
      </div>}
      <div className="og-v33-inventory-toolbar" aria-label="资源分页">
        <label className="og-field">每页资源数<select value={pageSize} onChange={event => changeFilter("resource_limit", event.target.value)}>
          <option value="25">25</option><option value="50">50</option>
        </select></label>
        <p role="status">{busy ? "正在读取资源分页…" : current?.error && !local ? "当前分页读取失败"
          : <>当前显示 {page.first}–{page.last} / 总匹配 {total} 项 <small>{local ? " · 按已加载快照分页" : " · 服务端分页"}</small></>}</p>
        <div className="og-actions">
          <button type="button" disabled={busy || page.previous === null} onClick={() => page.previous !== null && switchPage(page.previous)}>资源上一页</button>
          <button type="button" disabled={busy || page.next === null} onClick={() => page.next !== null && switchPage(page.next)}>资源下一页</button>
        </div>
      </div>
      {current?.unavailable && <p className="og-v32-note">{current.unavailable}</p>}
      {hasLocalFilters && canReadDependencies && <p className="og-v33-client-label">此筛选按已加载快照计算。根范围仅以记录的唯一归属计算。</p>}
      {current?.error && !local && <div className="og-v32-note" role="alert">
        <p>{current.error}</p><div className="og-actions">
          <button type="button" onClick={() => setAttempt(value => value + 1)}>重试资源分页</button>
          <button type="button" onClick={() => { switchPage(0); setLocalOverride(true); }}>用当前快照分页</button>
        </div>
      </div>}
      {localOverride && <button type="button" onClick={() => { switchPage(0); setLocalOverride(false); setAttempt(value => value + 1); }}>
        恢复服务端分页
      </button>}
      {!grouped && aiRows.length > 0 && <Panel
        title={`模型与数据集资源卡片 · ${aiRows.length}`}
        caption="Resource、Profile 与 Evidence 分层展示；Profile 缺失不会由名称、Logo、provider 或 source URL 补造。"
      >
        <div className="og-ai-resource-grid">
          {aiRows.map(item => (
            <div key={item.id} className="og-v33-ai-resource">
              <AIResourceCard scan={scan} resource={item} onEvidence={() => selectResource(item.id)} />
              <ResourceFormatBadges formats={formats(item)} verified={item.sourceFormats !== undefined} />
            </div>
          ))}
        </div>
      </Panel>}
      <div className="og-v3-resource-grid"><Panel
        title={grouped ? "按权威根目录分组" : "其他资源 · " + sections.reduce((total, section) => total + section.rows.length, 0) + " / " + scan.resources.length}
        caption={grouped ? "目录来自扫描响应的权威归属映射。"
          : scan.mode === "api" ? "筛选仅影响当前页面，下载包含完整资源清单" : "全量任务快照 · CSV 仅包含当前筛选结果"}
      >
        {busy || (current?.error && !local) ? null : !sections.length ? (
          <Empty title={grouped ? "没有符合条件的资源" : "没有符合条件的其他资源"} detail="尝试调整搜索和筛选条件。" />
        ) : (
          <div className="og-resource-list">
            {sections.map(section => <ResourceSection key={section.key} label={section.label} rows={section.rows} scan={scan} formats={formats} select={selectResource} selected={resource?.id}/>)}
          </div>
        )}
      </Panel>
      {resource && !busy && !(current?.error && !local) && (
        <aside className="og-v3-inspector" aria-label="资源证据速览"><header><h2>{resource.name} @ {resource.version??'版本未获取'} 证据速览</h2><button type="button" onClick={()=>void copyText(resource.id,notify)}>复制 资源 ID</button></header><div className="og-v3-inspector-body"><div className="og-v3-kv-grid"><div><small>Package URL</small><strong>{resource.origin?.startsWith("pkg:") ? resource.origin : "未提供独立 PURL"}</strong></div><div><small>精确定位位置</small><strong>{(()=>{const e=scan.evidence.find(e=>resource.evidenceIds.includes(e.id));return e?`${e.path??e.label}${e.startLine?': L'+e.startLine:''}`:'未提供';})()}</strong></div><div><small>扫描观测许可</small><strong>{licenseText(resource.license)} · {factVerificationLabels[resource.licenseVerification??'unknown']}</strong></div><div><small>关联原始线索</small><strong>{resource.evidenceIds.length} 条引用</strong></div></div>
          {offPageResource && <p className="og-v33-client-label">已打开指定资源证据。此资源不在当前列表页。</p>}
          <ResourceFormatBadges formats={formats(resource)} verified={resource.sourceFormats !== undefined} />
          {formats(resource).includes("constraints-txt") && <p className="og-v32-note">{constraintScopeNote}</p>}
          <EvidenceReader key={resource.id} scan={scan} ids={resource.evidenceIds} />
          <p className="og-v3-boundary">这里展示清单记录的许可声明。请打开对应版本的许可原文，核对适用范围与待确认项。</p>
          <details><summary>完整资源身份与来源</summary>
          <dl className="og-meta">
            <dt>资源 ID</dt>
            <dd className="og-wrap-id">{resource.id}</dd>
            <dt>类型</dt>
            <dd>{resource.type === "Model" ? "模型" : resource.type === "Dataset" ? "数据集" : resource.type}</dd>
            {packageFamily(resource) !== "unknown" && <>
              <dt>生态</dt>
              <dd>{familyLabel(packageFamily(resource), formats(resource))}</dd>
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

function ResourceSection({ label, rows, scan, formats, select, selected }: {
  label: string; rows: Resource[]; scan: Scan; formats: (item: Resource) => SourceFormat[];
  select: (id: string) => void; selected?: string;
}) {
  const [open, setOpen] = useState(true);
  return <section className="og-resource-section">
    <button className="og-risk-preview" aria-expanded={open} onClick={() => setOpen(value => !value)}>
      <div><strong>{label}</strong><small>本页 {rows.length} 项资源</small></div><span>{open ? "收起" : "展开"}</span>
    </button>
    {open && <>
      <div className="og-resource-head"><span>名称 / 版本</span><span>观测许可</span><span>来源</span><span>线索</span></div>
      {rows.map(resource => <button key={resource.id} type="button"
        className={"og-resource-row" + (selected === resource.id ? " is-selected" : "")}
        aria-pressed={selected === resource.id} data-resource-id={resource.id} onClick={() => select(resource.id)}>
        <span><strong>{resource.name}</strong><small>{resource.version ?? "版本未获取"}</small>
          {resource.type === "Package" && packageFamily(resource) !== "unknown" &&
            <span className="og-package-family" data-package-family={packageFamily(resource)}>
              {familyLabel(packageFamily(resource), formats(resource))}
            </span>}
        </span>
        <span>{licenseText(resource.license)}<small>{factVerificationLabels[resource.licenseVerification ?? "unknown"]}</small></span>
        <span title={resource.origin ?? ""}><span className="og-resource-coordinate">{resource.origin ?? "来源未获取"}</span>
          <ResourceFormatBadges formats={formats(resource)} verified={resource.sourceFormats !== undefined} />
        </span>
        <span>{scan.risks.filter(risk => risk.resourceId === resource.id).length} 条线索 →</span>
      </button>)}
    </>}
  </section>;
}
