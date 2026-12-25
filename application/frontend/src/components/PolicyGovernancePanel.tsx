import { useCallback, useEffect, useRef, useState } from 'react';
import { EvidenceIds, ScanEvidenceDrawer } from "./ScanEvidenceDrawer";
import { PolicyRuleEditor } from "./PolicyRuleEditor";
import { PolicyAuditTimeline } from "./PolicyAuditTimeline";
import { saveWorkbenchAttachment } from "../services/workbenchAttachment";
import type { FormEvent } from 'react';
import type { Scan } from '../types/domain';
import { compatibilityStatusLabels } from '../services/licenseCompatibility';
import {
  activatePolicy, createPolicy, createWaiver, decideWaiver, evaluationFailed, evaluationLoading,
  exportPolicyJson, exportWaivers, readPolicyData, waiverScopeFor,
  type PolicyEvaluation, type PolicyRegistry, type WaiverChoice, type WaiverRecord,
  type WaiverRegistry, type WaiverScope,
} from '../services/policyGovernance';
import { download, Panel, useNotice } from './ui';
import './PolicyGovernancePanel.css';

const decisionNames = { PASS: '通过', BLOCKED: '阻断', WAIVED: '已豁免', REVIEW_REQUIRED: '待复核', UNKNOWN: '未知' };
const stateNames = { PENDING: '待审批', APPROVED: '已批准', REJECTED: '已拒绝', REVOKED: '已撤回', EXPIRED: '已过期' };
const actionNames = { REQUEST: '申请', APPROVE: '批准', REJECT: '拒绝', REVOKE: '撤回' };
const usageNames = { commercial: '商业用途', distributed: '对外分发', modified: '源码修改', network_service: '网络服务' };
type Mutate = (action: () => Promise<unknown>, success: string) => Promise<boolean>;
type GovernanceData = Awaited<ReturnType<typeof readPolicyData>>;

function message(error: unknown) {
  return error instanceof Error ? error.message : '请求未完成，请重试。';
}
function usageText(usage: WaiverScope['usage']) {
  return (Object.keys(usageNames) as Array<keyof typeof usageNames>)
    .filter(key => usage[key]).map(key => usageNames[key]).join('、') || '未声明特殊用途';
}
function Badge({ value }: { value: keyof typeof decisionNames }) {
  return <span className={'og-policy-status is-' + value.toLowerCase()}>{decisionNames[value]}</span>;
}

function Policies({ data, busy, change }: { data: PolicyRegistry; busy: boolean; change: Mutate }) {
  const [actor, setActor] = useState('');
  const [chosen, setChosen] = useState('');
  const [exporting, setExporting] = useState(false);
  const [exportScope, setExportScope] = useState("all");
  const [exportError, setExportError] = useState("");
  const exportController = useRef<AbortController>(null);
  useEffect(() => () => exportController.current?.abort(), []);
  const selected = data.versions.find(v => v.version_id === chosen)
    ?? data.versions.find(v => v.is_active) ?? data.versions[0];

  async function save(source: string) {
    await change(async () => {
      const saved = await createPolicy(source, actor.trim());
      setChosen(saved.version_id);
    }, '策略版本已保存，可核对内容后激活。');
  }
  async function savePolicyExport() {
    if (exportController.current) return;
    const controller = new AbortController();
    exportController.current = controller;
    setExporting(true);
    setExportError("");
    try {
      const result = await exportPolicyJson(exportScope === "selected" ? selected?.version_id : undefined, controller.signal);
      if (!controller.signal.aborted) saveWorkbenchAttachment(result, "openguard-policy-export.json");
    } catch (failure) {
      if (!controller.signal.aborted) setExportError(message(failure));
    } finally {
      exportController.current = null;
      if (!controller.signal.aborted) setExporting(false);
    }
  }
  return <section className="og-policy-section" aria-label="策略版本管理">
    <h4>策略版本</h4>
    <div className="og-policy-controls">
      <label className="og-field">导出范围<select value={exportScope} onChange={event => setExportScope(event.target.value)}>
        <option value="all">全部策略版本</option>
        {selected && <option value="selected">仅所选策略版本</option>}
      </select></label>
      <button type="button" disabled={exporting || busy} onClick={() => void savePolicyExport()}>导出策略 JSON</button>
    </div>
    {exportError && <p role="alert">{exportError}</p>}
    <label className="og-field">操作人
      <input value={actor} onChange={e => setActor(e.target.value)} maxLength={80} autoComplete="off" />
    </label>
    {selected ? <>
      <div className="og-policy-controls">
        <label className="og-field">策略版本
          <select value={selected.version_id} onChange={e => setChosen(e.target.value)}>
            {data.versions.map(v => <option value={v.version_id} key={v.version_id}>
              {v.name} · {v.version}{v.is_active ? '（已激活）' : ''}
            </option>)}
          </select>
        </label>
        <button type="button" disabled={busy || selected.is_active || !actor.trim()}
          onClick={() => void change(() => activatePolicy(selected.version_id, actor.trim()), '已切换活动策略。')}>激活所选版本</button>
        <button type="button" disabled={busy || !data.active_version_id || !actor.trim()}
          onClick={() => void change(() => activatePolicy(null, actor.trim()), '已停用活动策略。')}>停用策略</button>
      </div>
      <details key={selected.version_id}>
        <summary>查看版本内容与摘要</summary>
        <p>登记人 {selected.created_by} · {selected.created_at}</p>
        <p>SHA-256 <code>{selected.policy_sha256}</code></p>
        <pre>{JSON.stringify(selected.policy, null, 2)}</pre>
      </details>
    </> : <p className="og-muted">本账号尚无策略版本。</p>}
    <details>
      <summary>新建策略版本</summary>
      <PolicyRuleEditor busy={busy} canSave={!!actor.trim()} save={source => void save(source)} />
    </details>
  </section>;
}

