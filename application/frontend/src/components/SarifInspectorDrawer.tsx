import { useEffect, useState } from "react";
import { Dialog, LoadingDots, ReadFailure } from "./ui";
import { downloadSarif, readSarif, sarifError, sarifLevels, sarifStates, type SarifOptions, type SarifRun } from "../services/sarifExport";
import { saveWorkbenchAttachment } from "../services/workbenchAttachment";

const stateLabels = { new: "新增", unchanged: "未变", absent: "目标未观测" };

export function SarifInspectorDrawer({ scanId, options, close }: {
  scanId: string; options: SarifOptions; close: () => void;
}) {
  const { baseScanId, targetLicense } = options;
  const [report, setReport] = useState<SarifRun>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [rule, setRule] = useState("");
  const [level, setLevel] = useState("");
  const [state, setState] = useState("");
  const [limit, setLimit] = useState(40);
  useEffect(() => {
    const controller = new AbortController();
    setReport(undefined);
    setError("");
    void readSarif(scanId, { baseScanId, targetLicense }, controller.signal).then(
      result => { if (!controller.signal.aborted) setReport(result); },
      failure => { if (!controller.signal.aborted) setError(sarifError(failure)); },
    );
    return () => controller.abort();
  }, [scanId, baseScanId, targetLicense, attempt]);

  const matched = report?.findings.filter(finding => (!rule || finding.ruleId === rule) &&
    (!level || finding.level === level) && (!state || finding.baselineState === state)) ?? [];
  return <Dialog title="在线 SARIF 发现浏览器" onClose={close} className="og-v32-drawer">
    {error ? <ReadFailure title="SARIF 读取失败" error={error} retry={() => setAttempt(value => value + 1)} />
      : !report ? <LoadingDots label="正在读取 SARIF 2.1.0…" /> : <>
        <p><strong>SARIF 2.1.0</strong> · {report.tool} {report.toolVersion}</p>
        {report.baselineCounts && <dl className="og-v32-facts">
          {sarifStates.map(key => <div key={key}><dt>{stateLabels[key]}</dt><dd>{report.baselineCounts![key]}</dd></div>)}
        </dl>}
        {report.warnings.length > 0 && <div className="og-v32-note">
          <strong>比较上下文有变化</strong>
          <ul>{report.warnings.map(warning => <li key={warning.field}><code>{warning.field}</code> {warning.before} → {warning.after}。{warning.message}</li>)}</ul>
        </div>}
        <div className="og-v32-fields">
          <label className="og-field">规则 ID<select value={rule} onChange={event => { setRule(event.target.value); setLimit(40); }}>
            <option value="">全部规则</option>
            {[...new Set(report.findings.map(row => row.ruleId))].sort().map(key => <option key={key}>{key}</option>)}
          </select></label>
          <label className="og-field">级别<select value={level} onChange={event => { setLevel(event.target.value); setLimit(40); }}>
            <option value="">全部级别</option>{sarifLevels.map(key => <option key={key}>{key}</option>)}
          </select></label>
          {report.baselineCounts && <label className="og-field">基线状态<select value={state} onChange={event => { setState(event.target.value); setLimit(40); }}>
            <option value="">全部状态</option>{sarifStates.map(key => <option key={key} value={key}>{stateLabels[key]}（{key}）</option>)}
          </select></label>}
        </div>
        <p role="status">显示 {Math.min(limit, matched.length)} / {matched.length} 项匹配，共 {report.findings.length} 项。</p>
        <ul className="og-v32-list">{matched.slice(0, limit).map((finding, index) =>
          <li key={index}>
            <strong><code>{finding.ruleId}</code></strong>
            <span className="og-v32-tag" data-tone={finding.level}>{finding.level}{finding.baselineState ? " · " + finding.baselineState : ""}</span>
            <p>{finding.message}</p>
            {finding.locations.length ? <ul>{finding.locations.map((location, n) =>
              <li key={n}><code>{location.path}{location.line ? ":" + location.line : ""}{location.column ? ":" + location.column : ""}</code></li>)}</ul>
              : <small>未提供物理文件位置。</small>}
          </li>
        )}</ul>
        {!matched.length && <p>当前筛选下无发现或提示，许可结论仍需结合覆盖范围与证据。</p>}
        {matched.length > limit && <button type="button" onClick={() => setLimit(value => value + 40)}>显示更多发现</button>}
      </>}
  </Dialog>;
}

export function SarifControls({ scanId, baseScanId, targetLicense, reportMenu = false }: SarifOptions & {
  scanId: string; reportMenu?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const options = { baseScanId, targetLicense };
  async function download() {
    setBusy(true);
    setError("");
    try {
      const { blob, filename } = await downloadSarif(scanId, options);
      saveWorkbenchAttachment(blob, filename);
    } catch (failure) {
      setError(sarifError(failure));
    } finally {
      setBusy(false);
    }
  }
  return <div className={reportMenu ? "og-v32-sarif-menu" : "og-v32-sarif-controls"}>
    <button type="button" disabled={busy} onClick={() => void download()}>{busy ? "正在校验 SARIF…" : "下载 SARIF 2.1.0"}</button>
    <button type="button" onClick={() => setOpen(true)}>预览 SARIF</button>
    {error && <p role="alert">{error}</p>}
    {open && <SarifInspectorDrawer key={JSON.stringify([scanId, baseScanId, targetLicense])} scanId={scanId} options={options} close={() => setOpen(false)} />}
  </div>;
}
