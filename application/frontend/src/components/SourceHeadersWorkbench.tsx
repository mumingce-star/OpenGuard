import { useEffect, useMemo, useState } from "react";
import type { Scan } from "../types/domain";
import { useDebouncedText } from "../hooks/useDebouncedText";
import {
  readSourceHeaders, sourceContainerError, sourceHeaderStatuses,
  type SourceHeaderFile, type SourceHeaderFinding, type SourceHeaderStatus, type SourceHeadersPage,
} from "../services/sourceContainerCompliance";
import { AiSearchField } from "./AiComplianceDetails";
import { LoadingDots, ReadFailure } from "./ui";

export const sourceHeaderStatusLabels: Record<SourceHeaderStatus, string> = {
  ok: "声明一致",
  conflict: "文件内冲突",
  root_conflict: "与根许可冲突",
  unknown: "未知声明",
  missing: "缺失文件头",
};

const statusRiskTone: Record<SourceHeaderStatus, string> = {
  ok: "low",
  conflict: "high",
  root_conflict: "high",
  unknown: "review_required",
  missing: "medium",
};

const findingLabels: Record<SourceHeaderFinding["code"], string> = {
  SOURCE_HEADER_CONFLICT: "单文件 SPDX 声明冲突",
  SOURCE_HEADER_ROOT_CONFLICT: "与项目根许可证不兼容或待复核",
  SOURCE_HEADER_UNKNOWN: "含未识别或不支持的 SPDX 标识",
};

function FindingCard({ item }: { item: SourceHeaderFinding }) {
  const toneClass = item.code === "SOURCE_HEADER_CONFLICT" ? "og-v34-conflict" : "og-v34-gap";
  return <article className={toneClass} data-source-header-finding={item.code}>
    <div className="og-v34-rule-title">
      <h4><code>{item.code}</code> · {findingLabels[item.code]}</h4>
      {item.non_waivable && <span className="og-v34-risk" data-ai-risk="high">不可豁免</span>}
    </div>
    <p><code>{item.locator}</code> · 第 {item.start_line}{item.end_line !== item.start_line ? "–" + item.end_line : ""} 行 · SHA-256 <code>{item.sha256.slice(0, 12)}…</code></p>
    <p>{item.message}</p>
    {item.declarations.length > 0 && <details>
      <summary>查看原文行级 SPDX 声明（{item.declarations.length}）</summary>
      <ul>{item.declarations.map((decl, idx) => <li key={decl.evidence_id + ":" + decl.line + ":" + idx}>
        第 {decl.line} 行 · 原值 <code>{decl.raw_value}</code>
        {decl.canonical_expression ? <> → 规范 <code>{decl.canonical_expression}</code></> : " · 未解析为受支持表达式"}
      </li>)}</ul>
    </details>}
  </article>;
}

function SourceFileCard({ item }: { item: SourceHeaderFile }) {
  return <article className="og-v34-asset" data-source-header-file={item.locator} data-source-header-status={item.status}>
    <header>
      <div>
        <h3><code>{item.locator}</code></h3>
        <small>扩展名 <code>{item.extension}</code> · SHA-256 <code>{item.sha256.slice(0, 12)}…</code></small>
      </div>
      <span className="og-v34-risk" data-ai-risk={statusRiskTone[item.status]}>{sourceHeaderStatusLabels[item.status]}</span>
    </header>
    <dl className="og-v34-facts">
      <div><dt>规范解析许可</dt><dd><code>{item.resolved_license ?? "未解析"}</code></dd></div>
      <div><dt>与根许可兼容状态</dt><dd><code>{item.compatibility_status ?? "不适用"}</code></dd></div>
      <div><dt>SPDX 声明数</dt><dd>{item.spdx_declarations.length}</dd></div>
      <div><dt>版权声明数</dt><dd>{item.copyright_notices.length}</dd></div>
    </dl>
    {item.alerts.length > 0 && <ul className="og-v34-tags" aria-label="源码文件头告警">
      {item.alerts.map(code => <li key={code}><code>{code}</code></li>)}
    </ul>}
    {item.spdx_declarations.length > 0 && <details className="og-v34-disclosure">
      <summary>SPDX-License-Identifier 声明（{item.spdx_declarations.length}）</summary>
      <ul>{item.spdx_declarations.map((decl, idx) => <li key={decl.evidence_id + ":" + decl.line + ":" + idx}>
        第 {decl.line} 行 · <code>{decl.raw_value}</code>
        {decl.canonical_expression && <> · 规范 <code>{decl.canonical_expression}</code></>}
        {!decl.supported && " · 未在支持白名单中"}
      </li>)}</ul>
    </details>}
    {item.copyright_notices.length > 0 && <details className="og-v34-disclosure">
      <summary>版权声明（{item.copyright_notices.length}）</summary>
      <ul>{item.copyright_notices.map((row, idx) => <li key={row.evidence_id + ":" + row.line + ":" + idx}>
        第 {row.line} 行 · {row.text}
      </li>)}</ul>
    </details>}
  </article>;
}