export function PolicyEvaluationView({ report, onApply, busy, openEvidence }: {
  report: PolicyEvaluation; onApply: (scope: WaiverScope) => void; busy: boolean; openEvidence?: (id: string) => void;
}) {
  return <section className="og-policy-section" aria-label="当前扫描策略评估">
    <div className="og-policy-heading"><h4>当前扫描策略评估</h4>
      <strong data-policy-overall={report.overall_decision}><Badge value={report.overall_decision} /></strong></div>
    <p>{report.policy_ref ? report.policy_ref.name + ' · ' + report.policy_ref.version : '无活动策略'}
      {' · '}{usageText(report.usage)}</p>
    {!!report.non_waivable_blocks.length && <ul className="og-policy-blocks" aria-label="不可豁免项">
      {report.non_waivable_blocks.map((b, i) => <li key={i}><strong>不可豁免</strong> <code>{b.code}</code>
        <p>{b.rationale}</p>{b.file_path && <code>{b.file_path}</code>}</li>)}
    </ul>}
    {!!report.ai_asset_decisions?.length && <section className="og-v34-policy-data" aria-label="AI 资产策略判定">
      <h4>AI 资产策略判定</h4>
      <ul className="og-policy-list">{report.ai_asset_decisions.map(row => <li key={row.resource_id}
        data-ai-policy-resource={row.resource_id} data-ai-policy-decision={row.decision}>
        <div className="og-policy-heading"><strong>{row.name} · {row.asset_type === "model" ? "模型" : "数据集"}</strong>
          <Badge value={row.decision} /></div>
        <p>规范许可 <code>{row.declared_license}</code> · 原始风险 <code>{row.baseline_risk}</code></p>
        <p>{row.rationale}</p>
        {row.block_codes.length > 0 && <ul className="og-policy-blocks" aria-label="AI 策略阻断原因">
          {row.block_codes.map(code => <li key={code}><code>{code}</code>
            {code === "AI_LICENSE_CONFLICT" ? " · 不可豁免" : code === "AI_ASSET_POLICY_DENY" ? " · 组织策略阻断" : ""}
          </li>)}
        </ul>}
        {row.matched_rule_ids.length > 0 && <p>命中规则 {row.matched_rule_ids.map(id => <code key={id}>{id}{" "}</code>)}</p>}
      </li>)}</ul>
    </section>}
    {!!report.source_header_decisions?.length && <section className="og-v34-policy-data" aria-label="源码文件头策略判定">
      <h4>源码文件头策略判定</h4>
      <ul className="og-policy-list">{report.source_header_decisions.map(row => <li key={row.locator}
        data-source-header-policy-locator={row.locator} data-source-header-policy-decision={row.decision}>
        <div className="og-policy-heading"><strong><code>{row.locator}</code> · {row.status}</strong>
          <Badge value={row.decision} /></div>
        <p>解析许可 <code>{row.declared_license ?? "未解析"}</code></p>
        <p>{row.rationale}</p>
        {row.block_codes.length > 0 && <ul className="og-policy-blocks" aria-label="源码文件头策略阻断原因">
          {row.block_codes.map(code => <li key={code}><code>{code}</code>
            {code === "SOURCE_HEADER_CONFLICT" ? " · 不可豁免" : code === "SOURCE_HEADER_POLICY_DENY" ? " · 组织策略阻断" : ""}
          </li>)}
        </ul>}
        {row.matched_rule_ids.length > 0 && <p>命中规则 {row.matched_rule_ids.map(id => <code key={id}>{id}{" "}</code>)}</p>}
      </li>)}</ul>
    </section>}
    {!!report.container_decisions?.length && <section className="og-v34-policy-data" aria-label="容器合规策略判定">
      <h4>容器合规策略判定</h4>
      <ul className="og-policy-list">{report.container_decisions.map(row => <li key={row.image_id}
        data-container-policy-image={row.image_id} data-container-policy-decision={row.decision}>
        <div className="og-policy-heading"><strong><code>{row.image_ref}</code> · {row.manifest_path}（{row.stage_or_service}）</strong>
          <Badge value={row.decision} /></div>
        <p>基础镜像家族 <code>{row.base_family}</code> · 原始风险 <code>{row.baseline_risk}</code></p>
        <p>{row.rationale}</p>
        {row.block_codes.length > 0 && <ul className="og-policy-blocks" aria-label="容器策略阻断原因">
          {row.block_codes.map(code => <li key={code}><code>{code}</code>
            {code === "CONTAINER_POLICY_DENY" ? " · 组织策略阻断" : ""}
          </li>)}
        </ul>}
        {row.matched_rule_ids.length > 0 && <p>命中规则 {row.matched_rule_ids.map(id => <code key={id}>{id}{" "}</code>)}</p>}
      </li>)}</ul>
    </section>}
    {report.component_decisions.length ? <ul className="og-policy-list">
      {report.component_decisions.map(row => {
        const scope = waiverScopeFor(row, report.usage);
        const blocked = report.non_waivable_blocks.some(b => b.resource_id === row.resource_id);
        return <li key={row.resource_id} data-policy-resource={row.resource_id} data-policy-decision={row.decision}>
          <div className="og-policy-heading">
            <strong>{row.name} <small>{row.version ?? '版本未知'}</small></strong>
            <Badge value={row.decision} />
          </div>
          <p>{row.ecosystem} · {row.declared_license ?? '许可证未声明'} · 原始兼容判定：{compatibilityStatusLabels[row.baseline_status]}</p>
          <details>
            <summary>规则与证据</summary>
            <p>原规则 <code>{row.baseline_rule_id}</code> · {row.baseline_rationale}</p>
            <p>策略规则 <code>{row.policy_rule_id}</code> · {row.policy_rationale}</p>
            <p>豁免前：{decisionNames[row.pre_waiver_decision]}</p>
            <EvidenceIds ids={row.evidence_ids} open={openEvidence} />
            {row.waiver && <p>批准人 {row.waiver.approver} · 到期 {row.waiver.expires_at} · {row.waiver.reason}</p>}
          </details>
          {scope && !blocked && <button type="button" disabled={busy} onClick={() => onApply(scope)}>申请豁免</button>}
        </li>;
      })}
    </ul> : <p className="og-muted">该扫描未发现可评估的依赖组件。</p>}
    {!!report.pairwise_decisions.length && <details>
      <summary>依赖间规则（{report.pairwise_decisions.length}）</summary>
      <ul>{report.pairwise_decisions.map((p, i) => <li key={i}>
        <code>{p.license_a}</code> ↔ <code>{p.license_b}</code> · <Badge value={p.decision} />
        <p>{p.rule_id} · {p.rationale}</p>
        <EvidenceIds ids={[...p.components_a, ...p.components_b].flatMap(component => component.evidence_ids)} open={openEvidence} />
      </li>)}</ul>
    </details>}
    {!!report.ignored_waivers.length && <details>
      <summary>未适用的豁免（{report.ignored_waivers.length}）</summary>
      <ul>{report.ignored_waivers.map(w => <li key={w.waiver_id}>{w.waiver_id} · {w.detail}</li>)}</ul>
    </details>}
  </section>;
}

