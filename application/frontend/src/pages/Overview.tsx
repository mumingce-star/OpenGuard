import { ScanModeBadge, SingleRootManifestNotice } from "../components/ScanModeNotice";
import { OverviewDistributions, SourceFormatOverview } from "../components/WorkbenchCharts";
import { useEffect, useState, type ReactNode } from "react";
import type { Scan } from "../types/domain";
import { resourceTypes, handlingLabels } from "../types/domain";
import { summarize, severityOrder } from "../services/model";
import { Panel, SeverityBadge, Empty, GlassArrowButton } from "../components/ui";
import { OverviewDecision } from "../components/DecisionBrief";
import { p2WorkbenchEnabled } from "../services/p2";
import { AutomaticOverview } from "../components/AutomaticProjectAssessment";
import { readAiCompliance } from "../services/aiCompliance";
import { readContainerCompliance, readSourceHeaders } from "../services/sourceContainerCompliance";
import { AiSummaryFacts } from "../components/AiComplianceDetails";
import { readPolicyEvaluation } from "../services/policyGovernance";
import { readLicenseCompatibility, targetSourceLabels } from "../services/licenseCompatibility";
import { canExportSarif } from "../services/sarifExport";
import { SarifControls } from "../components/SarifInspectorDrawer";
import { canExportSbom, sbomDownloadUrl } from "../services/sbomExport";

const severityColors = {
  critical: "var(--og-severity-critical, #fa7188)", high: "var(--og-severity-high, #ff974d)", medium: "var(--og-severity-medium, #f6c65c)",
  low: "var(--og-severity-low, #6eaeff)", info: "var(--og-severity-info, #9eafc8)",
};
const resourceColors = ["var(--og-resource-1, #88d3c5)", "var(--og-resource-2, #70b9c7)", "var(--og-resource-3, #89abc9)", "var(--og-resource-4, #a7bdc6)", "var(--og-resource-5, #9cc1b3)", "var(--og-resource-6, #c4c8b1)"];

const severityTitles = { critical: "严重风险", high: "高风险", medium: "中风险", low: "低风险", info: "信息提示" };


const usageLabels = {
  commercial: "商业使用", distributed: "对外分发", modified: "已修改", network_service: "网络服务",
} as const;

function SummaryRead<T>({ scanId, read, title, children }: {
  scanId: string;
  read: (id: string, signal: AbortSignal) => Promise<T>;
  title: string;
  children: (value: T) => ReactNode;
}) {
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{ value?: T; error?: string }>({});
  useEffect(() => {
    const controller = new AbortController();
    read(scanId, controller.signal).then(
      value => { if (!controller.signal.aborted) setState({ value }); },
      error => { if (!controller.signal.aborted) setState({ error: error instanceof Error ? error.message : "读取失败。" }); },
    );
    return () => controller.abort();
  }, [scanId, read, attempt]);

  return <div className="og-overview-summary-item">
    <h3>{title}</h3>
    {state.value !== undefined ? children(state.value) : state.error ? <>
      <p role="alert">{state.error}</p>
      <button type="button" onClick={() => { setState({}); setAttempt(count => count + 1); }}>重试读取{title}</button>
    </> : <p role="status">正在读取{title}…</p>}
  </div>;
}

const readCompatibility = (scanId: string, signal: AbortSignal) => readLicenseCompatibility(scanId, { signal });

