import { familyLabel, packageFamily } from "../services/sourceFormats";
import { foldedWorkbenchText } from "../services/workbenchQuery";
import { EvidenceIds, ScanEvidenceDrawer } from "./ScanEvidenceDrawer";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { Scan } from "../types/domain";
import { statusLabels } from "../types/domain";
import {
  compatibilityStatusLabels,
  compatibilityRuleLabel,
  defaultTargets,
  filterCompatibilityTargets,
  compatibilityStatuses,
  readLicenseCompatibility,
  targetSourceLabels,
  type CompatibilityStatus,
  type LicenseCompatibilityReport,
  type PairwiseConflict,
  type TargetAssessment,
} from "../services/licenseCompatibility";
import { ApiError } from "../services/scans";
import { Empty, Panel } from "./ui";
import "./LicenseCompatibilityPanel.css";

type StatusFilter = CompatibilityStatus | "";

const compatibilityPageSize = 20;

function CompatibilityPagination({ label, offset, total, onPage }: {
  label: string; offset: number; total: number; onPage: (offset: number) => void;
}) {
  if (total <= compatibilityPageSize) return null;
  return <div className="og-v33-compat-pagination" aria-label={label + "分页"}>
    <span role="status">本页 {offset + 1}–{Math.min(total, offset + compatibilityPageSize)} / {total}</span>
    <button type="button" disabled={offset === 0} onClick={() => onPage(offset - compatibilityPageSize)}>{label}上一页</button>
    <button type="button" disabled={offset + compatibilityPageSize >= total} onClick={() => onPage(offset + compatibilityPageSize)}>{label}下一页</button>
  </div>;
}

const matrixShortLabels: Record<CompatibilityStatus, string> = {
  COMPATIBLE: "兼容",
  CONDITIONAL: "条件",
  REVIEW_REQUIRED: "复核",
  INCOMPATIBLE: "冲突",
  UNKNOWN: "未知",
};

function describeCompatError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 401) return "登录后可查看项目级许可证兼容矩阵。";
    if (error.status === 400) return "所选目标许可证无效，请选择受支持的 SPDX 标识或 PROPRIETARY。";
    if (error.status === 403 || error.status === 404) return "扫描不存在或当前账户无权查看兼容矩阵。";
    return "无法读取许可证兼容矩阵（HTTP " + error.status + "）。";
  }
  return error instanceof Error ? error.message : "无法读取许可证兼容矩阵。";
}

function StatusPill({ status }: { status: CompatibilityStatus }) {
  return <span className={`og-compat-pill is-${status.toLowerCase()}`} data-compat-status={status}>
    {compatibilityStatusLabels[status]}
  </span>;
}

function AssessmentRow({ item, expanded, onToggle, openEvidence, family }: {
  family?: string;
  item: TargetAssessment;
  expanded: boolean;
  onToggle: () => void;
  openEvidence?: (id: string) => void;
}) {
  const detailId = useId();
  return <li>
    <button
      type="button"
      className={"og-resource-row og-compat-row" + (expanded ? " is-selected" : "")}
      data-compat-resource={item.resource_id}
      aria-expanded={expanded}
      aria-controls={expanded ? detailId : undefined}
      onClick={onToggle}
    >
      <span className="og-compat-identity">
        <strong>{item.name}</strong>
        <small>{item.version ?? "版本未提供"} · {family ?? familyLabel(item.ecosystem)}</small>
      </span>
      <span className="og-compat-license">
        <code>{item.declared_license ?? "未声明"}</code>
        {item.chosen_branch && <small className="og-v32-branch">采用分支 <code>{item.chosen_branch}</code></small>}
      </span>
      <span><StatusPill status={item.status} /></span>
      <span className="og-compat-action">{expanded ? "收起详情" : "查看依据"}</span>
    </button>
    {expanded && <div id={detailId} className="og-compat-detail">
      <p><strong>{compatibilityRuleLabel(item.rule_id) ?? "规则编号"}</strong> · <code>{item.rule_id}</code></p>
      <p>{item.rationale}</p>
      {item.obligations.length > 0 && <ul className="og-compat-obligations">
        {item.obligations.map(text => <li key={text}>{text}</li>)}
      </ul>}
      <EvidenceIds ids={item.evidence_ids} open={openEvidence} />
    </div>}
  </li>;
}

