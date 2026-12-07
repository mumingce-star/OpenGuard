import { useEffect, useState } from "react";
import { readPolicyAudit, type PolicyAuditEvent, type PolicyAuditKind } from "../services/policyGovernance";
import { ApiError } from "../services/scans";
import type { WorkbenchPage } from "../services/workbenchWire";
import { LoadingDots, ReadFailure } from "./ui";

const limits = [5, 20, 50];
const kinds = [
  ["", "全部"], ["policy_version", "策略版本"], ["policy_activation", "激活变更"], ["waiver_event", "豁免事件"],
] as const;
const labels: Record<PolicyAuditEvent["action"], string> = {
  CREATE_VERSION: "创建策略版本", ACTIVATE: "激活策略", DEACTIVATE: "停用策略",
  REQUEST: "申请豁免", APPROVE: "批准豁免", REJECT: "拒绝豁免", REVOKE: "撤回豁免",
};

export function PolicyAuditTimeline({ revision }: { revision: number }) {
  const [kind, setKind] = useState<PolicyAuditKind | "">("");
  const [limit, setLimit] = useState(limits[0]);
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [page, setPage] = useState<WorkbenchPage<PolicyAuditEvent>>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setPage(undefined);
    setError("");
    void readPolicyAudit(kind, offset, limit, controller.signal).then(
      value => { if (!controller.signal.aborted) setPage(value); },
      failure => {
        if (controller.signal.aborted) return;
        setError(failure instanceof ApiError && failure.code === "policy_storage_unavailable"
          ? "策略存储或审计序列无法核验，当前不展示事件。"
          : failure instanceof Error ? failure.message : "无法读取审计事件。");
      },
    );
    return () => controller.abort();
  }, [revision, kind, offset, limit, attempt]);

  return <section className="og-policy-section" aria-label="策略与豁免审计时间线">
    <h4>策略与豁免审计时间线</h4>
    <div className="og-v32-fields">
      <label className="og-field">事件类型<select value={kind} onChange={event => {
        setKind(event.target.value as PolicyAuditKind | ""); setOffset(0);
      }}>{kinds.map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      <label className="og-field">每页事件数<select value={limit} onChange={event => {
        setLimit(Number(event.target.value)); setOffset(0);
      }}>{limits.map(size => <option key={size}>{size}</option>)}</select></label>
    </div>
    {error ? <ReadFailure title="审计时间线读取失败" error={error} retry={() => setAttempt(value => value + 1)} /> : !page
      ? <LoadingDots label="正在核验并读取审计事件…" /> : <>
        <p>当前种类共 {page.total} 项。摘要指纹来自已核验源记录。</p>
        <ol className="og-v32-audit">{page.items.map(event => <li key={event.event_id}>
          <header><strong>{labels[event.action]}</strong><time dateTime={event.occurred_at}>{event.occurred_at} UTC</time></header>
          <p>{event.actor} · {event.target_label ?? event.target_id ?? "未标记对象"}</p>
          <p>{event.summary}</p>
          <small>SHA-256 <code title={event.digest_sha256}>{event.digest_sha256.slice(0, 12)}…</code></small>
        </li>)}</ol>
        {!page.items.length && <p>当前筛选未返回审计事件。</p>}
        <nav className="og-actions" aria-label="审计分页">
          <button type="button" disabled={!offset} onClick={() => setOffset(value => Math.max(0, value - limit))}>审计上一页</button>
          <button type="button" disabled={!page.has_more} onClick={() => setOffset(value => value + limit)}>审计下一页</button>
        </nav>
      </>}
  </section>;
}
