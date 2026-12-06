import { ComplianceChangeChart } from "../components/ComplianceChangeChart";
import { useEffect, useState, type ReactNode } from 'react';
import { SarifControls } from "../components/SarifInspectorDrawer";
import { Empty, Panel } from '../components/ui';
import {
  complianceComparisonGate, filterComplianceChanges, getComplianceDiff,
  type ComplianceComponent, type ComplianceDiff, type ComplianceFilter, type ComplianceFinding, type ComplianceWaiver,
} from '../services/complianceDiff';
import type { EvidenceRef, HistoryItem } from '../services/scanDiff';

const filters: Record<ComplianceFilter, string> = {
  regressions: '新增与恶化', resolved: '已解决', unchanged: '存量未变', all: '全部',
};
const stateLabel: Record<string, string> = {
  new: '新增', regressed: '恶化', unchanged: '存量未变', resolved: '已解决或减轻',
  added: '新增', removed: '目标未观测到', changed: '变化', activated: '新生效', invalidated: '新失效或忽略',
};
const contextLabel: Record<string, string> = {
  'scan.usage': '用途', 'license_compatibility.target.license': '目标许可证',
  'policy_evaluation.mode': '治理模式', 'policy_evaluation.policy_ref.policy_sha256': '策略摘要',
  'input.scan_mode': '扫描模式',
};
const usageLabel: Record<string, string> = {
  commercial: '商业使用', distributed: '对外分发', modified: '已修改', network_service: '网络服务',
};
const reasonLabel: Record<string, string> = {
  expired: '已到期', status_not_approved: '评估时尚未获批',
  scope_mismatch: '批准范围不匹配', non_waivable_rule: '规则不可豁免',
};
type CompareSide = ComplianceFinding | ComplianceComponent | ComplianceWaiver;
type Entry = { state: string; change: { before: CompareSide | null; after: CompareSide | null } };

function contextValue(value: string | null | Record<string, boolean>) {
  if (!value) return '未指定';
  if (typeof value === 'string') return value;
  const selected = Object.entries(value).filter(([, enabled]) => enabled).map(([key]) => usageLabel[key]);
  return selected.join('、') || '无已勾选用途';
}

function Rows({ entries, title, render }: { entries: Entry[]; title: string; render: (entry: Entry) => ReactNode }) {
  const [limit, setLimit] = useState(30);
  return <section className="og-compliance-section">
    <h3>{title} <span>{entries.length}</span></h3>
    {entries.length === 0 ? <p className="og-compliance-muted">该筛选下无记录。</p> :
      <ul className="og-compliance-rows">{entries.slice(0, limit).map((entry, index) =>
        <li key={index}>{render(entry)}</li>)}</ul>}
    {entries.length > limit && <button type="button" onClick={() => setLimit(value => value + 30)}>
      显示更多（剩余 {entries.length - limit} 项）
    </button>}
  </section>;
}

function subject(value: CompareSide) {
  if ('name' in value && value.name) return value.name;
  if ('licenses' in value && value.licenses) return value.licenses.join(' / ');
  if ('file_path' in value && value.file_path) return value.file_path;
  if ('waiver_id' in value && value.waiver_id) return value.waiver_id;
  if ('rule_id' in value && value.rule_id) return value.rule_id;
  if ('code' in value && value.code) return value.code;
  return '扫描记录';
}

