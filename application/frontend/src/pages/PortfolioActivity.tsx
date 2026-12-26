import { useEffect, useMemo, useRef, useState } from "react";
import { DownloadGlyph, Empty, useNotice } from "../components/ui";
import {
  bundlePortfolioError,
  changeLabels,
  downloadRemediationTasks,
  expiryLabels,
  labelDomain,
  readExpiringWaivers,
  readPortfolioTrends,
  readRemediationTasks,
  releaseReadinessLabels,
  taskDomains,
  taskPriorityLabels,
  type PortfolioTrends,
  type RemediationTasks,
  type TaskDomain,
  type TaskFormat,
  type TaskPriority,
  type TaskQuery,
  type TrendPoint,
  type TrendProject,
  type WaiverRadar,
} from "../services/bundlePortfolio";
import { saveWorkbenchAttachment } from "../services/workbenchAttachment";

const date = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
});
const policies = {
  PASS: "通过", BLOCKED: "阻断", WAIVED: "已豁免", REVIEW_REQUIRED: "待复核", UNKNOWN: "待核实",
};
function enumLabel<T extends Record<string, string>>(labels: T, value: string) {
  return Object.hasOwn(labels, value) ? labels[value] : "待核对";
}

const display = (value: string) => date.format(new Date(value));
const signed = (value: number) => value > 0 ? "+" + value : String(value);
const formatNames = { csv: "CSV", markdown: "Markdown", json: "JSON" } as const;
type Entry = TrendPoint & { project: string };
type OpenScan = (scanId: string) => void;

function useReading<T>(load: (signal: AbortSignal) => Promise<T>) {
  const [state, setState] = useState<{ value?: T; error?: string }>({});
  useEffect(() => {
    const controller = new AbortController();
    setState({});
    load(controller.signal).then(value => {
      if (!controller.signal.aborted) setState({ value });
    }).catch(error => {
      if (!controller.signal.aborted) setState({ error: bundlePortfolioError(error) });
    });
    return () => controller.abort();
  }, [load]);
  return state;
}

function timeline(projects: TrendProject[]): Entry[] {
  return projects.flatMap(project => project.points.map(point => ({ ...point, project: project.project_name })))
    .sort((a, b) => {
      const instant = (value: string) => value.slice(0, -1).split(".").map((part, i) => i ? part.padEnd(6, "0") : part);
      const [aTime, aFraction = "000000"] = instant(a.created_at);
      const [bTime, bFraction = "000000"] = instant(b.created_at);
      return aTime.localeCompare(bTime) || aFraction.localeCompare(bFraction) || a.scan_id.localeCompare(b.scan_id);
    });
}

export function BlockerChart({ points }: { points: Entry[] }) {
  const max = Math.max(1, ...points.map(p => Math.max(p.delta?.new_blockers ?? 0, p.delta?.resolved_blockers ?? 0)));
  const span = 1000 / points.length;
  const bar = Math.min(span * 0.32, 54);
  const height = (v: number) => v * 96 / max;
  return (
    <figure className="og-evolution-chart">
      <figcaption>
        <strong>阻断项变化</strong>
        <span className="og-evolution-key" data-side="added">新增</span>
        <span className="og-evolution-key" data-side="removed">解决</span>
      </figcaption>
      <div className="og-evolution-plot">
        <div aria-hidden="true" className="og-evolution-scale"><span>+{max}</span><span>0</span><span>−{max}</span></div>
        <svg role="img" aria-label="各次扫描与同项目上次扫描相比，向上为新增阻断，向下为已解决阻断。明细见下表。"
          viewBox="0 0 1000 208" preserveAspectRatio="none">
          {[8, 56, 104, 152, 200].map(y =>
            <line key={y} y1={y} y2={y} x1="0" x2="1000" stroke={y === 104 ? "#a1b9ab" : "#e0eae5"}
              strokeDasharray={y === 104 ? undefined : "4 5"} vectorEffect="non-scaling-stroke" />)}
          {points.map((point, index) => {
            const x = span * (index + 0.5);
            const gained = point.delta?.new_blockers ?? 0;
            const removed = point.delta?.resolved_blockers ?? 0;
            return <g key={point.scan_id}>
              <title>{point.project + " " + display(point.created_at) + " " + (point.delta ? `新增 ${gained}，解决 ${removed}` : "首次扫描")}</title>
              <rect x={x - bar / 2} y={104 - height(gained)} width={bar} height={height(gained)} fill="#aa3943" rx="2" />
              <rect x={x - bar / 2} y={104} width={bar} height={height(removed)} fill="#167254" rx="2" />
              {!gained && !removed && <rect x={x - bar / 2} y={102} width={bar} height={4} rx="2"
                fill={point.delta ? "#71897d" : "#b3c9bd"} />}
            </g>;
          })}
        </svg>
        <div className="og-evolution-ends"><time>{display(points[0].created_at)}</time>
          {points.length > 1 && <time>{display(points[points.length - 1].created_at)}</time>}</div>
      </div>
      <p>按扫描时间排列，逐次与同项目的上一个版本比较。首扫从零线开始。</p>
    </figure>
  );
}

