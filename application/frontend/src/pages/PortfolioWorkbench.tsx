import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { PortfolioTrendsPanel, WaiverTasksPanel } from "./PortfolioActivity";
import { portfolioPath, scanPath } from "../hooks/useRoute";
import {
  bundlePortfolioError,
  downloadPortfolioExport,
  labelDomain,
  labelReason,
  labelSourceType,
  portfolioQueryFromSearch,
  portfolioSearch,
  readPortfolioOverview,
  releaseReadinessLabels,
  riskTierLabels,
  type PortfolioDomain,
  type PortfolioExportFormat,
  type PortfolioOverviewPage,
  type PortfolioProjectRow,
  type PortfolioQuery,
  type PortfolioRiskTier,
  type PortfolioScope,
} from "../services/bundlePortfolio";
import { saveWorkbenchAttachment } from "../services/workbenchAttachment";
import { ArrowGlyph, DownloadGlyph, Empty, GlassArrowButton, Header, SearchGlyph, useNotice } from "../components/ui";

function formatTime(value: string | null) {
  if (!value) return "时间未记录";
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(value));
}

function readinessTone(value: PortfolioProjectRow["release_readiness"]) {
  if (value === "READY") return "ready";
  if (value === "BLOCKED") return "blocked";
  return "review";
}