export function ComplianceDiffPanel({ base, target, targetLicense, filter, onFilter, onResource, onEvidence }: {
  base?: HistoryItem; target?: HistoryItem; targetLicense?: string;
  filter: ComplianceFilter;
  onFilter: (value: ComplianceFilter) => void;
  onResource: (scanId: string, resourceId: string) => void;
  onEvidence: (ref: EvidenceRef) => void;
}) {
  const gate = complianceComparisonGate(base, target);
  const baseId = base?.scan_id;
  const targetId = target?.scan_id;
  const [diff, setDiff] = useState<ComplianceDiff | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (gate || !baseId || !targetId) return;
    const controller = new AbortController();
    setDiff(null);
    setError('');
    void getComplianceDiff(baseId, targetId, { targetLicense }, controller.signal).then(
      value => { if (!controller.signal.aborted) setDiff(value); },
      failure => { if (!controller.signal.aborted) setError(String(failure.message ?? failure)); },
    );
    return () => controller.abort();
  }, [baseId, targetId, targetLicense, gate, attempt]);

  const visible = diff?.base_scan.scan_id === baseId && diff?.target_scan.scan_id === targetId ? diff : null;
  const renderSide = (value: CompareSide | null, scanId: string, label: string) => {
    if (!value) return <div><span>{label}</span><p>无对应记录</p></div>;
    const scope = 'manifest_path' in value && value.manifest_path
      || 'root_dir' in value && value.root_dir || 'file_path' in value && value.file_path;
    const reason = 'reason_code' in value ? reasonLabel[value.reason_code ?? ''] : null;
    const status = 'status' in value ? value.status === 'applied' ? '已生效' : value.status === 'ignored' ? '已忽略' : value.status : null;
    const evidence = 'evidence_ids' in value ? value.evidence_ids ?? [] : [];
    const resourceId = 'resource_id' in value ? value.resource_id : null;
    return <div className="og-wrap">
      <span>{label}</span>
      <p>{[status, 'version' in value ? value.version : null, 'declared_license' in value ? value.declared_license : null,
        'license_id' in value ? value.license_id : null].filter(Boolean).join(' · ') || '已记录'}</p>
      {scope && <p>{scope}</p>}
      {'rule_id' in value && value.rule_id && <p>规则 {value.rule_id}</p>}
      {'declaration_version' in value && value.declaration_version && <p>声明 {value.declaration_version}</p>}
      {'lock_version' in value && value.lock_version && <p>锁定 {value.lock_version}</p>}
      {'stage' in value && value.stage && <p>阶段 {value.stage}</p>}
      {'waiver_id' in value && value.waiver_id && <p>豁免 {value.waiver_id}</p>}
      {'expires_at' in value && value.expires_at && <p>到期 {value.expires_at}</p>}
      {reason && <p>{reason}</p>}
      {(resourceId || evidence.length > 0) && <div className="og-actions">
        {resourceId && <button type="button" onClick={() => onResource(scanId, resourceId)}>查看资源</button>}
        {evidence.map((id, index) => <button type="button" key={id} title={id}
          onClick={() => onEvidence({ namespace: 'scan', scan_id: scanId, evidence_id: id })}>证据 {index + 1}</button>)}
      </div>}
    </div>;
  };

  if (gate || !visible) return <Panel title="跨次合规与策略差异">
    {gate ? <Empty title="等待选择扫描" detail={gate} /> : error ?
      <Empty title="合规对比读取失败" detail={error}><button onClick={() => setAttempt(value => value + 1)}>重试</button></Empty> :
      <p role="status">正在读取合规对比…</p>}
  </Panel>;

  const render = ({ state, change: { before, after } }: Entry) => {
    const regression = before && after && 'status' in before && 'status' in after
      && before.status === 'WAIVED' && after.status === 'BLOCKED';
    return <article className={regression ? 'og-compliance-regression' : ''}>
      <header><strong className="og-wrap">{subject((after ?? before)!)}</strong>
        <span>{regression ? 'WAIVED → BLOCKED' : stateLabel[state]}</span></header>
      <div className="og-compliance-sides">
        {renderSide(before, visible.base_scan.scan_id, '基准')}
        {renderSide(after, visible.target_scan.scan_id, '目标')}
      </div>
    </article>;
  };

  const summaries = [
    ['新增或恶化阻断', visible.summary.new_blocked], ['新增或恶化不兼容', visible.summary.new_incompatible],
    ['豁免失效转阻断', visible.summary.waiver_regressions], ['新增或升级 Copyleft', visible.summary.new_copyleft],
    ['已解决或减轻', visible.summary.resolved],
    ['覆盖度', visible.coverage.status_regression ? '退化' : visible.coverage.target_complete ? '目标完整' : '目标部分完整'],
  ] as const;
  const find = (v: ComplianceDiff['conflicts']) => filterComplianceChanges(v, filter);
  const sections: [string, Entry[]][] = [
    ['组织策略', [...find(visible.policy_evaluation.component_decisions), ...find(visible.policy_evaluation.pairwise_decisions),
                   ...find(visible.policy_evaluation.non_waivable_blocks)]],
    ['豁免变化', filterComplianceChanges(visible.policy_evaluation.waiver_changes, filter)],
    ['许可证兼容性', [...find(visible.license_compatibility.target_assessments), ...find(visible.license_compatibility.pairwise_conflicts)]],
    ['Copyleft 和版本冲突', [...find(visible.copyleft_findings), ...find(visible.conflicts)]],
    ['根许可证与扫描诊断', [...find(visible.root_license_checks), ...find(visible.diagnostics)]],
    ['组件清单', filterComplianceChanges(visible.components, filter)],
  ];
  return <Panel title="跨次合规与策略差异">
    <div className="og-compliance">
      <ComplianceChangeChart diff={visible} />
      <SarifControls key={JSON.stringify([targetId, baseId, targetLicense])} scanId={visible.target_scan.scan_id}
        baseScanId={visible.base_scan.scan_id} targetLicense={targetLicense} />
      <div className="og-compliance-boundary">
        <strong>{visible.identity_relation === 'same_project' ? '同项目对比' : '跨快照对比'}</strong>
        <p>{visible.boundary_notice}</p>
      </div>
      {visible.context_warnings.length > 0 && <aside className="og-compliance-context" role="status">
        <strong>比较前提发生变化</strong>
        <ul>{visible.context_warnings.map(row => <li key={row.field} className="og-wrap">
          {contextLabel[row.field]}：{contextValue(row.baseline)} → {contextValue(row.current)}
        </li>)}</ul>
      </aside>}
      <dl className="og-compliance-summary">{summaries.map(([label, value]) =>
        <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      <div className="og-compliance-filters" role="group" aria-label="合规变化筛选">
        {Object.entries(filters).map(([key, label]) => <button type="button" key={key} aria-pressed={key === filter}
          onClick={() => onFilter(key as ComplianceFilter)}>{label}</button>)}
      </div>
      {sections.map(([title, entries]) => <Rows key={title + filter} title={title} entries={entries} render={render} />)}
    </div>
  </Panel>;
}
