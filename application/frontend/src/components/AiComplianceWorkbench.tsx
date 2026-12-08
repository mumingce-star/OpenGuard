import { useEffect, useMemo, useState } from "react";
import type { Scan } from "../types/domain";
import { useDebouncedText } from "../hooks/useDebouncedText";
import { aiAssetTypes, aiComplianceError, aiRiskLevels, readAiCompliance, type AiAsset, type AiAssetType,
  type AiCompliancePage, type AiLineageEdge, type AiRiskLevel } from "../services/aiCompliance";
import { AIResourceCard } from "./AIResourceCard";
import { AiEvidenceLocation, AiSearchField, AiSummaryFacts, aiRiskNames, aiTypeNames } from "./AiComplianceDetails";
import { LoadingDots, ReadFailure } from "./ui";

function LineagePath({ edge, assets }: { edge: AiLineageEdge; assets: Map<string, AiAsset> }) {
  const target = edge.target_asset_id ? assets.get(edge.target_asset_id) : undefined;
  return <div className="og-v34-lineage-path">
    <strong>{assets.get(edge.source_asset_id)?.name ?? edge.source_asset_id}</strong>
    <svg viewBox="0 0 24 12" width="24" height="12" aria-hidden="true"><path d="M1 6h20m-5-5 5 5-5 5"
      stroke="currentColor" fill="none" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
    <span><strong>{target?.name ?? edge.target_ref}</strong>
      <small>{edge.kind === "derived_from" ? "衍生自模型" : "训练使用数据集"} · <code>{edge.kind}</code></small>
      <small>{edge.target_asset_id ? <>目标 ID <code>{edge.target_asset_id}</code></> : "当前扫描未定位唯一目标"}</small>
    </span>
  </div>;
}

function AiLineage({ page }: { page: AiCompliancePage }) {
  const assets = new Map(page.assets.map(asset => [asset.asset_id, asset]));
  return <section className="og-v34-section" aria-label="显式声明血缘与跨代错配">
    <h3>显式声明血缘与跨代错配</h3>
    {page.lineage_mismatches.map(row => {
      const evidence = [assets.get(row.source_asset_id), row.target_asset_id ? assets.get(row.target_asset_id) : undefined]
        .flatMap(asset => asset?.license_claims ?? []).filter(claim => row.evidence_ids.includes(claim.evidence_id));
      return <article className="og-v34-conflict" data-ai-mismatch key={JSON.stringify([row.source_asset_id, row.kind, row.target_ref])}>
        <h4><code>{row.code}</code></h4>
        <LineagePath edge={row} assets={assets} />
        <p>上游许可 <code>{row.upstream_license}</code> · 下游声明 <code>{row.downstream_license}</code></p>
        <details>
          <summary>查看双方许可与关系证据</summary>
          {evidence.length > 0 && <ul>{evidence.map(claim => <li key={claim.evidence_id}><AiEvidenceLocation row={claim} /></li>)}</ul>}
          <ul className="og-v34-id-list">{row.evidence_ids.map(id => <li key={id}><code>{id}</code></li>)}</ul>
        </details>
      </article>;
    })}
    {page.lineage_edges.length > 0 ? <ul className="og-v34-edges">
      {page.lineage_edges.map(edge => <li key={JSON.stringify([edge.source_asset_id, edge.kind, edge.target_ref])} data-ai-edge={edge.kind}>
        <LineagePath edge={edge} assets={assets} />
        <details><summary>查看关系证据（{edge.evidence_ids.length}）</summary>
          <ul className="og-v34-id-list">{edge.evidence_ids.map(id => <li key={id}><code>{id}</code></li>)}</ul>
        </details>
      </li>)}
    </ul> : <p>当前页没有显式血缘声明。</p>}
  </section>;
}

