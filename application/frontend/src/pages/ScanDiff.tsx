import { useEffect, useState } from 'react';
import { defaultTargets } from "../services/licenseCompatibility";
import type { Mode } from '../types/domain';
import { complianceFilter, currentResultReturnPath, resultReturnPath, scanPath } from '../hooks/useRoute';
import { ComplianceDiffPanel } from './ComplianceDiffPanel';
import { Dialog, Empty, Header, LoadingDots, Panel, ReadFailure } from '../components/ui';
import { comparisonGate, getDiffEvidence, getScanDiff, listAllHistory, resourceSlice, type EvidenceDetail, type EvidenceRef, type FactChange, type HistoryItem, type ResourceChange, type ScanDiff } from '../services/scanDiff';

const shown = (value: string | null | undefined) => value === null || value === undefined || value === '' ? '未获取' : value;
const statusText: Record<string, string> = { queued: '排队中', running: '扫描中', completed: '扫描完成', partial: '部分完成', failed: '失败', cancelled: '已取消' };
const kindText: Record<ResourceChange['kind'], string> = { added: '新增', not_observed_in_target: '目标扫描未观测到', changed: '变化', ambiguous: '匹配不确定', unmatched: '未匹配' };
const evidenceStatus: Record<string, string> = { unknown: '未知', pending: '待核验', verified: '已核验' };
const verificationShown = (value: string | null) => value && evidenceStatus[value] ? evidenceStatus[value] : shown(value);