function WaiverForm({ scope, scanId, busy, change, close }: {
  scope: WaiverScope; scanId: string; busy: boolean; change: Mutate; close: () => void;
}) {
  const [requester, setRequester] = useState('');
  const [reason, setReason] = useState('');
  const [expiry, setExpiry] = useState('');
  async function submit(event: FormEvent) {
    event.preventDefault();
    const ok = await change(async () => {
      const until = new Date(expiry).getTime();
      const now = Date.now();
      if (!Number.isFinite(until) || until <= now || until - now > 365 * 86400000) throw new Error('请选择未来 365 天内的到期时间。');
      return createWaiver(scanId, scope, requester.trim(), reason.trim(), new Date(until).toISOString());
    }, '豁免申请已登记，等待审批。');
    if (ok) close();
  }
  return <form className="og-policy-form og-policy-application" onSubmit={submit}>
    <h4>豁免申请</h4>
    <p>{scope.ecosystem} · <strong>{scope.name}@{scope.version}</strong> · {scope.declared_license}
      {' · '}<code>{scope.rule_id}</code> · {usageText(scope.usage)}</p>
    <label className="og-field">申请人<input required maxLength={80} value={requester} onChange={e => setRequester(e.target.value)} /></label>
    <label className="og-field">申请理由<textarea required rows={2} maxLength={1000} value={reason} onChange={e => setReason(e.target.value)} /></label>
    <label className="og-field">到期时间<input required type="datetime-local" value={expiry} onChange={e => setExpiry(e.target.value)} /></label>
    <div className="og-policy-controls"><button type="submit" disabled={busy || !requester.trim() || !reason.trim() || !expiry}>提交豁免申请</button>
      <button type="button" disabled={busy} onClick={close}>取消申请</button></div>
  </form>;
}