function PairwiseCard({ conflict, openEvidence }: { conflict: PairwiseConflict; openEvidence?: (id: string) => void }) {
  return <article className="og-compat-pair-card" data-pair-status={conflict.status}>
    <header>
      <div>
        <strong><code>{conflict.license_a}</code> ↔ <code>{conflict.license_b}</code></strong>
        <small> · {compatibilityRuleLabel(conflict.rule_id)} <code>{conflict.rule_id}</code></small>
      </div>
      <StatusPill status={conflict.status} />
    </header>
    <p>{conflict.rationale}</p>
    <p className="og-muted">
      {conflict.license_a}（{conflict.components_a.map(c => c.name).join("、")}） vs{" "}
      {conflict.license_b}（{conflict.components_b.map(c => c.name).join("、")}）
    </p>
    <EvidenceIds ids={[...conflict.components_a, ...conflict.components_b].flatMap(item => item.evidence_ids)} open={openEvidence} />
  </article>;
}

export type CompatibilityPanelState = {
  report: LicenseCompatibilityReport | null;
  supportedTargets: string[];
  loading: boolean;
  error: string | null;
};

export const initialCompatibilityPanelState: CompatibilityPanelState = {
  report: null,
  supportedTargets: defaultTargets,
  loading: true,
  error: null,
};

export function compatLoadStarted(state: CompatibilityPanelState): CompatibilityPanelState {
  return { ...state, report: null, loading: true, error: null };
}

export function compatLoadSucceeded(
  _state: CompatibilityPanelState,
  report: LicenseCompatibilityReport,
): CompatibilityPanelState {
  return {
    report,
    supportedTargets: report.supported_targets.length > 0 ? report.supported_targets : defaultTargets,
    loading: false,
    error: null,
  };
}

export function compatLoadFailed(state: CompatibilityPanelState, error: string): CompatibilityPanelState {
  return { ...state, report: null, loading: false, error };
}

type UsageSource = Scan["declaredUsage"] | "unavailable";

function usageLabel(key: keyof NonNullable<Scan["declaredUsage"]>, calculated: boolean, source: UsageSource) {
  const effective = calculated ? "是" : "否";
  if (source === undefined) return effective;
  if (source === "unavailable") return `声明来源未获取 · 本次按${effective}试算`;
  const declared = source?.[key];
  if (declared == null) return calculated ? "用途尚未声明 · 本次按是试算" : "用途尚未声明 · 当前按默认否试算";
  if (calculated !== declared) return `声明为${declared ? "是" : "否"} · 本次按${effective}试算`;
  return effective;
}

function RootLicenseChecks({ report }: { report: LicenseCompatibilityReport }) {
  const checks = report.root_checks ?? [];
  return <section className="og-compat-section" aria-label="逐根许可证原件体检">
    <h4>逐根许可证原件体检</h4>
    {report.root_license_source_available !== true ? <p className="og-v32-note">
      当前快照未附带在线根原件读取能力。根原件的冲突与适用性仍待核验。
    </p> : checks.length === 0 ? <p>本次没有可返回的根原件检查记录。</p> :
      <div className="og-v32-root-grid">{checks.map((check, index) =>
        <article className="og-v32-root-check" data-conflict={check.spdx_text_conflict} key={index}>
          <header><strong><code>{check.file_path}</code></strong>
            <span className="og-v32-tag" data-tone={check.spdx_text_conflict ? "error" : "unknown"}>
              {check.spdx_text_conflict ? "声明与原件冲突" : "当前记录未标记冲突"}
            </span></header>
          <dl>
            <dt>根目录</dt><dd>{check.root_path ?? "未记录"}</dd>
            <dt>声明许可证</dt><dd>{check.declared_license ?? "未声明"}</dd>
            <dt>原文识别</dt><dd>{check.text_license}</dd>
            <dt>Copyleft 家族</dt><dd>{check.copyleft_family ?? "未记录"}</dd>
            <dt>SHA-256</dt><dd><code title={check.sha256}>{check.sha256.slice(0, 12)}…</code></dd>
            <dt>适用支持</dt><dd>{check.support_state} · 仍待核验</dd>
          </dl>
        </article>)}</div>}
  </section>;
}