export function PortfolioOverviewView({
  page,
  activeFilters,
  onOpenScan,
  onClearFilters,
  onNewScan,
  onPaginate,
}: {
  page: PortfolioOverviewPage;
  activeFilters: string[];
  onOpenScan: (scanId: string, target: "overview" | "report") => void;
  onClearFilters: () => void;
  onNewScan: () => void;
  onPaginate: (nextOffset: number) => void;
}) {
  const s = page.summary;
  const maxLicenseCount = Math.max(1, ...page.license_distribution.map(item => item.count));
  const hasPrev = page.offset > 0;
  const hasNext = page.offset + page.projects.length < page.filtered_total;

  return (
    <div className="og-v36-portfolio-body">
      <section className="og-v36-kpi-strip" aria-label="项目组合总览指标">
        <div data-portfolio-kpi="total_projects">
          <dt>纳入项目数</dt>
          <dd>{s.total_projects}</dd>
          <small>
            考察已完成扫描 {s.total_scans_considered} 次 ·{" "}
            {s.dedup_mode === "latest_per_project" ? "按项目取最新" : "保留全部扫描"}
          </small>
        </div>
        <div data-portfolio-kpi="blocked" data-tone="blocked">
          <dt>发布阻断</dt>
          <dd>{s.readiness_counts.blocked}</dd>
          <small>风险等级阻断 {s.risk_tier_counts.blocked} 项</small>
        </div>
        <div data-portfolio-kpi="review_required" data-tone="review">
          <dt>待人工复核</dt>
          <dd>{s.readiness_counts.review_required}</dd>
          <small>
            高风险 {s.risk_tier_counts.high} · 中风险 {s.risk_tier_counts.medium}
          </small>
        </div>
        <div data-portfolio-kpi="ready" data-tone="ready">
          <dt>可发布就绪</dt>
          <dd>{s.readiness_counts.ready}</dd>
          <small>低风险 {s.risk_tier_counts.low} 项</small>
        </div>
        <div data-portfolio-kpi="policy_pass_rate">
          <dt>策略通过率</dt>
          <dd>{s.policy_pass_rate === null ? "—" : `${s.policy_pass_rate.toFixed(1)}%`}</dd>
          <small>
            {s.total_projects === 0 ? "尚无已纳入项目" : `通过 ${s.policy_pass_count} / ${s.total_projects}`}
          </small>
        </div>
      </section>

      <section className="og-v32-card og-v36-domain-ribbon" aria-label="四域资产汇总">
        <dl className="og-v36-domain-totals">
          <div>
            <dt>软件依赖</dt>
            <dd>
              {s.domain_totals.components} 组件 · {s.domain_totals.conflicts} 冲突 · {s.domain_totals.incompatible} 不兼容 ·{" "}
              {s.domain_totals.copyleft} Copyleft
            </dd>
          </div>
          <div>
            <dt>AI 资产</dt>
            <dd>
              {s.domain_totals.ai_assets} 项 · {s.domain_totals.ai_conflicts} 冲突
            </dd>
          </div>
          <div>
            <dt>源码文件头</dt>
            <dd>
              {s.domain_totals.source_header_files} 文件 · {s.domain_totals.source_header_conflicts} 冲突
            </dd>
          </div>
          <div>
            <dt>容器清单</dt>
            <dd>
              {s.domain_totals.container_manifests} 清单 · {s.domain_totals.container_images} 镜像 ·{" "}
              {s.domain_totals.container_unpinned} 未固定
            </dd>
          </div>
        </dl>
        {s.scans_limit_reached && (
          <p className="og-v36-honesty-note">
            当前账号历史扫描数量已达单次聚合上限，仅统计最近考察范围内的已完成扫描。
          </p>
        )}
      </section>

      {s.total_projects > 0 && (
        <div className="og-v32-two og-v36-insights">
          <section className="og-v32-card" aria-label="跨项目风险热点与优先排行">
            <h2>跨项目风险热点与优先排行</h2>
            {page.hotspots.length === 0 ? (
              <p>当前纳入项目未命中阻断或高危热点规则。</p>
            ) : (
              <ul className="og-v32-list og-v36-hotspots">
                {page.hotspots.slice(0, 8).map(spot => {
                  const text = labelReason(spot.code);
                  return (
                    <li key={`${spot.domain}:${spot.code}`}>
                      <div className="og-v36-hotspot-row">
                        <span className="og-v32-tag">{labelDomain(spot.domain)}</span>
                        <strong>{text}</strong>
                        {text !== spot.code && <code>{spot.code}</code>}
                      </div>
                      <small>
                        影响 {spot.affected_projects} 个项目 · 共命中 {spot.total_occurrences} 次
                      </small>
                    </li>
                  );
                })}
              </ul>
            )}

            {page.top_risk_projects.length > 0 && (
              <div className="og-v36-top-risk">
                <h3>优先处理队列</h3>
                <ol>
                  {page.top_risk_projects.slice(0, 5).map(item => (
                    <li key={`${item.project_key}:${item.scan_id ?? "none"}`}>
                      <div className="og-v36-top-risk-head">
                        <strong>{item.project_name}</strong>
                        <span className="og-v36-readiness-badge" data-tone={readinessTone(item.release_readiness)}>
                          {releaseReadinessLabels[item.release_readiness]}
                        </span>
                        <span className="og-v36-tier-badge" data-tier={item.risk_tier}>
                          {riskTierLabels[item.risk_tier]}
                        </span>
                      </div>
                      {item.scan_id && (
                        <button type="button" onClick={() => onOpenScan(item.scan_id!, "overview")}>
                          查看扫描概览
                        </button>
                      )}
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </section>

          <section className="og-v32-card" aria-label="全局许可证分布">
            <h2>全局许可证分布</h2>
            {page.license_distribution.length === 0 ? (
              <p>当前项目组合尚无已观测的许可证统计。</p>
            ) : (
              <div className="og-v36-license-bars">
                {page.license_distribution.slice(0, 12).map(entry => {
                  const pct = Math.max(4, Math.round((entry.count / maxLicenseCount) * 100));
                  return (
                    <div className="og-v32-bar" key={entry.license_id}>
                      <strong>{entry.license_id}</strong>
                      <svg viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
                        <rect x="0" y="0" width="100" height="8" rx="4" fill="#e5eee8" />
                        <rect x="0" y="0" width={pct} height="8" rx="4" fill="#1c674e" />
                      </svg>
                      <small>
                        {entry.count} 项 / {entry.project_count} 项目
                      </small>
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </div>
      )}

      <section className="og-v32-card og-v36-project-section" aria-label="项目合规明细">
        <div className="og-v32-card-heading">
          <div>
            <h2>项目合规明细（{page.filtered_total} 项匹配）</h2>
            <small>按发布阻断优先级与扫描时间排序，点击可进入单项目概览或导出合规分发包。</small>
          </div>
        </div>

        {page.projects.length === 0 ? (
          <Empty
            title={s.total_projects === 0 ? "当前账号尚无已完成扫描" : "当前筛选条件下没有匹配项目"}
            detail={
              s.total_projects === 0
                ? "完成至少一次项目扫描后，系统将自动在此汇总跨项目合规状态与许可证分布。"
                : activeFilters.length > 0
                  ? "请调整风险等级、合规域或搜索关键词后重新筛选。"
                  : "当前页无记录，请返回上一页。"
            }
          >
            <div className="og-actions">
              {activeFilters.length > 0 && (
                <button type="button" onClick={onClearFilters}>
                  清除筛选
                </button>
              )}
              {s.total_projects === 0 && (
                <GlassArrowButton onClick={onNewScan}>新建扫描</GlassArrowButton>
              )}
            </div>
          </Empty>
        ) : (
          <ol className="og-v36-project-list">
            {page.projects.map(project => (
              <li
                key={`${project.project_key}:${project.scan_id ?? project.created_at ?? "row"}`}
                className="og-v36-project-row"
                data-readiness={project.release_readiness}
                data-risk-tier={project.risk_tier}
              >
                <div className="og-v36-project-main">
                  <div className="og-v36-project-title">
                    <strong>{project.project_name}</strong>
                    <span className="og-v36-readiness-badge" data-tone={readinessTone(project.release_readiness)}>
                      {releaseReadinessLabels[project.release_readiness]}
                    </span>
                    <span className="og-v36-tier-badge" data-tier={project.risk_tier}>
                      {riskTierLabels[project.risk_tier]}
                    </span>
                    <span className="og-v32-tag">策略：{project.policy_decision}</span>
                    {project.source_type && (
                      <span className="og-badge">{labelSourceType(project.source_type)}</span>
                    )}
                  </div>
                  <p className="og-v36-project-meta">
                    <code>{project.project_key}</code>
                    <span>目标许可：{project.target_license ?? "未指定"}</span>
                    <span>扫描时间：{formatTime(project.created_at)}</span>
                  </p>
                  <dl className="og-v36-project-metrics">
                    <div>
                      <dt>组件</dt>
                      <dd>{project.metrics.component_count}</dd>
                    </div>
                    <div>
                      <dt>冲突/不兼容</dt>
                      <dd>
                        {project.metrics.conflict_count}/{project.metrics.incompatible_count}
                      </dd>
                    </div>
                    <div>
                      <dt>AI 资产/冲突</dt>
                      <dd>
                        {project.metrics.ai_asset_count}/{project.metrics.ai_conflict_count}
                      </dd>
                    </div>
                    <div>
                      <dt>源码头/冲突</dt>
                      <dd>
                        {project.metrics.source_header_files}/{project.metrics.source_header_conflict_count}
                      </dd>
                    </div>
                    <div>
                      <dt>容器/未固定</dt>
                      <dd>
                        {project.metrics.container_manifest_count}/{project.metrics.container_unpinned_count}
                      </dd>
                    </div>
                  </dl>
                  {(project.blocking_reasons.length > 0 || project.review_reasons.length > 0) && (
                    <div className="og-v36-reason-pills">
                      {project.blocking_reasons.map(code => (
                        <span key={`blk:${code}`} className="og-v32-tag" data-tone="error">
                          阻断：{labelReason(code)}
                        </span>
                      ))}
                      {project.review_reasons.map(code => (
                        <span key={`rev:${code}`} className="og-v32-tag" data-tone="warning">
                          复核：{labelReason(code)}
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                {project.scan_id && (
                  <div className="og-v36-project-actions">
                    <button
                      type="button"
                      className="og-arrow-button"
                      onClick={() => onOpenScan(project.scan_id!, "overview")}
                    >
                      <span>进入概览</span>
                      <ArrowGlyph />
                    </button>
                    <button type="button" onClick={() => onOpenScan(project.scan_id!, "report")}>
                      报告与分发包
                    </button>
                  </div>
                )}
              </li>
            ))}
          </ol>
        )}

        {(hasPrev || hasNext) && (
          <nav className="og-v33-compat-pagination" aria-label="项目组合分页">
            <span>
              当前显示 {page.offset + 1} - {page.offset + page.projects.length} / 共 {page.filtered_total} 项
            </span>
            <div className="og-actions">
              <button type="button" disabled={!hasPrev} onClick={() => onPaginate(Math.max(0, page.offset - page.limit))}>
                上一页
              </button>
              <button type="button" disabled={!hasNext} onClick={() => onPaginate(page.offset + page.limit)}>
                下一页
              </button>
            </div>
          </nav>
        )}
      </section>
    </div>
  );
}

const sections = [
  { value: "overview", short: "项目总览", label: "项目总览与分发" },
  { value: "trends", short: "合规趋势", label: "合规趋势与演进" },
  { value: "waivers", short: "豁免与整改", label: "豁免到期雷达与整改清单" },
] as const;

export function PortfolioWorkbench({
  query,
  go,
}: {
  query: URLSearchParams;
  go: (url: string, restore?: boolean) => void;
}) {
  const notify = useNotice();
  const tab = sections.find(item => item.value === query.get("tab"))?.value ?? "overview";
  const openScan = (scanId: string) => go(scanPath(scanId, "overview", "api", new URLSearchParams({ from: portfolioPath(query) })));

  function activate(index: number) {
    const next = new URLSearchParams(query);
    const target = sections[index].value;
    if (target === "overview") next.delete("tab");
    else next.set("tab", target);
    go(portfolioPath(next));
  }

  const queryKey = query.toString();
  const parsed = useMemo(() => portfolioQueryFromSearch(new URLSearchParams(queryKey)), [queryKey]);

  const [page, setPage] = useState<PortfolioOverviewPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const [exporting, setExporting] = useState<PortfolioExportFormat | null>(null);
  const exportAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    setExporting(null);
    return () => exportAbortRef.current?.abort();
  }, [tab]);

  const [draft, setDraft] = useState(() => ({
    q: parsed.q ?? "",
    scope: parsed.scope ?? "latest",
    risk_tier: parsed.risk_tier ?? "",
    domain: parsed.domain ?? "",
  }));

  useEffect(() => {
    setDraft({
      q: parsed.q ?? "",
      scope: parsed.scope ?? "latest",
      risk_tier: parsed.risk_tier ?? "",
      domain: parsed.domain ?? "",
    });
  }, [parsed.q, parsed.scope, parsed.risk_tier, parsed.domain]);

  useEffect(() => {
    if (tab !== "overview") return;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    readPortfolioOverview(parsed, controller.signal)
      .then(result => {
        if (!controller.signal.aborted) setPage(result);
      })
      .catch(reason => {
        if (!controller.signal.aborted) {
          setPage(null);
          setError(bundlePortfolioError(reason));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [parsed, revision, tab]);

  function applyFilters(event: FormEvent) {
    event.preventDefault();
    const next: PortfolioQuery = {
      scope: draft.scope as PortfolioScope,
      ...(draft.risk_tier ? { risk_tier: draft.risk_tier as PortfolioRiskTier } : {}),
      ...(draft.domain ? { domain: draft.domain as PortfolioDomain } : {}),
      ...(draft.q.trim() ? { q: draft.q.trim() } : {}),
      limit: parsed.limit ?? 25,
      offset: 0,
    };
    go(portfolioPath(portfolioSearch(next)));
  }

  async function handleExport(format: PortfolioExportFormat) {
    if (exporting) return;
    exportAbortRef.current?.abort();
    const controller = new AbortController();
    exportAbortRef.current = controller;
    setExporting(format);
    try {
      const result = await downloadPortfolioExport(format, { scope: parsed.scope }, controller.signal);
      if (controller.signal.aborted) return;
      saveWorkbenchAttachment(result.blob, result.filename);
      notify(`已保存 ${result.filename}`, "success");
    } catch (reason) {
      if (!controller.signal.aborted) notify(bundlePortfolioError(reason), "error");
    } finally {
      if (!controller.signal.aborted) setExporting(null);
    }
  }

  function resetFilters() {
    setDraft({ q: "", scope: "latest", risk_tier: "", domain: "" });
    go(portfolioPath());
  }

  const activeFilters = [
    parsed.scope === "all" && "范围：全部历史扫描",
    parsed.risk_tier && `风险等级：${riskTierLabels[parsed.risk_tier]}`,
    parsed.domain && `合规域：${labelDomain(parsed.domain)}`,
    parsed.q && `搜索：${parsed.q}`,
  ].filter(Boolean) as string[];

  return (
    <section className="og-v36-portfolio" aria-label="多项目组合合规治理工作台">
      <Header
        eyebrow="组合治理"
        title="项目组合"
        description="比较各项目的发布风险、扫描变化和待办。Python、Composer、NuGet 与 vcpkg 的依赖也计入项目趋势。"
        action={tab !== "overview" ? (
          <button type="button" onClick={() => setRevision(v => v + 1)}>刷新数据</button>
        ) : (
          <div className="og-actions og-v36-header-actions">
            <button type="button" onClick={() => setRevision(v => v + 1)} disabled={loading}>
              {loading ? "读取中…" : "刷新总览"}
            </button>
            <button
              type="button"
              className="og-download-button"
              disabled={exporting !== null}
              onClick={() => void handleExport("json")}
            >
              <DownloadGlyph />
              <span>{exporting === "json" ? "导出中…" : "导出组合 JSON"}</span>
            </button>
            <button
              type="button"
              className="og-download-button"
              disabled={exporting !== null}
              onClick={() => void handleExport("markdown")}
            >
              <DownloadGlyph />
              <span>{exporting === "markdown" ? "导出中…" : "导出组合 Markdown"}</span>
            </button>
          </div>
        )}
      />
      <div role="tablist" aria-label="项目组合视图" className="og-evolution-tabs">
        {sections.map(({ value, label, short }, index) =>
          <button key={value} id={"portfolio-" + value} type="button" role="tab" aria-label={label}
            aria-selected={tab === value} aria-controls="portfolio-content" tabIndex={tab === value ? 0 : -1}
            onClick={() => activate(index)}
            onKeyDown={event => {
              const move = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
              if (!move && event.key !== "Home" && event.key !== "End") return;
              event.preventDefault();
              const target = move ? (index + move + sections.length) % sections.length
                : event.key === "Home" ? 0 : sections.length - 1;
              activate(target);
              document.getElementById("portfolio-" + sections[target].value)?.focus();
            }}><span className="og-tab-wide">{label}</span><span className="og-tab-compact">{short}</span></button>)}
      </div>
      <div role="tabpanel" id="portfolio-content" aria-labelledby={"portfolio-" + tab}>
        {tab === "trends" ? <PortfolioTrendsPanel key={revision} openScan={openScan} />
          : tab === "waivers" ? <WaiverTasksPanel key={revision} openScan={openScan} />
          : <>
            <form className="og-panel og-filters og-v36-filters" onSubmit={applyFilters}>
              <label className="og-field og-v36-search-field og-search-field">
                <span>搜索项目、许可证或阻断原因</span>
                <span className="og-search-control">
                  <SearchGlyph />
                  <input
                    type="search"
                    value={draft.q}
                    onChange={event => setDraft(prev => ({ ...prev, q: event.target.value }))}
                    placeholder="搜索项目名、project_key 或原因代码"
                  />
                </span>
              </label>

              <label className="og-field">
                <span>聚合范围</span>
                <select
                  value={draft.scope}
                  onChange={event => setDraft(prev => ({ ...prev, scope: event.target.value as PortfolioScope }))}
                >
                  <option value="latest">每项目最新扫描</option>
                  <option value="all">全部历史扫描</option>
                </select>
              </label>

              <label className="og-field">
                <span>风险等级</span>
                <select
                  value={draft.risk_tier}
                  onChange={event => setDraft(prev => ({ ...prev, risk_tier: event.target.value }))}
                >
                  <option value="">全部等级</option>
                  <option value="blocked">阻断</option>
                  <option value="high">高风险</option>
                  <option value="medium">中风险</option>
                  <option value="low">低风险</option>
                </select>
              </label>

              <label className="og-field">
                <span>合规域</span>
                <select
                  value={draft.domain}
                  onChange={event => setDraft(prev => ({ ...prev, domain: event.target.value }))}
                >
                  <option value="">全部四域</option>
                  <option value="software">软件依赖</option>
                  <option value="ai">AI 资产</option>
                  <option value="source_headers">源码文件头</option>
                  <option value="containers">容器清单</option>
                </select>
              </label>

              <div className="og-actions og-v36-filter-actions">
                <button type="button" onClick={resetFilters}>
                  重置筛选
                </button>
                <button type="submit" className="og-primary og-arrow-button">
                  <span>应用筛选</span>
                  <ArrowGlyph />
                </button>
              </div>
            </form>

            {loading ? (
              <div className="og-v32-card" role="status" aria-live="polite">
                <p>正在聚合当前账号多项目组合数据…</p>
              </div>
            ) : error ? (
              <Empty title="无法读取项目组合总览" detail={error}>
                <div className="og-actions">
                  <button type="button" onClick={() => setRevision(v => v + 1)}>
                    重试读取
                  </button>
                  <button type="button" onClick={() => go(portfolioPath())}>
                    重置条件
                  </button>
                </div>
              </Empty>
            ) : page ? (
              <PortfolioOverviewView
                page={page}
                activeFilters={activeFilters}
                onOpenScan={(scanId, target) => {
                  const detailQuery = new URLSearchParams({ from: portfolioPath(query) });
                  go(scanPath(scanId, target, "api", detailQuery));
                }}
                onClearFilters={() => go(portfolioPath())}
                onNewScan={() => go("/app/new-scan?mode=api")}
                onPaginate={nextOffset => go(portfolioPath(portfolioSearch({ ...parsed, offset: nextOffset })))}
              />
            ) : null}
          </>}
      </div>
    </section>
  );
}