export function AiComplianceWorkbench({ scan, openResource }: { scan: Scan; openResource: (id: string) => void }) {
  const [q, setQuery] = useState("");
  const [kind, setKind] = useState<AiAssetType>();
  const [risk, setRisk] = useState<AiRiskLevel>();
  const [limit, setLimit] = useState(10);
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [reply, setReply] = useState<{ request: string; page?: AiCompliancePage; error?: string }>();
  const key = useDebouncedText(q);
  const options = useMemo(() => ({ q: key, asset_type: kind, risk_level: risk, limit, offset }), [key, kind, risk, limit, offset]);
  const requestKey = JSON.stringify([scan.id, options, attempt]);
  const waitingForInput = q !== key;
  useEffect(() => {
    if (waitingForInput) return;
    const controller = new AbortController();
    void readAiCompliance(scan.id, options, controller.signal).then(page => {
      if (!controller.signal.aborted) setReply({ request: requestKey, page });
    }, failure => {
      if (!controller.signal.aborted) setReply({ request: requestKey, error: aiComplianceError(failure) });
    });
    return () => controller.abort();
  }, [scan.id, requestKey, options, waitingForInput]);
  const current = !waitingForInput && reply?.request === requestKey ? reply : undefined;
  const page = current?.page;
  const retry = () => setAttempt(value => value + 1);
  return <section className="og-v34-shell og-v34-workbench" aria-label="AI 资产合规工作台">
    <div className="og-v34-section">
      <h2>AI 资产合规</h2>
      {page && <><AiSummaryFacts summary={page.summary} /><p className="og-v34-action">{page.next_action}</p></>}
      <div className="og-v34-filters">
        <AiSearchField label="搜索 AI 资产" placeholder="名称或许可" value={q}
          onChange={event => { setQuery(event.target.value); setOffset(0); }} />
        <label className="og-field">资产类型<select value={kind ?? ""}
          onChange={event => { setKind(aiAssetTypes.find(item => item === event.target.value)); setOffset(0); }}>
          <option value="">全部类型</option>
          {aiAssetTypes.map(value => <option key={value} value={value}>{aiTypeNames[value]}</option>)}
        </select></label>
        <label className="og-field">AI 风险<select value={risk ?? ""}
          onChange={event => { setRisk(aiRiskLevels.find(item => item === event.target.value)); setOffset(0); }}>
          <option value="">全部风险</option>
          {aiRiskLevels.map(value => <option key={value} value={value}>{aiRiskNames[value]}</option>)}
        </select></label>
        <label className="og-field">每页 AI 资产<select value={limit}
          onChange={event => { setLimit(Number(event.target.value)); setOffset(0); }}>
          {[2, 5, 10, 25, 50].map(value => <option key={value}>{value}</option>)}
        </select></label>
      </div>
      {current?.error ? <ReadFailure title="AI 合规数据读取失败" error={current.error} retry={retry} />
        : !page ? <LoadingDots label="正在读取 AI 合规数据…" />
        : <div className="og-v34-pagination" aria-label="AI 资产分页">
          <p role="status">显示 {page.assets.length ? page.offset + 1 : 0}–{page.assets.length ? page.offset + page.assets.length : 0}，共匹配 {page.filtered_total} 项</p>
          <div className="og-actions">
            <button type="button" disabled={!page.offset} onClick={() => setOffset(Math.max(0, page.offset - page.limit))}>上一页 AI 资产</button>
            <button type="button" disabled={page.offset + page.assets.length >= page.filtered_total || !page.assets.length}
              onClick={() => setOffset(page.offset + page.limit)}>下一页 AI 资产</button>
          </div>
        </div>}
    </div>
    {page && (page.assets.length ? <>
      <AiLineage page={page} />
      <div className="og-v34-asset-list">
        {page.assets.map(asset => <AIResourceCard key={asset.asset_id} asset={asset} scan={scan}
          resource={scan.resources.find(item => item.id === asset.asset_id)} onEvidence={() => openResource(asset.asset_id)} onProfileUpdated={retry} />)}
      </div>
    </> : <div className="og-v34-section">
      <p role="status">{page.summary.total_assets === 0 ? "本次扫描未记录模型或数据集资产。" : "此页无匹配的模型或数据集资产。请调整筛选或翻页。"}</p>
    </div>)}
  </section>;
}
