import type { ChangeEventHandler, ReactNode } from "react";
import type { AiAssetType, AiClauses, AiEvidence, AiLocation, AiRiskLevel, AiSummary } from "../services/aiCompliance";
import { aiClauseFields } from "../services/aiCompliance";
import { SearchGlyph } from "./ui";
import "./AiCompliance.css";

export const aiTypeNames: Record<AiAssetType, string> = { model: "模型", dataset: "数据集" };
export const aiRiskNames: Record<AiRiskLevel, string> = { high: "优先核验", review_required: "待复核", low: "低风险" };
export const aiUsageNames = { commercial: "商业使用", training: "训练或再训练", distributed: "对外分发", redistributed_assets: "资产再分发" } as const;
export const aiTagNames: Record<string, string> = {
  non_commercial: "非商业条件", research_only: "研究用途", use_restriction: "用途限制",
  undeclared_license: "许可未声明", ai_license_conflict: "许可冲突", ai_lineage_license_mismatch: "血缘条款错配",
  retraining_restriction: "再训练限制", retraining_distribution_conditions: "再训练与分发条件",
};
export const aiTagName = (tag: string) => Object.hasOwn(aiTagNames, tag) ? aiTagNames[tag] : tag;
export const aiSummaryNames: Record<keyof AiSummary, string> = {
  total_assets: "模型与数据集", assets_with_license: "有规范许可", license_conflicts: "许可冲突",
  undeclared_licenses: "许可未声明", lineage_mismatches: "血缘错配", high_risk_assets: "高风险",
  assets_with_coverage_gaps: "覆盖有缺口",
};
const clauseNames: Record<typeof aiClauseFields[number], string> = {
  commercial_use: "商业使用", derivative_and_retraining: "衍生与再训练", redistribution_share_alike: "再分发与相同方式共享",
  attribution_prefix_required: "署名与命名", use_restrictions_rail_aup: "用途限制",
  scale_or_gating_conditions: "规模与准入条件", verification_checklist: "原文核验清单",
};

export function AiSearchField({ label, value, onChange, placeholder }: {
  label: string; value: string; onChange: ChangeEventHandler<HTMLInputElement>; placeholder: string;
}) {
  return <label className="og-field og-v34-search">
    <span>{label}</span>
    <span className="og-search-control"><SearchGlyph />
      <input type="search" value={value} onChange={onChange} maxLength={200} placeholder={placeholder} />
    </span>
  </label>;
}

export function AiTags({ values }: { values: string[] }) {
  return values.length > 0 && <ul className="og-v34-tags" aria-label="风险标签">
    {values.map(tag => <li key={tag} title={tag}>{aiTagName(tag)}</li>)}
  </ul>;
}

export function AiRiskBadge({ risk }: { risk: AiRiskLevel }) {
  return <span className="og-v34-risk" data-ai-risk={risk}>{aiRiskNames[risk]}</span>;
}

export function AiSummaryFacts({ summary, entries = Object.keys(aiSummaryNames) as (keyof AiSummary)[] }: {
  summary: AiSummary; entries?: readonly (keyof AiSummary)[];
}) {
  return <dl className="og-v34-counts">{entries.map(key =>
    <div key={key} data-ai-count={key}><dt>{aiSummaryNames[key]}</dt><dd>{summary[key]}</dd></div>
  )}</dl>;
}

export function AiChecklist({ items }: { items: string[] }) {
  return <ul className="og-v34-checklist">{items.map(item => <li key={item}>{item}</li>)}</ul>;
}

export function AiReference({ source }: { source: { url: string; git_blob_sha1?: string } }) {
  return <div className="og-v34-reference">
    <a href={source.url} target="_blank" rel="noopener noreferrer">查看官方参考</a>
    <code>{source.url}</code>
    {source.git_blob_sha1 && <small>Git blob SHA-1 <code>{source.git_blob_sha1}</code></small>}
  </div>;
}

export function AiClauseRows({ clauses }: { clauses: AiClauses }) {
  return <div className="og-v34-clauses">{aiClauseFields.map(field => {
    let detail: ReactNode;
    if (field === "verification_checklist") detail = <AiChecklist items={clauses.verification_checklist} />;
    else detail = <p><code>{clauses[field].condition}</code> {clauses[field].note}</p>;
    return <details key={field} data-ai-clause={field}><summary>{clauseNames[field]}</summary>{detail}</details>;
  })}</div>;
}

export function AiEvidenceLocation({ row }: { row: AiLocation & { byte_range?: [number, number] } }) {
  return <div className="og-v34-location">
    <code>{row.locator}</code>
    <div>
      {row.start_line != null && <span>第 {row.start_line}{row.end_line != null && row.end_line !== row.start_line && "–" + row.end_line} 行</span>}
      {row.pointer && <code>{row.pointer}</code>}
      {row.byte_range && <span>字节 [{row.byte_range[0]}, {row.byte_range[1]})</span>}
      {row.sha256 && <span title={row.sha256}>SHA-256 <code>{row.sha256.slice(0, 12)}…</code></span>}
    </div>
    <small>证据 ID <code>{row.evidence_id}</code></small>
  </div>;
}

export function AiEvidenceRow({ row }: { row: AiEvidence }) {
  return <li className="og-v34-evidence">
    <p><strong>{row.source_format}</strong>
      {"field" in row && <> · <code>{row.field}</code> · {String(row.value)}</>}
      {"observed_field" in row && <> · 外部清单观测待核验 · <code>{row.observed_field}</code> · {row.observed_value}</>}
      {"method" in row && " · " + row.method}
    </p>
    <AiEvidenceLocation row={row} />
  </li>;
}