export function SourceHeadersWorkbench({ scan }: { scan: Scan }) {
  const [q, setQuery] = useState("");
  const [status, setStatus] = useState<SourceHeaderStatus>();
  const [extension, setExtension] = useState("");
  const [limit, setLimit] = useState(25);
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [reply, setReply] = useState<{ request: string; page?: SourceHeadersPage; error?: string }>();
  const key = useDebouncedText(q);
  const extKey = useDebouncedText(extension);
  const options = useMemo(() => ({
    q: key, status, extension: extKey.trim() || undefined, limit, offset,
  }), [key, status, extKey, limit, offset]);
  const requestKey = JSON.stringify([scan.id, options, attempt]);
  const waitingForInput = q !== key || extension !== extKey;

  useEffect(() => {
    if (waitingForInput) return;
    const controller = new AbortController();
    void readSourceHeaders(scan.id, options, controller.signal).then(page => {
      if (!controller.signal.aborted) setReply({ request: requestKey, page });
    }, failure => {
      if (!controller.signal.aborted) setReply({ request: requestKey, error: sourceContainerError(failure) });
    });
    return () => controller.abort();
  }, [scan.id, requestKey, options, waitingForInput]);

  const current = !waitingForInput && reply?.request === requestKey ? reply : undefined;
  const page = current?.page;
  const retry = () => setAttempt(value => value + 1);

  return <section className="og-v34-shell og-v34-workbench" aria-label="源码文件头合规工作台" data-source-headers-workbench>
    <div className="og-v34-section">
      <h2>源码文件头与 SPDX 合规</h2>
      {page && <>
        <p>项目目标许可：<code>{page.target_license.license ?? "待确认"}</code>（来源 <code>{page.target_license.source}</code>）</p>
        <dl className="og-v34-counts">
          <div><dt>源码文件</dt><dd>{page.summary.total_source_files}</dd></div>
          <div><dt>SPDX 覆盖率</dt><dd>{Math.round(page.summary.spdx_coverage_ratio * 100)}%</dd></div>
          <div><dt>含 SPDX</dt><dd>{page.summary.files_with_spdx}</dd></div>
          <div><dt>含版权声明</dt><dd>{page.summary.files_with_copyright}</dd></div>
          <div data-v35-count="conflict_files"><dt>文件内冲突</dt><dd>{page.summary.conflict_files}</dd></div>
          <div data-v35-count="root_conflict_files"><dt>根许可冲突</dt><dd>{page.summary.root_conflict_files}</dd></div>
          <div><dt>未知声明</dt><dd>{page.summary.unknown_files}</dd></div>
          <div><dt>缺失文件头</dt><dd>{page.summary.missing_header_files}</dd></div>
        </dl>
        {page.summary.truncated && <div className="og-v34-gap" role="status">
          <strong>已触发有界扫描上限</strong>
          <ul>{page.summary.diagnostics.map((diag, idx) => <li key={idx}><code>{diag.code}</code> · {diag.message}</li>)}</ul>
        </div>}
        <p className="og-v34-action">{page.next_action}</p>
      </>}
      <div className="og-v34-filters">
        <AiSearchField label="搜索源码文件" placeholder="相对路径、SPDX 或版权声明" value={q}
          onChange={event => { setQuery(event.target.value); setOffset(0); }} />
        <label className="og-field">文件头状态<select value={status ?? ""}
          onChange={event => { setStatus(sourceHeaderStatuses.find(item => item === event.target.value)); setOffset(0); }}>
          <option value="">全部状态</option>
          {sourceHeaderStatuses.map(value => <option key={value} value={value}>{sourceHeaderStatusLabels[value]}</option>)}
        </select></label>
        <label className="og-field">扩展名<input value={extension} maxLength={16} placeholder="例如 .py"
          onChange={event => { setExtension(event.target.value); setOffset(0); }} /></label>
        <label className="og-field">每页源码文件<select value={limit}
          onChange={event => { setLimit(Number(event.target.value)); setOffset(0); }}>
          {[10, 25, 50, 100].map(value => <option key={value}>{value}</option>)}
        </select></label>
      </div>
      {current?.error ? <ReadFailure title="源码文件头读取失败" error={current.error} retry={retry} />
        : !page ? <LoadingDots label="正在读取源码文件头合规数据…" />
        : <div className="og-v34-pagination" aria-label="源码文件分页">
          <p role="status">显示 {page.files.length ? page.offset + 1 : 0}–{page.files.length ? page.offset + page.files.length : 0}，共匹配 {page.filtered_total} 项</p>
          <div className="og-actions">
            <button type="button" disabled={!page.offset} onClick={() => setOffset(Math.max(0, page.offset - page.limit))}>上一页源码</button>
            <button type="button" disabled={page.offset + page.files.length >= page.filtered_total || !page.files.length}
              onClick={() => setOffset(page.offset + page.limit)}>下一页源码</button>
          </div>
        </div>}
    </div>
    {page && page.findings.length > 0 && <section className="og-v34-section" aria-label="源码文件头重点发现">
      <h3>重点发现（{page.findings.length}）</h3>
      {page.findings.map((finding, idx) => <FindingCard key={finding.code + ":" + finding.locator + ":" + idx} item={finding} />)}
    </section>}
    {page && (page.files.length > 0 ? <div className="og-v34-asset-list">
      {page.files.map(file => <SourceFileCard key={file.locator} item={file} />)}
    </div> : <div className="og-v34-section">
      <p role="status">{page.summary.total_source_files === 0 ? "本次扫描未记录受支持扩展名的源码文件。" : "当前筛选条件无匹配源码文件。请调整条件或翻页。"}</p>
    </div>)}
  </section>;
}