export function OverviewScanSummary({ scan, go }: {
  scan: Scan;
  go: (page: string, query?: string) => void;
}) {
  if (!canExportSbom(scan)) return null;
  return <section className="og-overview-scan-summary" aria-label="合规摘要与导出">
    <SummaryRead key={scan.id + ":policy"} scanId={scan.id} read={readPolicyEvaluation} title="策略判定">
      {value => <>
        <p><strong>{value.overall_decision}</strong>{value.policy_ref ? " · " + value.policy_ref.name + " " + value.policy_ref.version : " · 无活动策略"}</p>
        <p>评估用途：{(Object.keys(usageLabels) as (keyof typeof usageLabels)[]).filter(key => value.usage[key]).map(key => usageLabels[key]).join("、") || "当前评估无适用用途标记"}</p>
        <p>未豁免阻断 {value.counts.BLOCKED} 项，另记录不可豁免项 {value.non_waivable_blocks.length} 项</p>
        {!!value.ai_asset_decisions?.length && <p data-ai-policy-summary>
          AI 资产策略 · 阻断 {value.ai_asset_decisions.filter(row => row.decision === "BLOCKED").length} 项 ·
          待复核 {value.ai_asset_decisions.filter(row => row.decision === "REVIEW_REQUIRED").length} 项
        </p>}
        <button type="button" onClick={() => go("risks", "panel=policy")}>查看策略依据</button>
      </>}
    </SummaryRead>
    <SummaryRead key={scan.id + ":compatibility"} scanId={scan.id} read={readCompatibility} title="许可证兼容性">
      {value => <>
        <p>目标冲突 <strong>{value.summary.target_counts.INCOMPATIBLE}</strong> 项，依赖间冲突 <strong>{value.summary.pairwise_counts.INCOMPATIBLE}</strong> 项</p>
        <p>目标：{value.target.license ?? "待确认"} · {targetSourceLabels[value.target.source]}</p>
        <p>综合状态：{value.summary.overall_status}。声明和计数需结合原文证据核验。</p>
        <button type="button" onClick={() => go("risks", "panel=compatibility")}>查看兼容性依据</button>
      </>}
    </SummaryRead>
    <div className="og-overview-summary-item og-v32-export-card">
      <h3>标准导出与基线对比</h3>
      <a href={sbomDownloadUrl(scan.id, "cyclonedx")} download>下载 CycloneDX 1.5</a>
      <a href={sbomDownloadUrl(scan.id, "spdx")} download>下载 SPDX 2.3</a>
      <button type="button" onClick={() => go("report")}>合规分发归档包 (.zip)</button>
      <button type="button" onClick={() => go("portfolio")}>多项目组合总览</button>
      <button type="button" onClick={() => go("diff")}>与历史扫描对比</button>
      {canExportSarif(scan) && <SarifControls key={scan.id} scanId={scan.id} />}
    </div>
  </section>;
}

const readAiSummary = (scanId: string, signal: AbortSignal) => readAiCompliance(scanId, { limit: 1 }, signal);
const readSourceHeaderSummary = (scanId: string, signal: AbortSignal) => readSourceHeaders(scanId, { limit: 1 }, signal);
const readContainerSummary = (scanId: string, signal: AbortSignal) => readContainerCompliance(scanId, { limit: 1 }, signal);

export function OverviewAiComplianceSummary({ scan, go }: {
  scan: Scan; go: (page: string, query?: string) => void;
}) {
  if (!canExportSbom(scan)) return null;
  return <section className="og-v34-shell og-v34-summary" aria-label="AI 资产合规摘要">
    <SummaryRead key={scan.id} scanId={scan.id} read={readAiSummary} title="AI 资产合规摘要">
      {page => <>
        <AiSummaryFacts summary={page.summary} entries={["total_assets", "license_conflicts", "lineage_mismatches", "undeclared_licenses", "high_risk_assets"]} />
        {page.summary.total_assets === 0 && <p>本次扫描未记录模型或数据集资产。</p>}
        <button type="button" onClick={() => go("resources", "resource_view=ai-compliance")}>查看 AI 资产合规</button>
      </>}
    </SummaryRead>
  </section>;
}

export function OverviewSourceContainerSummary({ scan, go }: {
  scan: Scan; go: (page: string, query?: string) => void;
}) {
  if (!canExportSbom(scan)) return null;
  return <section className="og-v34-shell og-v34-summary og-v34-license-layout" aria-label="源码文件头与容器合规摘要">
    <SummaryRead key={scan.id + ":source-headers"} scanId={scan.id} read={readSourceHeaderSummary} title="源码文件头摘要">
      {page => <>
        <dl className="og-v34-counts">
          <div><dt>源码文件</dt><dd>{page.summary.total_source_files}</dd></div>
          <div><dt>SPDX 覆盖率</dt><dd>{Math.round(page.summary.spdx_coverage_ratio * 100)}%</dd></div>
          <div data-v35-count="conflict_files"><dt>文件内冲突</dt><dd>{page.summary.conflict_files}</dd></div>
          <div data-v35-count="root_conflict_files"><dt>根许可冲突</dt><dd>{page.summary.root_conflict_files}</dd></div>
        </dl>
        {page.summary.total_source_files === 0 && <p>本次扫描未记录受支持扩展名的源码文件。</p>}
        <button type="button" onClick={() => go("resources", "resource_view=source-headers")}>查看源码文件头</button>
      </>}
    </SummaryRead>
    <SummaryRead key={scan.id + ":container"} scanId={scan.id} read={readContainerSummary} title="容器合规摘要">
      {page => <>
        <dl className="og-v34-counts">
          <div><dt>容器清单</dt><dd>{page.summary.total_manifests}</dd></div>
          <div><dt>外部镜像</dt><dd>{page.summary.external_image_count}</dd></div>
          <div data-v35-count="unpinned_image_count"><dt>未固定摘要</dt><dd>{page.summary.unpinned_image_count}</dd></div>
          <div><dt>动态来源缺口</dt><dd>{page.summary.dynamic_gap_count}</dd></div>
        </dl>
        {page.summary.total_manifests === 0 && <p>本次扫描未发现 Dockerfile 或 Docker Compose 清单。</p>}
        <button type="button" onClick={() => go("resources", "resource_view=container-compliance")}>查看容器合规</button>
      </>}
    </SummaryRead>
  </section>;
}

