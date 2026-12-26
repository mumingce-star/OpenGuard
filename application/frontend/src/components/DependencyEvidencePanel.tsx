import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { Scan } from "../types/domain";
import { factVerificationLabels, statusLabels } from "../types/domain";
import {
  appendDependencyEvidencePage,
  dependencyEvidenceError,
  readDependencyEvidencePage,
  type DependencyConflictSide,
  type DependencyEvidenceFeed,
  type DependencyEvidenceItem,
  type DependencySource,
  type DependencyVersionConflict,
} from "../services/dependencyEvidence";
import { ApiError } from "../services/scans";
import { useDebouncedText } from "../hooks/useDebouncedText";
import { constraintScopeNote, gradleScopeNote, familyFromFormats, familyLabel, sourceFormatFromPath, sourceFormatLabels, sourceGapLabels,
  type SourceFormat, type SourceFormatFilter } from "../services/sourceFormats";
import { EvidenceReader, dependencyEvidenceSourceLabels } from "./EvidenceReader";
import { Dialog, Empty, Panel } from "./ui";
import "./DependencyEvidencePanel.css";

type SourceFilter = DependencySource | "";

const roleLabels = { observed: "已观察", inferred: "推断发现", unknown: "角色未定" };
const conflictLabels = {
  confirmed: "冲突已确认",
  incomplete: "冲突证据不完整",
  ambiguous: "冲突关联不唯一",
};
const gapLabels: Record<string, string> = {
  evidence_reference_missing: "扫描记录中的证据引用缺失",
  source_sha256_missing: "未提供原文件 SHA-256",
  file_path_unavailable: "原始文件路径不可用",
  source_unclassified: "来源类型未能确定",
  version_unavailable: "未提供版本",
  evidence_limit_exceeded: "只返回部分关联证据",
  conflict_limit_exceeded: "只返回部分版本冲突",
  role_evidence_unavailable: "证据不足，无法判定角色",
  conflict_evidence_missing: "扫描记录中的冲突证据缺失",
  conflict_evidence_unbound: "部分冲突证据未绑定到依赖",
  conflict_evidence_incomplete: "关联的冲突证据不完整",
  declaration_side_unavailable: "声明侧无法确定",
  lock_side_unavailable: "锁文件侧无法确定",
  conflict_ambiguous: "证据关联不唯一",
  conflict_side_evidence_limit_exceeded: "一侧证据超过返回上限",
};

function label(labels: Record<string, string>, key: string, fallback = key) {
  return Object.hasOwn(labels, key) ? labels[key] : fallback;
}

function Gaps({ gaps }: { gaps: readonly string[] }) {
  if (!gaps.length) return null;
  return <ul className="og-dependency-gaps" aria-label="证据缺口">
    {gaps.map(gap => <li key={gap} data-gap={gap} title={gap}>{label(sourceGapLabels, gap, label(gapLabels, gap))}</li>)}
  </ul>;
}

function ConflictSide({ title, side, compactHash }: { title: string; side: DependencyConflictSide | null; compactHash: boolean }) {
  return <div className="og-dependency-conflict-side">
    <h5>{title} <strong>{side?.version ?? "无法确定"}</strong></h5>
    {side && <>
      <p className="og-muted">{side.incomplete ? "证据不完整" : "证据完整"} · {side.evidence_returned}/{side.evidence_total} 条证据</p>
      <EvidenceReader references={side.evidence} compactHash={compactHash} />
    </>}
  </div>;
}

function ConflictDetails({ conflict, compactHash }: { conflict: DependencyVersionConflict; compactHash: boolean }) {
  return <section className="og-dependency-conflict" data-conflict-status={conflict.status}>
    <h4>{label(conflictLabels, conflict.status)}</h4>
    <p className="og-muted">版本冲突 · <code>{conflict.code}</code></p>
    <Gaps gaps={conflict.gaps} />
    <div className="og-dependency-conflict-sides">
      <ConflictSide title="声明版本" side={conflict.declaration} compactHash={compactHash} />
      <ConflictSide title="锁文件版本" side={conflict.lock} compactHash={compactHash} />
    </div>
  </section>;
}