const readTrends = (signal: AbortSignal) => readPortfolioTrends({}, signal);

export function TrendsView({ data, openScan }: { data: PortfolioTrends; openScan: OpenScan }) {
  const [selected, setSelected] = useState("");
  const [shown, setShown] = useState(12);
  const active = data.projects.find(row => row.project_key === selected);
  const entries = useMemo(() => timeline(active ? [active] : data.projects), [active, data.projects]);
  if (!entries.length) return <Empty title="尚无扫描历史" detail="完成一次项目扫描后，在此查看发布就绪状态。再次上传同名项目可比较增减。" />;
  const recent = entries.slice(-50);
  return <div className="og-evolution">
    <section className="og-panel og-evolution-group" aria-label="扫描演进">
      <div className="og-evolution-heading">
        <div><h2>项目演进</h2><p>按当前策略和有效豁免重新评估历史扫描。</p></div>
        <label className="og-field"><span>查看范围</span>
          <select aria-label="查看范围" value={active?.project_key ?? ""} onChange={event => { setSelected(event.target.value); setShown(12); }}>
            <option value="">全部项目（{data.projects.length}）</option>
            {data.projects.map(project => <option key={project.project_key} value={project.project_key}>{project.project_name}</option>)}
          </select>
        </label>
      </div>
      <div className="og-evolution-changes">
        {active ? <span data-change={active.change}><b>{active.project_name}</b>{enumLabel(changeLabels, active.change)}（共 {active.total_points} 次）</span>
          : Object.entries(data.summary).map(([key, value]) => <span key={key} data-change={key}>
              <b>{value}</b>{Object.hasOwn(changeLabels, key) && changeLabels[key as keyof typeof changeLabels]}
            </span>)}
      </div>
      <BlockerChart points={recent} />
      {(data.scans_limit_reached || entries.length > recent.length || data.projects.some(row => row.total_points > row.points.length)) &&
        <p role="status">每项目最多读取最近 {data.limit_points} 次，图中展示当前范围最近 {recent.length} 次。</p>}
    </section>
    <section className="og-panel og-evolution-group">
      <h2>逐次扫描明细</h2>
      <table className="og-evolution-table">
        <caption>最近的扫描在前。依赖数排除项目自身。</caption>
        <thead><tr>{["项目与时间", "发布就绪", "策略", "依赖数", "新增 / 解决", "冲突 / 不兼容", "AI / 源码 / 容器"].map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{entries.slice(-shown).reverse().map(item =>
          <tr key={item.scan_id}>
            <td data-label="项目与时间"><button type="button" onClick={() => openScan(item.scan_id)}>{item.project}</button>
              <time dateTime={item.created_at}>{display(item.created_at)}</time></td>
            <td data-label="发布就绪">{enumLabel(releaseReadinessLabels, item.readiness_status)}</td>
            <td data-label="策略">{enumLabel(policies, item.policy_decision)}</td>
            <td data-label="依赖数">{item.dependency_count} {item.delta && <span>({signed(item.delta.dependency_delta)})</span>}</td>
            <td data-label="新增 / 解决">{item.delta ? `+${item.delta.new_blockers} / −${item.delta.resolved_blockers}` : "首扫"}</td>
            <td data-label="冲突 / 不兼容">{item.conflict_count} / {item.incompatible_count}</td>
            <td data-label="AI / 源码 / 容器">{item.ai_review_count} / {item.source_header_issue_count} / {item.container_issue_count}</td>
          </tr>)}</tbody>
      </table>
      {entries.length > shown && <button type="button" onClick={() => setShown(shown + 12)}>再看 12 条</button>}
    </section>
  </div>;
}

export function PortfolioTrendsPanel({ openScan }: { openScan: OpenScan }) {
  const { value, error } = useReading(readTrends);
  if (error) return <Empty title="无法读取趋势" detail={error} />;
  if (!value) return <p role="status">正在读取扫描历史…</p>;
  return <TrendsView data={value} openScan={openScan} />;
}

export function WaiversView({ radar, openScan }: { radar: WaiverRadar; openScan: OpenScan }) {
  const { expired_count, expiring_soon_count, active_count } = radar.summary;
  return <>
    <div className="og-evolution-changes">
      <span data-change="regressed"><b>{expired_count}</b>已过期</span>
      <span data-change="soon"><b>{expiring_soon_count}</b>即将到期</span>
      <span data-change="improved"><b>{active_count}</b>有效期内</span>
    </div>
    {radar.scans_limit_reached && <p role="status">项目关联仅覆盖最近 500 条扫描记录。</p>}
    {radar.items.length === 0 ? <p>当前账号没有已批准的豁免。</p> :
      <ol className="og-expiry-list">
        {radar.items.map(row => <li key={row.waiver_id} data-status={row.status}>
          <div><strong>{enumLabel(expiryLabels, row.status)}</strong>
            <time dateTime={row.expires_at}>{display(row.expires_at)}</time>
          </div>
          <div><b>{row.component.name} @ {row.component.version}</b>
            <p>{row.component.declared_license} · {row.rule_id}</p>
          </div>
          <div>{row.projects.length ? row.projects.map(p =>
            <button key={p.scan_id} type="button" onClick={() => openScan(p.scan_id)}>{p.project_name}</button>
          ) : <span>近期扫描未匹配</span>}</div>
          <span>{expiryDistance(radar.as_of, row.expires_at)}</span>
        </li>)}
      </ol>}
  </>;
}

function expiryDistance(asOf: string, end: string) {
  const difference = new Date(end).getTime() - new Date(asOf).getTime();
  const days = Math.floor(Math.abs(difference) / 86400000);
  const amount = days ? days + " 天" : "不足 1 天";
  return (difference <= 0 ? "已过期 " : "还剩 ") + amount;
}

function TaskList({ data, openScan }: { data: RemediationTasks; openScan: OpenScan }) {
  const [shown, setShown] = useState(12);
  if (!data.total) return <p>当前范围没有待处理事项。</p>;
  return <>
    {data.scans_limit_reached && <p role="status">清单仅覆盖最近 500 条扫描记录。</p>}
    <ol className="og-remediation-list">
      {data.items.slice(0, shown).map(row => <li key={row.task_id} data-priority={row.priority}>
        <div>
          <strong>{enumLabel(taskPriorityLabels, row.priority)}</strong>
          <span>{labelDomain(row.domain)}</span>
        </div>
        <div>
          <b>{row.target}</b>
          <p>{row.summary === "[redacted]" ? "摘要已脱敏，请打开关联扫描核对原始证据。" : row.summary}</p>
          <p>{row.recommended_action}</p>
          <code>{row.evidence_ref}</code>
        </div>
        {row.scan_id ? <button type="button" onClick={() => openScan(row.scan_id!)}>{row.project_name}</button>
          : <span>{row.project_name}</span>}
      </li>)}
    </ol>
    {data.total > shown && <button type="button" onClick={() => setShown(shown + 12)}>再看 12 条</button>}
  </>;
}

export function WaiverTasksPanel({ openScan }: { openScan: OpenScan }) {
  const [days, setDays] = useState(30);
  const [priority, setPriority] = useState<TaskPriority>();
  const [domain, setDomain] = useState<TaskDomain>();
  const [downloading, setDownloading] = useState<TaskFormat | null>(null);
  const exportRef = useRef<AbortController | null>(null);
  const notify = useNotice();
  const query = useMemo<TaskQuery>(() => ({ within_days: days, priority, domain }), [days, priority, domain]);
  const readRadar = useMemo(() => (signal: AbortSignal) => readExpiringWaivers(days, signal), [days]);
  const readList = useMemo(() => (signal: AbortSignal) => readRemediationTasks(query, signal), [query]);
  const radar = useReading(readRadar);
  const tasks = useReading(readList);
  useEffect(() => {
    setDownloading(null);
    return () => exportRef.current?.abort();
  }, [query]);

  async function download(format: TaskFormat) {
    exportRef.current?.abort();
    const controller = new AbortController();
    exportRef.current = controller;
    setDownloading(format);
    try {
      const result = await downloadRemediationTasks(format, query, controller.signal);
      controller.signal.throwIfAborted();
      saveWorkbenchAttachment(result.blob, result.filename);
      notify("已保存 " + result.filename, "success");
    } catch (error) {
      if (!controller.signal.aborted) notify(bundlePortfolioError(error), "error");
    } finally {
      if (!controller.signal.aborted) setDownloading(null);
    }
  }

  return <div className="og-evolution">
    <section className="og-panel og-evolution-group" aria-label="豁免到期雷达">
      <div className="og-evolution-heading">
        <div><h2>豁免到期雷达</h2><p>按到期时间排序，关联范围匹配的最近扫描。</p></div>
        <div role="group" aria-label="到期时间窗口" className="og-evolution-window">
          {[7, 30, 90].map(n => <button type="button" key={n} aria-pressed={days === n}
            onClick={() => setDays(n)}>{n} 天</button>)}
        </div>
      </div>
      {radar.error ? <Empty title="无法读取豁免" detail={radar.error} />
        : radar.value ? <WaiversView radar={radar.value} openScan={openScan} /> : <p role="status">正在读取豁免…</p>}
    </section>
    <section className="og-panel og-evolution-group" aria-label="整改清单">
      <div className="og-evolution-heading">
        <h2>整改清单{tasks.value && <span>（{tasks.value.total}）</span>}</h2>
        <div className="og-actions">
          {(["csv", "markdown", "json"] as const).map(fmt => <button key={fmt} type="button"
            disabled={!tasks.value || downloading !== null} onClick={() => void download(fmt)}>
            <DownloadGlyph />{downloading === fmt ? "导出中…" : "导出 " + enumLabel(formatNames, fmt)}
          </button>)}
        </div>
      </div>
      <div className="og-evolution-filters">
        <label className="og-field"><span>优先级</span>
          <select aria-label="优先级" value={priority ?? ""} onChange={event => setPriority(event.target.value as TaskPriority || undefined)}>
            <option value="">全部优先级</option>
            {Object.entries(taskPriorityLabels).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
          </select>
        </label>
        <label className="og-field"><span>工单领域</span>
          <select aria-label="工单领域" value={domain ?? ""} onChange={event => setDomain(event.target.value as TaskDomain || undefined)}>
            <option value="">全部领域</option>
            {taskDomains.map(value => <option key={value} value={value}>{labelDomain(value)}</option>)}
          </select>
        </label>
      </div>
      {tasks.error ? <Empty title="无法读取工单" detail={tasks.error} />
        : tasks.value ? <TaskList data={tasks.value} openScan={openScan} /> : <p role="status">正在读取工单…</p>}
    </section>
  </div>;
}