export function Overview({
  scan,
  go,
}: {
  scan: Scan;
  go: (page: string, query?: string, riskId?: string) => void;
}) {
  const s = summarize(scan);
  const severities = severityOrder.map((severity) => ({
    severity,
    count: scan.risks.filter((r) => r.severity === severity).length,
  }));
  const allInformational = scan.risks.length > 0 && scan.risks.every(r => r.severity === "info");
  const onlyLicenseGates = allInformational && scan.risks.every(r => r.ruleId === "license-evidence-gate" && r.outcome === "review_required");
  const severityContext = onlyLicenseGates
    ? `当前 ${scan.risks.length} 条均为许可依据待核验提示，未发现严重、高、中、低风险规则命中。`
    : allInformational
      ? `当前 ${scan.risks.length} 条均为信息级规则提示，未发现严重、高、中、低风险规则命中。`
      : `按后端规则严重度展示 ${scan.risks.length} 条发现；与人工处理进度、许可核验状态分别统计。`;
  const resources = resourceTypes.map((type) => ({
    type,
    count: scan.resources.filter((r) => r.type === type).length,
  }));
  const finishedLabel = scan.finishedAt
    ? new Date(scan.finishedAt).toLocaleString()
    : (["queued", "running"].includes(scan.status) ? "尚未完成扫描" : "完成时间未提供");
  const observed = scan.resources.filter(r => r.license && !/^(unknown|NOASSERTION|none|未知)$/i.test(r.license)).length;
  if (scan.resultsReady === false && scan.scanMode === "single-root" &&
    scan.diagnostics?.some(item => item.code === "dependency_manifest_not_found")) {
    return <div className="og-overview">
      <header className="og-overview-heading page-head"><div><h1>{scan.project} 扫描概览</h1><ScanModeBadge mode={scan.scanMode} /></div></header>
      <SingleRootManifestNotice scan={scan} onNewScan={() => go("new-scan")} />
    </div>;
  }
  return <div className="og-overview">
    <header className="og-overview-heading page-head"><div><h1 id="overview-title">{scan.project} 扫描概览</h1><p>{finishedLabel} · 所有数量来自当前扫描，未知与待核验不默认放行。</p><ScanModeBadge mode={scan.scanMode} /></div><div className="og-actions"><button onClick={()=>go('progress')}>查看扫描阶段</button><GlassArrowButton onClick={()=>go('assessment')}>进入项目评估</GlassArrowButton></div></header>
    <section className="og-v3-kpi" aria-label="扫描事实摘要"><div className="og-overview-inventory"><button onClick={()=>go('resources','resource_view=all')}><span>识别第三方资源</span><strong>{scan.resources.length}</strong><small>个资源</small></button><span><span>采集溯源证据链</span><strong>{scan.evidence.length}</strong><small>条证据</small></span></div><div><span>许可依据待核验</span><strong>{scan.risks.filter(r=>r.ruleId==='license-evidence-gate' && r.outcome==='review_required').length}</strong><small>按规则门禁原值统计</small></div><div><span>项目用途与材料评估</span><button onClick={()=>go('assessment')}>查看已保存评估 →</button><small>用途与材料结果独立于扫描事实</small></div></section>
    <aside className="og-v3-callout"><div><strong>建议下一步：在「项目评估」核对用途与对应版本的 LICENSE 原文</strong><p>许可证声明仅作为候选线索，材料缺口与适用边界继续保留。</p></div><button onClick={()=>go('assessment')}>进入评估工作台</button></aside>
    {scan.mode==='api'&&p2WorkbenchEnabled&&<details className="og-v3-assessment-summary"><summary>查看项目用途与材料评估摘要</summary><AutomaticOverview scan={scan} go={go}/></details>}
    {canExportSbom(scan) && <OverviewScanSummary scan={scan} go={go} />}
    {canExportSbom(scan) && <OverviewAiComplianceSummary scan={scan} go={go} />}
    {canExportSbom(scan) && <OverviewSourceContainerSummary scan={scan} go={go} />}
    {scan.mode === "api" && <OverviewDistributions scan={scan}
      onRoot={path => go("resources", new URLSearchParams({ resource_view: "all", root: path }).toString())} />}
    {scan.mode === "api" && <SourceFormatOverview scan={scan} />}
    <div className="og-overview-grid">
      <div className="og-overview-priority"><Panel title={onlyLicenseGates?'规则严重度与优先核验队列':'规则严重度与优先发现'} action={<button onClick={()=>go('risks')}>查看全部 {scan.risks.length} 条发现 →</button>}>
        <div className="og-v3-severity-bar" aria-hidden="true">{severities.map(({severity,count})=><i key={severity} style={{flex:count,background:severityColors[severity]}}/>)}</div>
        <div className="og-overview-metrics" aria-label="五级风险严重度">{severities.map(({severity,count})=><button className={`og-overview-metric severity-${severity}`} data-severity={severity} onClick={()=>go('risks','severity='+severity)} key={severity} aria-label={`${severityTitles[severity]} ${count} 条，查看对应发现`}><i aria-hidden="true" style={{background:severityColors[severity]}}/><span>{severityTitles[severity]}</span><strong>{count}</strong></button>)}</div>
        <details className="og-formal-severity-details"><summary>查看正式规则严重度与原扫描统计</summary><p>{severityContext}</p><small>严重度取自本次扫描的正式规则分级。许可未知与待核验项请在项目评估中逐项核对。</small></details>
        {scan.risks.length===0?<Empty title={scan.resources.length?'本次未发现风险提示':'本次没有资源结果'} detail="请结合本次扫描状态和覆盖范围，核对待确认的许可依据。"/>:<div className="og-overview-risk-list">{[...scan.risks].sort((a,b)=>severityOrder.indexOf(a.severity)-severityOrder.indexOf(b.severity)).slice(0,5).map(r=><button className="og-overview-risk" key={r.id} onClick={()=>go('risks','',r.id)}><span className="og-overview-risk-copy"><strong>{scan.resources.find(x=>x.id===r.resourceId)?.name??'资源待补充'} <small>{scan.resources.find(x=>x.id===r.resourceId)?.version??'版本待确认'}</small></strong><small>{r.ruleId==='license-evidence-gate'&&r.outcome==='review_required'?'许可依据待核验':r.title}</small></span><SeverityBadge value={r.severity}/><span>{r.evidenceIds.length} 条证据</span><span className="og-overview-handling">{handlingLabels[r.handling]} →</span></button>)}</div>}
        <footer className="og-v3-panel-foot"><span>展示前 {Math.min(5,scan.risks.length)} 项，共 {scan.risks.length} 条发现</span><button onClick={()=>go('resources')}>在资源清单展开全部 →</button></footer>
      </Panel></div>
      <div className="og-overview-statistics"><Panel title="资源构成与许可线索态势" action={<button onClick={()=>go('graph','graph_mode=global')}>查看关系图 →</button>}>
        <div className="og-overview-resource-chart"><div className="og-overview-donut" aria-hidden="true"><svg viewBox="0 0 120 120"><circle className="og-overview-donut-track" cx="60" cy="60" r="47" fill="none" strokeWidth="12"/>{resources.map(({type,count},i)=>{const share=s.resources?count/s.resources*100:0,offset=s.resources?resources.slice(0,i).reduce((sum,x)=>sum+x.count,0)/s.resources*100:0;return count>0?<circle key={type} cx="60" cy="60" r="47" fill="none" stroke={resourceColors[i]} strokeWidth="12" pathLength="100" strokeDasharray={`${share} ${100-share}`} strokeDashoffset={-offset} transform="rotate(-90 60 60)"/>:null;})}</svg><div><strong>{s.resources}</strong><span>项资源</span></div></div><div className="og-overview-legend">{resources.map(({type,count},i)=><button key={type} onClick={()=>go('resources','type='+type)}><i aria-hidden="true" style={{backgroundColor:resourceColors[i]}}/><span>{type}</span><b>{count}</b></button>)}</div></div>
        <div className="og-v3-coverage"><h3>许可证观测覆盖率 <span>{observed} / {s.resources}</span></h3><div className="og-v3-coverage-track"><i style={{width:(s.resources?observed/s.resources*100:0)+'%'}}/></div><p>已观测声明 <strong>{observed}</strong></p><p>未观测声明 <strong>{s.resources-observed}</strong></p></div>
        <p className="og-v3-boundary">清单展示本次扫描记录的许可声明。请在项目评估中逐项核对原文、准确版本与用途。</p>
      </Panel></div>
    </div>
    <aside className="auto-reading-guide overview-reading-guide"><details><summary>如何阅读概览与处理分类</summary><p>资源列出第三方组件，证据可定位来源原文。请按处理分类查看下一步，按规则严重度查看扫描发现。</p></details></aside>

    {scan.mode==='api'&&!p2WorkbenchEnabled&&<section className="og-overview-usage"><OverviewDecision scanId={scan.id}/></section>}
    <details className="og-overview-scan-id"><summary>扫描身份</summary><code>{scan.id}</code></details>
  </div>;
}