export function LicenseCompatibilityView({
  report,
  supportedTargets = defaultTargets,
  usageSource,
  subprojectRoots = [],
  resourceFamilies,
  loading,
  error,
  targetChoice,
  statusFilter,
  onTargetChange,
  onStatusFilterChange,
  onRetry,
  openEvidence,
}: {
  report: LicenseCompatibilityReport | null;
  supportedTargets?: string[];
  usageSource?: UsageSource;
  subprojectRoots?: Scan["projectRoots"];
  resourceFamilies?: ReadonlyMap<string, string>;
  loading: boolean;
  error: string | null;
  targetChoice: string;
  statusFilter: StatusFilter;
  onTargetChange: (value: string) => void;
  onStatusFilterChange: (value: StatusFilter) => void;
  onRetry: () => void;
  openEvidence?: (id: string) => void;
}) {
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [targetFilter, setTargetFilter] = useState("");
  const targets = report?.supported_targets.length ? report.supported_targets : supportedTargets;
  const visibleTargets = filterCompatibilityTargets(targets, targetFilter, targetChoice);
  const [pair, setPair] = useState<{ left: string; right: string } | null>(null);
  const [detailSearch, setDetailSearch] = useState("");
  const [needsReview, setNeedsReview] = useState(false);
  const [componentOffset, setComponentOffset] = useState(0);
  const [conflictOffset, setConflictOffset] = useState(0);
  const rowsId = useId();
  const search = foldedWorkbenchText(detailSearch.trim());
  const matches = (values: (string | null)[]) => !search || values.some(value => value && foldedWorkbenchText(value).includes(search));
  const cellMap = new Map(report?.matrix.cells.map(cell => [cell.row + ":" + cell.col, cell]));
  const filteredPairs = report?.pairwise_conflicts.filter(item =>
    (!statusFilter || item.status === statusFilter) &&
    matches([item.license_a, item.license_b, item.rule_id, ...item.components_a.map(row => row.name), ...item.components_b.map(row => row.name)]) &&
    (!pair || (item.license_a === pair.left && item.license_b === pair.right) ||
      (item.license_a === pair.right && item.license_b === pair.left))) ?? [];
  const pairResources = new Set(filteredPairs.flatMap(item =>
    [...item.components_a, ...item.components_b].map(component => component.resource_id)));
  const filteredRows = report?.target_assessments.filter(item =>
    (!statusFilter || item.status === statusFilter) &&
    (!needsReview || item.status !== "COMPATIBLE") &&
    matches([item.name, item.version, item.ecosystem, resourceFamilies?.get(item.resource_id) ?? null,
      item.declared_license, item.rule_id, item.resource_id]) &&
    (!pair || item.declared_license === pair.left || item.declared_license === pair.right || pairResources.has(item.resource_id))) ?? [];
  function resetPages() {
    setExpandedId(null);
    setComponentOffset(0);
    setConflictOffset(0);
  }
  function resetSelection() {
    resetPages();
    setPair(null);
    onStatusFilterChange("");
  }

  return <section className="og-compat-panel" aria-label="项目级许可证兼容矩阵" data-license-compatibility>
    {subprojectRoots.length > 0 && <ul aria-label="子项目根清单">
      {subprojectRoots.map(root => <li key={root.root_path}>{root.name} · <code>{root.root_path}</code></li>)}
    </ul>}
    <Panel
      title="项目级许可证兼容矩阵"
      caption={report ? `${statusLabels[report.scan_ref.status]} · ${report.rule_version}` : "静态兼容评估"}
      action={
        <div className="og-field og-compat-target-select">
          <input
            type="search"
            aria-label="筛选目标许可证"
            placeholder="筛选目标许可证"
            value={targetFilter}
            onChange={event => setTargetFilter(event.target.value)}
          />
          <select
            aria-label="目标发布许可证"
            value={targetChoice}
            onChange={event => {
              resetSelection();
              onTargetChange(event.target.value);
            }}
          >
            <option value="">自动推导（根包声明）</option>
            {visibleTargets.map(item => <option key={item} value={item}>
              {item === "PROPRIETARY" ? "PROPRIETARY（闭源商业）" : item}
            </option>)}
            {visibleTargets.length === 0 && <option disabled>没有匹配的许可证</option>}
          </select>
        </div>
      }
    >
      {loading && !report && <p className="og-compat-message" role="status">正在计算许可证兼容矩阵…</p>}
      {error && <div className="og-compat-error" role="alert">
        <span>{error}</span>
        <button type="button" onClick={onRetry}>重新加载兼容矩阵</button>
      </div>}
      <p className="og-v32-legal">OpenGuard 不构成法律意见</p>
      {report && <>
        <RootLicenseChecks report={report} />
        <div className="og-compat-banner">
          <div className="og-compat-target-meta">
            <span>综合结论：<StatusPill status={report.summary.overall_status} /></span>
            <span>
              当前目标：<strong>{report.target.license ?? "未确立（UNKNOWN）"}</strong>
              <small> · {targetSourceLabels[report.target.source]}</small>
            </span>
          </div>
          <div className="og-compat-usage-chips" aria-label="适用用途声明">
            {([
              ["commercial", "商业用途"],
              ["distributed", "对外分发"],
              ["modified", "源码修改"],
              ["network_service", "网络服务"],
            ] as const).map(([key, label]) => (
              <span key={key} className={report.usage[key] ? "is-active" : "is-inactive"}>
                {label}：{usageLabel(key, report.usage[key], usageSource)}
              </span>
            ))}
          </div>
        </div>

        <div className="og-compat-counts" role="group" aria-label="按兼容状态筛选">
          <button
            type="button"
            className={statusFilter === "" ? "is-selected" : ""}
            onClick={resetSelection}
          >
            全部 <strong>{report.target_assessments.length}</strong>
          </button>
          {compatibilityStatuses.map(status => (
            <button
              key={status}
              type="button"
              className={`is-${status.toLowerCase()}` + (statusFilter === status ? " is-selected" : "")}
              onClick={() => {
                setPair(null);
                resetPages();
                onStatusFilterChange(statusFilter === status ? "" : status);
              }}
            >
              {compatibilityStatusLabels[status]} <strong>{report.summary.target_counts[status]}</strong>
            </button>
          ))}
        </div>

          {report.matrix.licenses.length > 0 && (
            <div className="og-compat-matrix-wrap">
              <table className="og-compat-matrix" aria-label="依赖许可证 N×N 兼容矩阵">
                <thead>
                  <tr>
                    <th>依赖许可证</th>
                    {report.matrix.licenses.map((lic, index) => (
                      <th key={lic} scope="col" title={lic}>#{index + 1}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {report.matrix.licenses.map((rowLic, rowIdx) => (
                    <tr key={rowLic}>
                      <th scope="row" title={rowLic}>#{rowIdx + 1} <code>{rowLic}</code></th>
                      {report.matrix.licenses.map((colLic, colIdx) => {
                        const cell = cellMap.get(rowIdx + ":" + colIdx);
                        if (!cell) return <td key={colLic}>未提供</td>;
                        const active = pair?.left === rowLic && pair?.right === colLic;
                        const label = rowLic + " × " + colLic + ": " + compatibilityStatusLabels[cell.status];
                        return <td key={colLic} className={"is-" + cell.status.toLowerCase()}>
                          <button type="button" className="og-v32-matrix-cell" aria-label={label} aria-pressed={active}
                            aria-controls={rowsId} title={label + " · " + (compatibilityRuleLabel(cell.rule_id) ?? cell.rule_id)}
                            onClick={() => {
                              resetSelection();
                              if (!active) setPair({ left: rowLic, right: colLic });
                            }}>{matrixShortLabels[cell.status]}</button>
                        </td>;
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
              {report.matrix.truncated && <p className="og-muted">矩阵仅展示前 30 种去重许可证，可重置筛选查看下方完整冲突列表。</p>}
            </div>
          )}
        {(pair || statusFilter) && <div className="og-v32-matrix-selection" role="status">
          <span>{pair ? pair.left + " × " + pair.right : compatibilityStatusLabels[statusFilter as CompatibilityStatus]} · 匹配 {filteredRows.length} 条目标明细，{filteredPairs.length} 条两两记录</span>
          <button type="button" onClick={resetSelection}>重置矩阵筛选</button>
        </div>}
        <div className="og-v33-compat-filters">
          <label className="og-field">检索兼容明细<input type="search" value={detailSearch} maxLength={200}
            placeholder="组件、许可证或规则编号" onChange={event => { resetPages(); setDetailSearch(event.target.value); }} /></label>
          <label><input type="checkbox" checked={needsReview}
            onChange={event => { resetPages(); setNeedsReview(event.target.checked); }} />仅异常与待核查</label>
        </div>
        <div className="og-compat-section" id={rowsId}>
          <h4>目标 ← 依赖兼容性明细（{filteredRows.length} / {report.target_assessments.length}）</h4>
          {filteredRows.length === 0 ? (
            <Empty
              title={statusFilter || search || needsReview || pair ? "当前筛选下无依赖组件" : "本次扫描未发现外部依赖组件"}
              detail={statusFilter ? "可切换上方状态筛选或选择“全部”查看完整列表。" : undefined}
            />
          ) : (
            <ul className="og-resource-list og-compat-list">
              {filteredRows.slice(componentOffset, componentOffset + compatibilityPageSize).map(item => (
                <AssessmentRow
                  key={item.resource_id}
                  family={resourceFamilies?.get(item.resource_id)}
                  item={item}
                  expanded={expandedId === item.resource_id}
                  onToggle={() => setExpandedId(cur => cur === item.resource_id ? null : item.resource_id)}
                  openEvidence={openEvidence}
                />
              ))}
            </ul>
          )}
          <CompatibilityPagination label="组件" offset={componentOffset} total={filteredRows.length}
            onPage={offset => { setExpandedId(null); setComponentOffset(offset); }} />
        </div>

        <div className="og-compat-section">
          <h4>依赖 ↔ 依赖两两冲突与兼容矩阵（冲突 {report.summary.pairwise_counts.INCOMPATIBLE} · 复核 {report.summary.pairwise_counts.REVIEW_REQUIRED}）</h4>
          {filteredPairs.length === 0 ? (
            <p className="og-muted">当前筛选没有对应的两两冲突或复核记录。</p>
          ) : (
            <div className="og-compat-pairs">
              {filteredPairs.slice(conflictOffset, conflictOffset + compatibilityPageSize).map(conflict => (
                <PairwiseCard key={`${conflict.license_a}::${conflict.license_b}`} conflict={conflict} openEvidence={openEvidence} />
              ))}
            </div>
          )}
          <CompatibilityPagination label="冲突" offset={conflictOffset} total={filteredPairs.length} onPage={setConflictOffset} />
        </div>

        <footer className="og-compat-limits">
          <p>{report.limitations.join(" ")}</p>
        </footer>
      </>}
    </Panel>
  </section>;
}

function LiveLicenseCompatibilityPanel({ scan, usageSource, subprojectRoots }: { scan: Scan; usageSource: UsageSource; subprojectRoots?: Scan["projectRoots"] }) {
  const scanId = scan.id;
  const [evidence, setEvidence] = useState("");
  const [targetChoice, setTargetChoice] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("");
  const [panelState, setPanelState] = useState<CompatibilityPanelState>(initialCompatibilityPanelState);
  const active = useRef<AbortController | null>(null);

  const load = useCallback(async (target: string) => {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    setPanelState(prev => compatLoadStarted(prev));
    try {
      const next = await readLicenseCompatibility(scanId, {
        targetLicense: target || undefined,
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      setPanelState(prev => compatLoadSucceeded(prev, next));
    } catch (err) {
      if (controller.signal.aborted) return;
      setPanelState(prev => compatLoadFailed(prev, describeCompatError(err)));
    }
  }, [scanId]);

  useEffect(() => {
    void load(targetChoice);
    return () => active.current?.abort();
  }, [load, targetChoice]);

  return <><LicenseCompatibilityView
    usageSource={usageSource}
    subprojectRoots={subprojectRoots}
    resourceFamilies={new Map(scan.resources.map(row => [row.id, familyLabel(packageFamily(row), row.sourceFormats)]))}
    report={panelState.report}
    supportedTargets={panelState.supportedTargets}
    loading={panelState.loading}
    error={panelState.error}
    targetChoice={targetChoice}
    statusFilter={statusFilter}
    onTargetChange={setTargetChoice}
    onStatusFilterChange={setStatusFilter}
    onRetry={() => void load(targetChoice)}
    openEvidence={setEvidence}
  />
  {evidence && <ScanEvidenceDrawer scan={scan} id={evidence} close={() => setEvidence("")} />}
  </>;
}

export function LicenseCompatibilityPanel({ scan }: { scan: Scan }) {
  if (scan.mode !== "api" || (scan.status !== "completed" && scan.status !== "partial")) return null;
  return <LiveLicenseCompatibilityPanel
    key={JSON.stringify([scan.id, scan.status, scan.revision, scan.finishedAt])}
    scan={scan}
    subprojectRoots={scan.projectRoots?.filter(root => root.root_path !== ".")}
    usageSource={scan.declaredUsage === undefined ? "unavailable" : scan.declaredUsage}
  />;
}