export function DependencyEvidenceDetails({ item, id }: { item: DependencyEvidenceItem; id: string }) {
  const compactHash = item.source_formats !== undefined;
  const conflictGaps = new Set(item.conflicts.flatMap(conflict => conflict.gaps));
  const evidenceGaps = item.gaps.filter(gap => !conflictGaps.has(gap));
  const constraintsOnly = item.source_formats?.includes("constraints-txt") ??
    item.evidence.some(ref => sourceFormatFromPath(ref.file_path) === "constraints-txt");
  return <section id={id} className="og-dependency-detail" aria-label={item.name + "的证据详情"}>
    <h3>证据详情 <small>{item.evidence_returned}/{item.evidence_total} 条</small></h3>
    <Gaps gaps={evidenceGaps} />
    {constraintsOnly && <p className="og-v32-note">{constraintScopeNote}</p>}
    <EvidenceReader references={item.evidence} compactHash={compactHash} />
    {item.conflicts.length > 0 && <section className="og-dependency-conflicts" aria-label="版本冲突">
      <h3>版本冲突 <small>{item.conflicts_returned}/{item.conflicts_total} 条</small></h3>
      {item.conflicts.map((conflict, index) => item.conflicts.length === 1
        ? <ConflictDetails conflict={conflict} compactHash={compactHash} key={index} />
        : <details className="og-dependency-conflict-disclosure" key={index}>
          <summary>{label(conflictLabels, conflict.status)} · {conflict.declaration?.version ?? "声明未知"} / {conflict.lock?.version ?? "锁定未知"}</summary>
          <ConflictDetails conflict={conflict} compactHash={compactHash} />
        </details>)}
    </section>}
  </section>;
}

function DependencyEvidenceRow({ item, expanded, onToggle }: {
  item: DependencyEvidenceItem;
  expanded: boolean;
  onToggle: () => void;
}) {
  const detailId = useId();
  const verification = [...new Set(item.evidence.map(evidence => label(factVerificationLabels, evidence.verification_status)))];
  const formats = item.source_formats ??
    [...new Set(item.evidence.map(ref => sourceFormatFromPath(ref.file_path)).filter((format): format is SourceFormat => format !== null))];
  const native = familyFromFormats(formats);
  return <li>
    <button type="button"
      className={"og-resource-row og-dependency-row" + (expanded ? " is-selected" : "")}
      data-dependency-resource={item.resource_id}
      aria-haspopup={item.source_formats !== undefined ? "dialog" : undefined}
      aria-expanded={expanded}
      aria-controls={expanded ? detailId : undefined}
      onClick={onToggle}>
      <span className="og-dependency-identity"><strong>{item.name}</strong>
        <small>{item.version ?? "版本未提供"}{item.ecosystem !== "unknown" && " · " + item.ecosystem}</small>
        {native && <span className="og-package-family" data-package-family={native}>{familyLabel(native, formats)}</span>}
      </span>
      <span className="og-dependency-sources">
        {item.sources.length ? item.sources.map(source => <span key={source}>{label(dependencyEvidenceSourceLabels, source)}</span>) : <span>来源未定</span>}
        {formats.map(format => <span key={format} data-source-format={format} className="og-v33-format-badge"
          title={item.source_formats ? "服务端证据格式" : "根据证据路径识别"}>{label(sourceFormatLabels, format)}</span>)}
      </span>
      <span className="og-dependency-state">
        <span>{label(roleLabels, item.role_state)}</span>
        <small>{verification.length ? verification.join("、") : "未提供核验状态"}</small>
        {(item.incomplete || item.conflicts_total > 0) && <span className="og-dependency-warning">
          {item.conflicts_total > 0 && <span>版本冲突</span>}
          {item.incomplete && <span>证据不完整</span>}
        </span>}
      </span>
      <span className="og-dependency-action">{expanded ? "收起证据详情" : "查看证据详情"}</span>
    </button>
    {expanded && (item.source_formats === undefined ? <DependencyEvidenceDetails item={item} id={detailId} />
      : <Dialog className="og-v32-drawer" title="依赖证据详情" onClose={onToggle}>
        <DependencyEvidenceDetails item={item} id={detailId} />
      </Dialog>)}
  </li>;
}