function WaiverRow({ row, busy, change }: { row: WaiverRecord; busy: boolean; change: Mutate }) {
  const [actor, setActor] = useState('');
  const [comment, setComment] = useState('');
  const available: WaiverChoice[] = row.status === 'PENDING' ? ['APPROVE', 'REJECT', 'REVOKE']
    : row.status === 'APPROVED' ? ['REVOKE'] : [];
  async function decide(choice: WaiverChoice) {
    const ok = await change(() => decideWaiver(row.waiver_id, choice, actor.trim(), comment.trim()), '已追加审批事件。');
    if (ok) setComment('');
  }
  return <li data-waiver-id={row.waiver_id} data-waiver-status={row.status}>
    <div className="og-policy-heading"><strong>{row.scope.name}@{row.scope.version}</strong><span>{stateNames[row.status]}</span></div>
    <p>{row.reason} · 到期 {row.expires_at}</p>
    <details>
      <summary>详情与审批记录</summary>
      <p>申请人 {row.requester} · {row.scope.ecosystem} · {row.scope.declared_license} · <code>{row.scope.rule_id}</code> · {usageText(row.scope.usage)}</p>
      {row.scan_id && <p>申请扫描 <code>{row.scan_id}</code></p>}
      <ol className="og-policy-events">{row.events.map(e => <li key={e.seq}>
        <strong>{e.seq}. {actionNames[e.action]}</strong> · {e.actor} · <time>{e.occurred_at}</time>
        <p>{e.comment}</p><small>SHA-256 <code>{e.event_sha256}</code></small>
      </li>)}</ol>
      {!!available.length && <div className="og-policy-form">
        <label className="og-field">审批人<input maxLength={80} value={actor} onChange={e => setActor(e.target.value)} /></label>
        <label className="og-field">决策说明<input maxLength={1000} value={comment} onChange={e => setComment(e.target.value)} /></label>
        <div className="og-policy-controls">{available.map(action => <button type="button" key={action}
          disabled={busy || !actor.trim() || !comment.trim()} onClick={() => void decide(action)}>{actionNames[action]}</button>)}</div>
      </div>}
    </details>
  </li>;
}

