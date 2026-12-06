import { useEffect, useState } from "react";
import { downloadReportV2, readReportIndex, type ReportIndexItem } from "../services/reportV2";
import { LoadingDots, Panel, ReadFailure } from "./ui";

type Scope = "account" | "scan" | "assessment";
const limit = 10;
const decisionLabel: Record<string, string> = { PASS: "通过", WAIVED: "已豁免", BLOCKED: "阻断", REVIEW_REQUIRED: "待复核", UNKNOWN: "未知" };

export function ReportSnapshotIndex({ scanId, assessmentId, revision, open }: {
  scanId: string; assessmentId: string; revision: number; open: (item: ReportIndexItem) => void;
}) {
  const [scope, setScope] = useState<Scope>("account");
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [loaded, setLoaded] = useState<{ key: string; page?: Awaited<ReturnType<typeof readReportIndex>>; error?: string }>();
  const [downloading, setDownloading] = useState("");
  const [downloadError, setDownloadError] = useState("");
  const filterScan = scope === "account" ? undefined : scanId;
  const filterAssessment = scope === "assessment" ? assessmentId || undefined : undefined;
  const key = JSON.stringify([filterScan, filterAssessment, offset, revision, attempt]);
  useEffect(() => {
    const controller = new AbortController();
    setDownloadError("");
    void readReportIndex({ limit, offset, scanId: filterScan, assessmentId: filterAssessment }, controller.signal).then(
      page => { if (!controller.signal.aborted) setLoaded({ key, page }); },
      failure => {
        if (!controller.signal.aborted) setLoaded({ key, error: failure instanceof Error ? failure.message : "归档索引读取失败。" });
      },
    );
    return () => controller.abort();
  }, [key, offset, filterScan, filterAssessment]);

  const current = loaded?.key === key ? loaded : undefined;
  async function save(item: ReportIndexItem, format: "html" | "json") {
    setDownloading(item.snapshot_id + format);
    setDownloadError("");
    try { await downloadReportV2(item.scan_id, item.assessment_id, item.snapshot_id, format); }
    catch (failure) { setDownloadError(failure instanceof Error ? failure.message : "下载归档失败。"); }
    finally { setDownloading(""); }
  }

  return <Panel title="账户归档总索引" caption="索引和治理判断均来自已保存的后端快照。">
    <label className="og-field">归档索引范围<select value={scope} onChange={event => {
      setScope(event.target.value as Scope); setOffset(0);
    }}>
      <option value="account">当前账户全部归档</option>
      <option value="scan">当前扫描</option>
      <option value="assessment" disabled={!assessmentId}>当前评估</option>
    </select></label>
    {downloadError && <p role="alert">{downloadError}</p>}
    {current?.error ? <ReadFailure title="归档总索引读取失败" error={current.error} retry={() => setAttempt(value => value + 1)} />
      : !current?.page ? <LoadingDots label="正在核验账户归档索引…" /> : <>
        <p role="status">符合条件的归档共 {current.page.total} 份。</p>
        <ol className="og-v32-list og-v32-archive-index">{current.page.items.map(item => <li key={item.snapshot_id}>
          <header><strong>{item.project_name ?? "归档未记录项目名"}</strong>
            <span className="og-v32-tag">{item.schema_version}</span></header>
          <p>{item.overall_decision === null ? "归档未记录治理判断" : decisionLabel[item.overall_decision] ?? item.overall_decision}
            {" · "}<time dateTime={item.created_at}>{item.created_at} UTC</time></p>
          <p><code>{item.scan_id}</code> · SHA-256 <code title={item.content_hash}>{item.content_hash.slice(0, 12)}…</code></p>
          <div className="og-actions">
            <button type="button" onClick={() => open(item)}>打开固定归档</button>
            {item.artifact_formats.map(format => <button type="button" key={format} disabled={!!downloading}
              onClick={() => void save(item, format)}>下载归档 {format.toUpperCase()}</button>)}
          </div>
        </li>)}</ol>
        {!current.page.items.length && <p>当前范围无已保存归档。</p>}
        <nav className="og-actions" aria-label="归档索引分页">
          <button type="button" disabled={offset === 0} onClick={() => setOffset(value => Math.max(0, value - limit))}>归档上一页</button>
          <button type="button" disabled={!current.page.has_more} onClick={() => setOffset(value => value + limit)}>归档下一页</button>
        </nav>
      </>}
  </Panel>;
}