type LoadingState = { feed: DependencyEvidenceFeed | null; loading: boolean; error: string | null };

const initialState: LoadingState = { feed: null, loading: true, error: null };

function DependencyEvidenceFeedPanel({ scanId, status, revision, diagnostics }: {
  scanId: string;
  status: "completed" | "partial";
  revision?: string | null;
  diagnostics: NonNullable<Scan["diagnostics"]>;
}) {
  const [source, setSource] = useState<SourceFilter>("");
  const [state, setState] = useState<LoadingState>(initialState);
  const [selected, setSelected] = useState<string | null>(null);
  const [format, setFormat] = useState<SourceFormatFilter | "">("");
  const [keyword, setKeyword] = useState("");
  const [limit, setLimit] = useState(50);
  const [pageIndex, setPageIndex] = useState(0);
  const q = useDebouncedText(keyword);
  const enhanced = Boolean(format || q.trim());
  const active = useRef<AbortController | null>(null);

  const load = useCallback(async (previous: DependencyEvidenceFeed | null) => {
    const cursor = previous?.next_cursor ?? null;
    if (previous && !cursor) return;
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    setState({ feed: previous, loading: true, error: null });
    try {
      const page = await readDependencyEvidencePage(scanId, {
        source: source || undefined,
        format: format || undefined,
        q,
        limit,
        cursor: cursor ?? undefined,
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      if (page.scan_ref.status !== status || (revision !== undefined && page.scan_ref.revision !== revision)) {
        setSelected(null);
        setState({ feed: null, loading: false, error: "扫描身份已变化，请重新打开本次扫描。" });
        return;
      }
      const feed = appendDependencyEvidencePage(previous, page, cursor);
      setSelected(null);
      setPageIndex(previous && enhanced ? Math.floor(previous.items.length / limit) : 0);
      setState({ feed, loading: false, error: null });
    } catch (error) {
      if (controller.signal.aborted) return;
      const stale = error instanceof ApiError
        && (error.code === "dependency_evidence_cursor_stale" || error.code === "dependency_evidence_cursor_invalid");
      if (stale) { setSelected(null); setPageIndex(0); }
      setState({ feed: stale ? null : previous, loading: false, error: dependencyEvidenceError(error) });
    }
  }, [scanId, revision, source, status, format, q, limit, enhanced]);

  useEffect(() => {
    if (q !== keyword) return;
    void load(null);
    return () => active.current?.abort();
  }, [load, q, keyword]);

  function resetPage() {
    active.current?.abort();
    setSelected(null);
    setPageIndex(0);
    setState(initialState);
  }

  const { feed, loading, error } = state;
  const start = pageIndex * limit;
  const visible = (enhanced ? feed?.items.slice(start, start + limit) : feed?.items) ?? [];
  const hasNextLoaded = enhanced && !!feed && start + limit < feed.items.length;
  const gapCodes = Object.keys(sourceGapLabels).filter(code => diagnostics.some(row =>
    row.code === code || row.message.endsWith(" " + code + ".")));
  const gradle = format === "gradle-build" || format === "gradle-lock" ||
    gapCodes.includes("gradle_dynamic_dependency_unverified");
  const constraints = format === "constraints-txt";
  return <section className="og-dependency-evidence" aria-label="依赖与证据" data-dependency-evidence
    data-dependency-scan-status={status} aria-busy={loading} id="dependency-evidence">
    <Panel title="依赖与证据" caption={label(statusLabels, status)}>
      <div className="og-v33-dependency-filters">
        <label className="og-field">依赖来源<select value={source} onChange={event => {
          resetPage(); setSource(event.target.value as SourceFilter);
        }}>
          <option value="">全部来源</option>
          {Object.entries(dependencyEvidenceSourceLabels).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
        </select></label>
        <label className="og-field">来源格式<select value={format} onChange={event => {
          resetPage(); setFormat(event.target.value as SourceFormatFilter | "");
        }}>
          <option value="">全部格式</option>
          {Object.entries(sourceFormatLabels).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
        </select></label>
        <label className="og-field">关键词<input type="search" value={keyword} maxLength={200}
          placeholder="名称、版本、PURL 或证据路径"
          onChange={event => { resetPage(); setKeyword(event.target.value); }} /></label>
        <label className="og-field">每页依赖数<select value={limit} onChange={event => {
          resetPage(); setLimit(Number(event.target.value));
        }}>
          {[25, 50, 100].map(size => <option key={size}>{size}</option>)}
        </select></label>
        {(source || format || keyword) && <button type="button" onClick={() => {
          resetPage(); setSource(""); setFormat(""); setKeyword("");
        }}>清空证据筛选</button>}
      </div>
      {(gradle || constraints || gapCodes.length > 0) && <aside className="og-v32-note og-v33-format-note" aria-label="锁文件核验边界">
        {gapCodes.length > 0 && <strong>整个工作区的覆盖提示</strong>}
        <Gaps gaps={gapCodes} />
        {gradle && <p>{gradleScopeNote}</p>}
        {constraints && <p>{constraintScopeNote}</p>}
      </aside>}
      {feed && <div className="og-dependency-summary" aria-live="polite">
        <span>本页显示 {visible.length ? start + 1 : 0}–{start + visible.length} / {feed.total} 项依赖</span>
        {feed.incomplete && <span className="og-dependency-warning">本次返回存在证据缺口</span>}
      </div>}
      {loading && !feed && <p className="og-dependency-message" role="status">正在读取依赖证据…</p>}
      {error && <div className="og-dependency-error" role="alert">
        <span>{error}</span>
        <button type="button" onClick={() => {
          setSelected(null);
          void load(null);
        }}>重新读取依赖证据</button>
      </div>}
      {feed && !feed.items.length && <Empty
        title={source || format || q ? "当前筛选没有匹配的依赖" : "本次扫描没有返回依赖"}
        detail={source || format || q ? "可调整来源、格式或关键词。" : status === "partial" ? "扫描部分完成，未返回的依赖情况仍待核对。" : undefined}
      />}
      {feed && feed.items.length > 0 && <>
        <div className="og-resource-head og-dependency-head" aria-hidden="true">
          <span>名称 / 版本</span><span>来源</span><span>角色 / 核验状态</span><span>证据</span>
        </div>
        <ul className="og-resource-list og-dependency-list">
          {visible.map(item => <DependencyEvidenceRow item={item} key={item.resource_id}
            expanded={selected === item.resource_id}
            onToggle={() => setSelected(current => current === item.resource_id ? null : item.resource_id)}
          />)}
        </ul>
        <footer className="og-v3-panel-foot og-v33-dependency-pagination" aria-label="依赖证据分页">
          {enhanced && <>
            <button type="button" disabled={loading || pageIndex === 0} onClick={() => {
              setSelected(null); setPageIndex(index => index - 1);
            }}>依赖上一页</button>
            <span>第 {pageIndex + 1} 页</span>
          </>}
          {(hasNextLoaded || feed.next_cursor !== null) && <button type="button" disabled={loading} onClick={() => {
            if (hasNextLoaded) { setSelected(null); setPageIndex(index => index + 1); }
            else void load(feed);
          }}>
            {hasNextLoaded ? "依赖下一页" : loading ? "正在加载更多…" : error ? "重试加载更多" : "加载更多依赖"}
          </button>}
        </footer>
      </>}
    </Panel>
  </section>;
}

export function DependencyEvidencePanel({ scan }: { scan: Scan }) {
  if (scan.mode !== "api" || (scan.status !== "completed" && scan.status !== "partial")) return null;
  return <DependencyEvidenceFeedPanel key={JSON.stringify([scan.id, scan.status, scan.revision, scan.finishedAt])}
    scanId={scan.id} status={scan.status} revision={scan.revision} diagnostics={scan.diagnostics ?? []} />;
}