function Governance({ scan }: { scan: Scan }) {
  const scanId = scan.id;
  const [evidence, setEvidence] = useState("");
  const [auditRevision, setAuditRevision] = useState(0);
  const [registries, setRegistries] = useState<{ policies: PolicyRegistry; waivers: WaiverRegistry } | null>(null);
  const [state, setState] = useState<ReturnType<typeof evaluationLoading>>({ evaluation: null, loading: true, error: null });
  const [binding, setBinding] = useState<WaiverScope | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const active = useRef<AbortController | null>(null);
  const exportRequest = useRef<AbortController | null>(null);
  const alive = useRef(true);
  const writing = useRef(false);
  const notice = useNotice();

  const load = useCallback(async () => {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    setState(evaluationLoading);
    try {
      const result: GovernanceData = await readPolicyData(scanId, controller.signal);
      if (controller.signal.aborted) return;
      setRegistries({ policies: result.policies, waivers: result.waivers });
      setBinding(previous => previous && result.evaluation.component_decisions.some(row => {
        const current = waiverScopeFor(row, result.evaluation.usage);
        return current && JSON.stringify(current) === JSON.stringify(previous) &&
          !result.evaluation.non_waivable_blocks.some(block => block.resource_id === row.resource_id);
      }) ? previous : null);
      setState({ evaluation: result.evaluation, loading: false, error: null });
    } catch (error) {
      if (controller.signal.aborted) return;
      setRegistries(null);
      setBinding(null);
      setState(prev => evaluationFailed(prev, message(error)));
    }
  }, [scanId]);

  useEffect(() => {
    alive.current = true;
    void load();
    return () => { alive.current = false; active.current?.abort(); exportRequest.current?.abort(); };
  }, [load]);

  const change: Mutate = async (operation, success) => {
    if (writing.current) return false;
    writing.current = true;
    setBusy(true);
    setActionError(null);
    setState(evaluationLoading);
    try {
      await operation();
      if (alive.current) {
        notice(success);
        setAuditRevision(value => value + 1);
      }
      return true;
    } catch (error) {
      if (alive.current) setActionError(message(error));
      return false;
    } finally {
      if (alive.current) await load();
      writing.current = false;
      if (alive.current) setBusy(false);
    }
  };
  async function saveExport() {
    if (exportRequest.current) return;
    const controller = new AbortController();
    exportRequest.current = controller;
    try {
      const raw = await exportWaivers(controller.signal);
      if (alive.current) download('openguard-waivers.json', raw, 'application/json;charset=utf-8', notice);
    } catch (error) {
      if (!controller.signal.aborted && alive.current) setActionError(message(error));
    } finally { exportRequest.current = null; }
  }

  const pending = busy || state.loading;
  return <section className="og-policy-panel" aria-label="组织策略与豁免治理" data-policy-governance>
    <Panel title="组织策略与豁免治理" action={<button type="button" disabled={pending} onClick={() => void load()}>刷新评估</button>}>
      {actionError && <p className="og-policy-alert" role="alert">{actionError}</p>}
      {state.error && <p className="og-policy-alert" role="alert">{state.error}</p>}
      {state.loading && <p role="status" className="og-policy-message">正在读取策略与豁免…</p>}
      {registries && <Policies data={registries.policies} busy={pending} change={change} />}
      {state.evaluation && <PolicyEvaluationView report={state.evaluation} busy={pending} onApply={setBinding} openEvidence={setEvidence} />}
      {binding && <WaiverForm key={JSON.stringify(binding)} scope={binding} scanId={scanId} busy={pending}
        change={change} close={() => setBinding(null)} />}
      {registries && <section className="og-policy-section" aria-label="豁免审批">
        <div className="og-policy-heading"><h4>豁免审批（{registries.waivers.total}）</h4>
          <button type="button" disabled={pending} onClick={() => void saveExport()}>导出豁免 JSON</button></div>
        {registries.waivers.items.length ? <ul className="og-policy-list">{registries.waivers.items.map(row =>
          <WaiverRow key={row.waiver_id} row={row} busy={pending} change={change} />)}</ul>
          : <p className="og-muted">本账号暂无豁免申请。</p>}
      </section>}
      <PolicyAuditTimeline revision={auditRevision} />
      {evidence && <ScanEvidenceDrawer scan={scan} id={evidence} close={() => setEvidence("")} />}
    </Panel>
  </section>;
}

export function PolicyGovernancePanel({ scan }: { scan: Scan }) {
  if (scan.mode !== 'api' || !['completed', 'partial'].includes(scan.status)) return null;
  return <Governance key={JSON.stringify([scan.id, scan.revision, scan.finishedAt])} scan={scan} />;
}