export function ScanDiff({ targetId, mode, query, go, updateQuery }: {
  targetId: string; mode: Mode; query: URLSearchParams;
  go: (url: string) => void; updateQuery: (name: string, value: string) => void;
}) {
  const baseId = query.get('base') ?? '';
  const targetLicense = defaultTargets.find(value => value === query.get('target_license'));
  const filter = complianceFilter(query);
  const pageParam = Number(query.get('facts_page') ?? '0');
  const page = Number.isSafeInteger(pageParam) && pageParam >= 0 ? pageParam : 0;
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [historyState, setHistoryState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [historyError, setHistoryError] = useState('');
  const [historyAttempt, setHistoryAttempt] = useState(0);
  const [diff, setDiff] = useState<ScanDiff | null>(null);
  const [diffState, setDiffState] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle');
  const [diffError, setDiffError] = useState('');
  const [diffAttempt, setDiffAttempt] = useState(0);
  const [evidenceRef, setEvidenceRef] = useState<EvidenceRef | null>(null);
  const [evidence, setEvidence] = useState<EvidenceDetail | null>(null);
  const [evidenceError, setEvidenceError] = useState('');
  const [evidenceAttempt, setEvidenceAttempt] = useState(0);
  useEffect(() => {
    if (mode !== 'api') return;
    const controller = new AbortController();
    setHistoryState('loading');
    listAllHistory(controller.signal).then(items => { if (!controller.signal.aborted) { setHistory(items); setHistoryState('ready'); } }, error => { if (!controller.signal.aborted) { setHistoryError(String(error.message ?? error)); setHistoryState('error'); } });
    return () => controller.abort();
  }, [mode, historyAttempt]);
  const base = history.find(item => item.scan_id === baseId);
  const target = history.find(item => item.scan_id === targetId);
  const gate = comparisonGate(base, target);
  useEffect(() => {
    setDiff(null);
    setEvidenceRef(null);
    if (mode !== 'api' || historyState !== 'ready' || gate) { setDiffState('idle'); return; }
    const controller = new AbortController();
    setDiffState('loading');
    getScanDiff(baseId, targetId, controller.signal).then(value => { if (!controller.signal.aborted) { setDiff(value); setDiffState('ready'); } }, error => { if (!controller.signal.aborted) { setDiffError(String(error.message ?? error)); setDiffState('error'); } });
    return () => controller.abort();
  }, [mode, historyState, gate, baseId, targetId, diffAttempt]);
  useEffect(() => {
    if (!evidenceRef) return;
    const controller = new AbortController();
    setEvidence(null); setEvidenceError('');
    getDiffEvidence(evidenceRef, controller.signal).then(value => { if (!controller.signal.aborted) setEvidence(value); }, error => { if (!controller.signal.aborted) setEvidenceError(String(error.message ?? error)); });
    return () => controller.abort();
  }, [evidenceRef, evidenceAttempt]);
  const navigate = (id: string, section: 'progress' | 'resources' | 'risks' | 'assessment', extra?: string) => {
    const q = new URLSearchParams();
    if (section === 'resources' && extra) q.set('resource_id', extra);
    if (section === 'assessment' && extra) q.set('assessment_id', extra);
    const from = currentResultReturnPath(id, 'api');
    if (from) q.set('from', from);
    go(scanPath(id, section, 'api', q, section === 'risks' ? extra : undefined));
  };
  const choose = (nextBase: string, nextTarget: string) => {
    const q = new URLSearchParams();
    if (nextBase) q.set('base', nextBase);
    if (targetLicense) q.set('target_license', targetLicense);
    const from = resultReturnPath(query.get('from'), nextTarget, mode);
    if (from) q.set('from', from);
    go(scanPath(nextTarget, 'diff', 'api', q));
  };
  const evidenceButtons = (refs: EvidenceRef[]) => refs.length ? <div className="og-diff-evidence">证据：{refs.map((ref, index) => <button type="button" key={`${ref.scan_id}:${ref.evidence_id}:${index}`} onClick={() => setEvidenceRef(ref)}>{ref.evidence_id} ↗</button>)}</div> : <p>证据：未获取</p>;
  const facts = (title: string, rows: FactChange[], caption: string) => <Panel title={`${title} · ${rows.length}`} caption={caption}>{rows.length ? <div className="og-diff-list">{rows.map((row, index) => <article className="og-diff-row" key={`${row.path}:${index}`}><strong className="og-wrap">{row.path}</strong><p>基准：{title === '核验状态变化' ? verificationShown(row.before) : shown(row.before)} → 目标：{title === '核验状态变化' ? verificationShown(row.after) : shown(row.after)}</p><p>来源 ID：{row.source_ids_before.length ? row.source_ids_before.join('、') : '未获取'} → {row.source_ids_after.length ? row.source_ids_after.join('、') : '未获取'}</p>{evidenceButtons(row.evidence_refs)}{title === 'Finding 变化' && <div className="og-actions">{row.source_ids_before.map(id => <button key={`base:${id}`} onClick={() => navigate(baseId, 'risks', id)}>基准 Finding {id} ↗</button>)}{row.source_ids_after.map(id => <button key={`target:${id}`} onClick={() => navigate(targetId, 'risks', id)}>目标 Finding {id} ↗</button>)}</div>}</article>)}</div> : <Empty title="接口未返回此维度的变化" detail="本次对比未列出这类变化。请结合两次扫描的覆盖范围核对。" />}</Panel>;
  return <div className="og-diff">
    <Header title="扫描差异" eyebrow="SCAN DIFF / READ ONLY" description="对照两次扫描的合规风险、策略判定及可核查证据。" />
    {mode !== 'api' ? <Empty title="差异页面仅支持真实接口模式" detail="演示数据不用于正式扫描对比。" /> : historyState === 'loading' ? <LoadingDots label="正在读取真实扫描历史…" /> : historyState === 'error' ?
        <ReadFailure title="历史读取失败" error={historyError} retry={() => setHistoryAttempt(v => v + 1)} /> :
        !history.length ? <Empty title="没有可对比的扫描历史" detail="已有的已完成或部分完成扫描会出现在这里。" /> : <>
      <Panel title="选择两次扫描" caption="base 与 target 保存在 URL；只读取后端数据，不触发扫描或评估。"><div className="og-diff-selectors"><label>基准扫描<select aria-label="基准扫描" value={baseId} onChange={event => choose(event.target.value, targetId)}><option value="">请选择</option>{history.map(item => <option value={item.scan_id} key={item.scan_id}>{item.scan_id} · {shown(item.revision)} · {statusText[item.status]}</option>)}</select></label><label>目标扫描<select aria-label="目标扫描" value={target ? targetId : ''} onChange={event => choose(baseId, event.target.value)}><option value="">请选择</option>{history.map(item => <option value={item.scan_id} key={item.scan_id}>{item.scan_id} · {shown(item.revision)} · {statusText[item.status]}</option>)}</select></label></div><div className="og-diff-scanrefs">{[base, target].map((item, index) => <div key={index}><strong>{index ? '目标' : '基准'}</strong><p className="og-wrap">{item?.scan_id ?? '未选择'}</p><p>revision：{shown(item?.revision)}</p><p>状态：{item ? statusText[item.status] : '未获取'}；资源 {item ? item.component_count + item.ai_asset_count : '未获取'}；Finding {item?.finding_count ?? '未获取'}</p>{item && <button onClick={() => navigate(item.scan_id, 'progress')}>查看扫描 ↗</button>}</div>)}</div></Panel>
      <div className="og-v32-diff-target">
        <label className="og-field">合规对照的目标许可证<select value={targetLicense ?? ""} onChange={event => updateQuery("target_license", event.target.value)}>
          <option value="">沿用扫描目标</option>{defaultTargets.map(license => <option key={license}>{license}</option>)}
        </select></label>
      </div>
      <ComplianceDiffPanel key={JSON.stringify([baseId, targetId, targetLicense])} base={base} target={target}
        targetLicense={targetLicense} filter={filter}
        onFilter={value => updateQuery("compliance", value === "regressions" ? "" : value)}
        onResource={(scan, id) => navigate(scan, 'resources', id)} onEvidence={setEvidenceRef} />
      <h2 className="og-diff-facts-heading">P1 底层事实 Diff</h2>
      {gate ? <Empty title="底层事实暂不可比较"
        detail={base?.project_identity.method === 'scan_only' && target?.project_identity.method === 'scan_only'
          && base.scan_id !== target.scan_id && ['completed', 'partial'].includes(base.status)
          && ['completed', 'partial'].includes(target.status)
          ? '两次扫描缺少同仓库 P1 身份，可查看上方跨快照对比。目标未观察到的资源，请按目标快照的覆盖范围复查。'
          : gate} /> : diffState === 'loading' ? <LoadingDots label="正在读取真实 Diff…" /> : diffState === 'error' ?
            <ReadFailure title="Diff 读取失败" error={diffError} retry={() => setDiffAttempt(v => v + 1)} /> : diff && diff.base.scan_id === baseId && diff.target.scan_id === targetId && <>
        <Panel title="覆盖范围与结论边界" caption={`后端 view_id：${diff.view_id}`}><p>基准覆盖：{diff.coverage.base_complete ? '完整' : '不完整'}；目标覆盖：{diff.coverage.target_complete ? '完整' : '不完整'}。</p><p>扫描状态：{statusText[diff.base.status]} → {statusText[diff.target.status]}；revision：{shown(diff.base.revision)} → {shown(diff.target.revision)}</p>{diff.coverage.gaps.length ? <ul>{diff.coverage.gaps.map((gap, index) => <li key={index} className="og-wrap">{gap}</li>)}</ul> : <p>后端未报告覆盖缺口。</p>}{(!diff.coverage.base_complete || !diff.coverage.target_complete) && <p className="og-diff-warning">至少一次扫描覆盖不完整。未观察到的资源请回到目标快照核对。</p>}</Panel>
        <Panel title={`资源变化 · ${diff.resources.length}`} caption="分类、字段变化及删除确认均来自后端；每页展示 50 项。">{diff.resources.length ? <><div className="og-diff-list">{resourceSlice(diff.resources, page).map((row, index) => <article className="og-diff-row" key={`${page}:${index}`}><strong>{kindText[row.kind]}</strong><p className="og-wrap">{row.before ? row.before.resource_id : '基准无此资源'} → {row.after ? row.after.resource_id : '目标未观测到'}</p><p>类型：{shown(row.before?.resource_kind)} → {shown(row.after?.resource_kind)}</p>{row.kind === 'not_observed_in_target' && <p className="og-diff-warning">{row.removal_confirmed === true ? '后端确认移除' : '仅目标扫描未观测到；不能断言删除'}</p>}{row.field_changes.map((field, i) => <p className="og-wrap" key={i}>{field.path}：{field.path.endsWith('/verification_status') ? verificationShown(field.before) : shown(field.before)} → {field.path.endsWith('/verification_status') ? verificationShown(field.after) : shown(field.after)}</p>)}{evidenceButtons(row.evidence_refs)}<div className="og-actions">{row.before && <button onClick={() => navigate(row.before!.scan_id, 'resources', row.before!.resource_id)}>基准资源 ↗</button>}{row.after && <button onClick={() => navigate(row.after!.scan_id, 'resources', row.after!.resource_id)}>目标资源 ↗</button>}</div></article>)}</div><div className="og-actions"><button disabled={page === 0} onClick={() => updateQuery("facts_page", page > 1 ? String(page - 1) : "")}>上一页</button><span>第 {page + 1} / {Math.ceil(diff.resources.length / 50)} 页</span><button disabled={(page + 1) * 50 >= diff.resources.length} onClick={() => updateQuery("facts_page", String(page + 1))}>下一页</button></div></> : <Empty title="无资源差异记录" detail="本次对比未返回资源差异。请同时核对基准与目标的覆盖范围。" />}</Panel>
        {facts('观测许可变化', diff.license_observation_changes, '仅展示后端记录，不推断许可证或授权。')}
        {facts('核验状态变化', diff.verification_changes, '未知、待核验、已核验以证据为准。')}
        {facts('Finding 变化', diff.finding_changes, 'Finding 是待核查线索。请打开对应的发现和证据核对。')}
        <Panel title="Formal Assessment 变化" caption="正式评估以各自 Assessment 为准；本页不生成第二套结论。"><p>比较状态：{diff.assessment_diff.status === 'compared' ? '已比较' : diff.assessment_diff.status === 'not_comparable' ? '不可比较' : '不可用'}</p>{diff.assessment_diff.reason && <p>{diff.assessment_diff.reason}</p>}<div className="og-actions">{diff.assessment_diff.base && <button onClick={() => navigate(baseId, 'assessment', diff.assessment_diff.base!.assessment_id)}>基准 Assessment ↗</button>}{diff.assessment_diff.target && <button onClick={() => navigate(targetId, 'assessment', diff.assessment_diff.target!.assessment_id)}>目标 Assessment ↗</button>}</div>{diff.assessment_diff.status === 'compared' ? diff.assessment_diff.changes.length ? <div className="og-diff-list">{diff.assessment_diff.changes.map((row, index) => <article key={index} className="og-diff-row"><strong className="og-wrap">{row.path}</strong><p>{shown(row.before)} → {shown(row.after)}</p>{evidenceButtons(row.evidence_refs)}</article>)}</div> : <p>后端未返回正式评估变化。</p> : <p>不可据此声称 Assessment 没有变化。</p>}</Panel>
      </>}
    </>}
    {evidenceRef && <Dialog title="真实 Evidence" onClose={() => setEvidenceRef(null)}>{evidenceError ? <ReadFailure title="证据读取失败" error={evidenceError} retry={() => setEvidenceAttempt(v => v + 1)} /> : evidence ? <div className="og-diff-evidence-detail"><p>ID：{evidence.id}</p><p>核验状态：{evidenceStatus[evidence.verification_status]}</p><p>类型：{evidence.kind}</p><p className="og-wrap">来源：{evidence.locator}</p><pre className="og-wrap">{shown(evidence.excerpt)}</pre></div> : <p>读取 Evidence 中…</p>}</Dialog>}
  </div>;
}
