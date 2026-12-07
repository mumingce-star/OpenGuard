import { ReportSnapshotIndex } from "../components/ReportSnapshotIndex";
import { useEffect, useRef, useState } from 'react';
import type { ReportGovernance } from '../services/reportV2Governance';
import type { Scan } from '../types/domain';
import { reportDownloadUrl } from '../services/scans';
import { type Assessment } from '../services/assessments';
import { listAllTasks, type RemediationTask } from '../services/remediationTasks';
import { classifyReportObservations, createReportV2, downloadReportV2, loadReportV2, loadReportAssessmentChoices, reportCreateControl, reportCreateKeyScope, reportP2ContextUrl, readReportReferences, rememberReportReference, type ReportReference, type ReportDocument, type ReportSection, type ReportV2Version } from '../services/reportV2';
import { createNoticeDraft, type NoticeDraft } from '../services/noticeDrafts';
import { ActionButton, DownloadControl, DownloadGlyph, Header, HelpTip, LoadingDots, Panel, useNotice } from '../components/ui';

type State = { kind: 'idle' | 'loading' | 'ready' | 'error'; document?: ReportDocument; html?: string; message?: string };
const names: Record<string, string> = {
  scan_facts: '扫描事实', formal_assessment: 'Formal Assessment · 正式评估',
  workflow: 'Action Plan · 整改进度快照', observation: '其他观测',
  ai_explanation: 'AI 建议 · 非正式结论',
};

function sectionName(section: ReportSection, graph: Set<ReportSection>, notice: Set<ReportSection>, dependency: ReportSection | null, governance: ReportSection | null) {
  if (section === dependency) return '依赖证据';
  if (section === governance) return '兼容矩阵与组织策略审计';
  if (graph.has(section)) return '图谱观察摘要';
  if (notice.has(section)) return 'NOTICE 草稿观察';
  return names[section.authority] ?? section.authority;
}

const governanceLabels = { PASS: '通过', BLOCKED: '阻断', REVIEW_REQUIRED: '待复核', WAIVED: '已豁免', UNKNOWN: '未知' };

export function ReportGovernanceSummary({ governance }: { governance: ReportGovernance }) {
  const report = governance.policy_evaluation;
  return <section className="og-archive-governance" aria-label="归档治理摘要" data-report-governance=""
    data-policy-decision={report.overall_decision}>
    <h3>归档治理摘要</h3>
    <p>归档时的治理结论 <strong>{governanceLabels[report.overall_decision]}（{report.overall_decision}）</strong></p>
    <dl>
      <div><dt>目标许可证</dt><dd>{governance.license_compatibility.target.license ?? '未确定'}</dd></div>
      <div><dt>不兼容</dt><dd>{governance.license_compatibility.summary.incompatible_count}</dd></div>
      <div><dt>策略阻断</dt><dd>{report.counts.BLOCKED}</dd></div>
      <div><dt>待复核</dt><dd>{report.counts.REVIEW_REQUIRED}</dd></div>
      <div><dt>已豁免</dt><dd>{report.counts.WAIVED}</dd></div>
      <div><dt>冻结策略版本 ID</dt><dd>{governance.governance_provenance.policy_version_id ?? '无'}</dd></div>
      <div><dt>根许可证原件</dt><dd>{governance.root_license_checks.length ? `已核验 ${governance.root_license_checks.length} 份` : '此归档未记录已核验的根许可证原件'}</dd></div>
    </dl>
    {governance.root_license_checks.length > 0 && <details>
      <summary>查看归档中的根许可证证据</summary>
      <ul>{governance.root_license_checks.map(check =>
        <li key={JSON.stringify([check.file_path, check.root_package_id])}>
          <strong><code>{check.file_path}</code></strong>
          <p>根包：{check.root_package_id ?? '未记录'}。原文许可：{check.text_license}。声明：{check.declared_license ?? '未记录'}。</p>
          <p>{check.spdx_text_conflict ? '声明与原文存在冲突。' : '归档未标记声明与原文冲突。'}适用支持状态：{check.support_state}。</p>
          <p className="og-wrap">SHA-256 <code>{check.sha256}</code></p>
        </li>
      )}</ul>
    </details>}
  </section>;
}

export function ReportV2({ scan, query, open, openIndexed, scanReportLink, go }: {
  scan: Scan;
  query: URLSearchParams;
  open: (assessmentId: string, snapshotId: string) => void;
  openIndexed?: (scanId: string, assessmentId: string, snapshotId: string) => void;
  scanReportLink?: string;
  go?: (url: string) => void;
}) {
  const notify = useNotice();
  const assessmentId = query.get('assessment_id')?.trim() ?? '';
  const snapshotId = query.get('snapshot_id')?.trim() ?? '';
  const [entryAssessment, setEntryAssessment] = useState(assessmentId);
  const [indexRevision, setIndexRevision] = useState(0);
  const [entrySnapshot, setEntrySnapshot] = useState(snapshotId);
  const [state, setState] = useState<State>({ kind: 'idle' });
  const [loadedPreview, setLoadedPreview] = useState('');
  const [downloading, setDownloading] = useState<'json' | 'html' | null>(null);
  const [assessments, setAssessments] = useState<Assessment[]>([]);
  const [createAssessmentId, setCreateAssessmentId] = useState('');
  const [reportVersion, setReportVersion] = useState<ReportV2Version>('1.0');
  const [targetLicense, setTargetLicense] = useState('');
  const [reportTasks, setReportTasks] = useState<RemediationTask[]>([]);
  const [assessmentLoading, setAssessmentLoading] = useState(scan.mode === 'api');
  const [taskLoading, setTaskLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [noticeCreating, setNoticeCreating] = useState(false);
  const [noticeDraft, setNoticeDraft] = useState<NoticeDraft | null>(null);
  const [noticeError, setNoticeError] = useState('');
  const [assessmentError, setAssessmentError] = useState('');
  const [taskError, setTaskError] = useState('');
  const createLoading = assessmentLoading || taskLoading;
  const loadError = assessmentError || taskError;
  const [createError, setCreateError] = useState('');
  const createKeys = useRef<Record<string, string>>({});
  const noticeKey = useRef(crypto.randomUUID());
  const [reload, setReload] = useState(0);
  const [recent, setRecent] = useState<ReportReference[]>([]);
  const [remembered, setRemembered] = useState(true);
  const [showCreate, setShowCreate] = useState(false);
  const frame = useRef<HTMLIFrameElement>(null);
  const saveSection = useRef<HTMLDetailsElement>(null);
  const creationContext = useRef({ scanId: scan.id, assessmentId: '', generation: 0 });
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; creationContext.current.generation++; };
  }, []);
  function selectAssessment(id: string) {
    const current = creationContext.current;
    if (scan.id !== current.scanId || id !== current.assessmentId) {
      creationContext.current = { scanId: scan.id, assessmentId: id, generation: current.generation + 1 };
      setCreating(false);
      setNoticeCreating(false);
      setNoticeDraft(null);
    }
    setCreateAssessmentId(id);
  }
  function guardCreation() {
    const generation = creationContext.current.generation;
    const section = saveSection.current;
    return () => {
      const current = creationContext.current;
      // React detaches the ref during the unmount commit, before passive cleanup runs.
      return mounted.current && generation === current.generation &&
        scan.id === current.scanId && createAssessmentId === current.assessmentId &&
        (!section || (section === saveSection.current && section.isConnected));
    };
  }
  useEffect(() => {
    if (!showCreate || !saveSection.current) return;
    saveSection.current.focus({ preventScroll: true });
    saveSection.current.scrollIntoView({
      block: 'start',
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
    });
  }, [showCreate]);
  useEffect(() => {
    const refs = scan.mode === 'api' ? readReportReferences(scan.id, assessmentId) : [];
    setRecent(refs);
    if (!snapshotId && refs.length) open(assessmentId, refs[0].snapshotId);
  }, [scan.id, scan.mode, assessmentId, snapshotId]);
  useEffect(() => { setEntryAssessment(assessmentId); setEntrySnapshot(snapshotId); }, [assessmentId, snapshotId]);
  useEffect(() => {
    if (scan.mode !== 'api') { setAssessments([]); selectAssessment(''); setAssessmentLoading(false); return; }
    const controller = new AbortController();
    setAssessmentLoading(true); setAssessmentError(''); selectAssessment(''); setAssessments([]);
    loadReportAssessmentChoices(scan.id, assessmentId, controller.signal).then(value => {
      if (controller.signal.aborted) return;
      setAssessments(value.items);
      setTaskLoading(!!value.selectedId); selectAssessment(value.selectedId);
    }).catch(error => { if (!controller.signal.aborted) setAssessmentError(error instanceof Error ? error.message : 'Formal Assessment 读取失败。'); })
      .finally(() => { if (!controller.signal.aborted) setAssessmentLoading(false); });
    return () => controller.abort();
  }, [scan.id, scan.mode, assessmentId]);
  useEffect(() => {
    if (scan.mode !== 'api' || !createAssessmentId) { setReportTasks([]); setTaskLoading(false); setTaskError(''); return; }
    const controller = new AbortController();
    setTaskLoading(true); setTaskError(''); setReportTasks([]);
    listAllTasks(scan.id, createAssessmentId, controller.signal).then(value => {
      if (!controller.signal.aborted) setReportTasks(value.filter(task => !task.superseded));
    }).catch(error => {
      if (!controller.signal.aborted) { setReportTasks([]); setTaskError(error instanceof Error ? error.message : '整改任务版本读取失败。'); }
    }).finally(() => { if (!controller.signal.aborted) setTaskLoading(false); });
    return () => controller.abort();
  }, [scan.id, scan.mode, createAssessmentId]);
  useEffect(() => {
    creationContext.current.generation++;
    setCreating(false); setNoticeCreating(false);
    createKeys.current = {};
    noticeKey.current = crypto.randomUUID();
    setNoticeDraft(null); setNoticeError(''); setCreateError('');
  }, [createAssessmentId, reportTasks.map(task => `${task.task_id}:${task.version}`).join('|')]);
  useEffect(() => {
    if (scan.mode !== 'api' || !assessmentId || !snapshotId) { setState({ kind: 'idle' }); return; }
    const controller = new AbortController();
    setLoadedPreview('');
    setState({ kind: 'loading' });
    loadReportV2(scan.id, assessmentId, snapshotId, controller.signal)
      .then(result => { if (!controller.signal.aborted) {
        setRemembered(rememberReportReference(result.document));
        setRecent(readReportReferences(scan.id, assessmentId));
        setState({ kind: 'ready', ...result });
      } })
      .catch(error => { if (!controller.signal.aborted) setState({ kind: 'error', message: error instanceof Error ? error.message : '固定报告读取失败。' }); });
    return () => controller.abort();
  }, [scan.id, scan.mode, assessmentId, snapshotId, reload]);
  async function save(format: 'json' | 'html') {
    setDownloading(format);
    try { await downloadReportV2(scan.id, assessmentId, snapshotId, format); return true; }
    catch (error) { notify(error instanceof Error ? error.message : '下载失败，请重试。', 'error'); return false; }
    finally { setDownloading(null); }
  }
  async function create() {
    if (!createAssessmentId || createLoading || creating || loadError) return;
    const stillCurrent = guardCreation();
    setCreating(true); setCreateError('');
    const scope = reportCreateKeyScope(reportVersion, targetLicense);
    const key = createKeys.current[scope] ?? crypto.randomUUID();
    createKeys.current[scope] = key;
    try {
      const snapshot = await createReportV2(
        scan.id,
        createAssessmentId,
        key,
        reportTasks.map(task => ({ task_id: task.task_id, version: task.version })),
        noticeDraft ? [{ draft_id: noticeDraft.draft_id, content_hash: noticeDraft.content_hash }] : [],
        reportVersion === '1.0' ? undefined : reportVersion,
        reportVersion === '1.2' && targetLicense.trim() ? targetLicense.trim() : undefined,
      );
      if (stillCurrent()) {
        setIndexRevision(value => value + 1);
        open(createAssessmentId, snapshot.snapshot_id);
      }
    } catch (error) {
      if (stillCurrent()) setCreateError(error instanceof Error ? error.message : 'Report V2 创建失败。');
    } finally { if (stillCurrent()) setCreating(false); }
  }
  async function createNotice() {
    if (!createAssessmentId || createLoading || noticeCreating) return;
    const stillCurrent = guardCreation();
    setNoticeCreating(true); setNoticeError('');
    try {
      const draft = await createNoticeDraft(scan.id, createAssessmentId, noticeKey.current);
      if (!stillCurrent()) return;
      setNoticeDraft(draft); createKeys.current = {}; noticeKey.current = crypto.randomUUID();
    } catch (error) {
      if (stillCurrent()) setNoticeError(error instanceof Error ? error.message : 'NOTICE 草稿创建失败。');
    } finally { if (stillCurrent()) setNoticeCreating(false); }
  }
  const p0 = scan.mode === 'api' ? scan.reportFormats ?? [] : [];
  const document = state.document?.snapshot_id === snapshotId &&
    state.document.binding.scan_ref.scan_id === scan.id &&
    state.document.binding.assessment_ref.assessment_id === assessmentId ? state.document : undefined;
  const sections = document?.sections ?? [];
  const has = (authority: string) => sections.some(section => section.authority === authority);
  const observations = document ? classifyReportObservations(document) : { graph: [], notice: [], dependency: null, governance: null };
  const dependency = observations.dependency?.content;
  const governance = observations.governance?.content;
  const graphSections = new Set(observations.graph);
  const noticeSections = new Set(observations.notice);
  const createControl = reportCreateControl({ assessmentId: createAssessmentId, createLoading, creating, loadError, createError });
  const p2ContextUrl = scan.mode === 'api' ? reportP2ContextUrl(scan.id, query) : null;
  const previewKey = `${scan.id}:${assessmentId}:${snapshotId}`;
  function printPreview() {
    if (!document || loadedPreview !== previewKey) return;
    try {
      const preview = frame.current?.contentWindow;
      if (!preview) throw new Error('preview_not_ready');
      preview.focus();
      preview.print();
    } catch {
      notify('浏览器暂时无法打印嵌入预览，请先下载 HTML 报告，再从浏览器打开打印；尚未生成 PDF。', 'error');
    }
  }
  return <div className="og-v2-page og-archive-page">
    <Header title="报告归档与导出" description="保存这一刻的评估，之后补充材料也不会改动旧报告。适合项目交付、留档和复查。" eyebrow="OPENGUARD / REPORT ARCHIVE" />
    <div className="og-archive-context" role="note">
      <p>归档保留所选评估的用途和判断；补充材料后的结果与摘要独立保存。</p>
      {scanReportLink && <a href={scanReportLink} onClick={event => {
        if (!go || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        go(scanReportLink);
      }}>回看合规报告</a>}
      {p2ContextUrl && <a href={p2ContextUrl}>回看当前固定 P2 结果与同版摘要</a>}
    </div>
    {scan.mode === "api" && openIndexed && <div className="og-v32-account-index">
      <ReportSnapshotIndex scanId={scan.id} assessmentId={assessmentId || createAssessmentId} revision={indexRevision}
        open={item => openIndexed(item.scan_id, item.assessment_id, item.snapshot_id)} />
    </div>}
    <Panel title="本机最近打开" caption="仅列出这台浏览器在当前扫描与评估下成功读取过的报告，不是服务器全部归档。点击后会重新核对并读取原件。">
      <div className="og-archive-toolbar"><p>{recent.length ? `保留 ${recent.length} 份最近打开记录` : '尚无本机打开记录。可通过报告链接打开已有归档，或保存当前评估。'}</p><button type="button" className="og-primary" disabled={scan.mode !== 'api'} onClick={() => setShowCreate(value => !value)}>{showCreate ? '收起保存选项' : '保存当前评估的新归档'}</button></div>
      {recent.length > 0 && <ul className="og-archive-list">{recent.map(ref => <li key={ref.snapshotId} className={snapshotId === ref.snapshotId ? 'selected' : ''}>
        <div><strong>评估第 {ref.assessmentVersion} 版</strong><span>保存于 {new Date(ref.createdAt).toLocaleString('zh-CN')}</span></div>
        <button type="button" onClick={() => snapshotId === ref.snapshotId ? setReload(value => value + 1) : open(ref.assessmentId, ref.snapshotId)}>{snapshotId === ref.snapshotId ? '重新核对并预览' : '预览此归档'}</button>
      </li>)}</ul>}
      {!remembered && <p role="status">此浏览器未能保存最近打开记录；报告仍可正常阅读，请保留地址栏中的固定链接。</p>}
    </Panel>
    {state.kind === 'idle' && <div className="og-archive-empty"><h2>从已有报告开始</h2><p>有归档链接时直接打开即可；第一次使用可点击「保存当前评估的新归档」。打开页面本身不会创建报告。</p></div>}
    {state.kind === 'loading' && <Panel title="正在读取报告原件"><LoadingDots label="正在读取固定版本报告" detail="按固定版本读取，旧报告内容保持不变。" /></Panel>}
    {state.kind === 'error' && <Panel title="这份归档暂时无法读取"><p role="alert">{state.message}</p><button onClick={() => setReload(value => value + 1)}>重试读取</button><p>请确认当前服务和报告链接；不会用其他版本代替。</p></Panel>}
    {state.kind === 'ready' && document && state.html && <Panel title={`已保存报告 · Assessment 评估第 ${document.binding.assessment_ref.version} 版`} caption={`报告格式 ${document.schema_version} · 保存于 ${new Date(document.created_at).toLocaleString('zh-CN')}。下方是后端保存的原始报告，后续补充信息不会改变这份内容。`}>
      {dependency && <p>依赖证据 · 已归档 {dependency.returned} 项。{dependency.incomplete ? '归档证据存在缺口，详见报告。' : '依赖覆盖范围未确认。'}</p>}
      {governance && <ReportGovernanceSummary governance={governance} />}
      <div className="og-archive-downloads"><DownloadControl key={`${previewKey}:html`} disabled={!!downloading} onDownload={() => save('html')}>下载 HTML 报告</DownloadControl><button className="og-download-button" disabled={loadedPreview !== previewKey} onClick={printPreview}><DownloadGlyph /><span>打印 / 保存 PDF</span></button><DownloadControl key={`${previewKey}:json`} disabled={!!downloading} onDownload={() => save('json')}>下载 JSON 数据</DownloadControl></div>
      <iframe className="og-archive-preview" ref={frame} title="Report V2 后端原始 HTML 正文" srcDoc={state.html} sandbox="allow-same-origin allow-modals" onLoad={() => setLoadedPreview(previewKey)} />
      <details className="og-archive-advanced"><summary>高级信息：来源、版本与报告内容范围</summary><p>固定来源 <HelpTip label="来源 Hash 说明">Hash 来自后端固定快照；前端不会猜测或重新生成正式来源 Hash。</HelpTip></p>
        <dl className="og-v2-meta"><dt>归档编号</dt><dd>{document.snapshot_id}</dd><dt>扫描编号</dt><dd>{document.binding.scan_ref.scan_id}</dd><dt>项目修订</dt><dd>{document.binding.scan_ref.revision ?? '未获取'}</dd><dt>扫描覆盖</dt><dd>{document.binding.scan_ref.status === 'partial' ? '部分完成' : document.binding.scan_ref.status}</dd><dt>正式评估</dt><dd>{document.binding.assessment_ref.assessment_id} · v{document.binding.assessment_ref.version}</dd><dt>生成版本</dt><dd>{document.generator_version}</dd></dl>
        <p>{has('formal_assessment') ? '正式评估来自归档绑定的同一对象与版本。' : '正式评估章节缺失。'} {has('ai_explanation') ? 'AI 章节仅保留历史状态与说明，不改变正式结论。' : '此归档没有 AI 说明。'}</p>
        <p>处理记录仅表示当时的完成进度；不能单凭已完成状态判断项目合规。</p>
        <p>{observations.graph.length ? '包含已绑定的图谱观察。' : '未包含已绑定的图谱观察。'} {document.binding.notice_refs.length ? '归档保存了 NOTICE 草稿引用。请对照许可原文和交付记录核对。' : '归档未附 NOTICE 草稿。请核对相关条款及交付时所需声明。'}</p>
        <ul>{sections.map((section, index) => <li key={index}><strong>{sectionName(section, graphSections, noticeSections, observations.dependency, observations.governance)}</strong> · {section.schema_version} · 来源 {section.source_ids.join('、') || '未获取'} · hash {section.content_hash}</li>)}</ul>
        <details><summary>查看原始来源字段</summary><pre>{JSON.stringify(document.provenance, null, 2)}</pre></details>
      </details>
    </Panel>}
    <details className="og-archive-help" open><summary>归档如何使用 · 查看保存范围</summary>
      <div className="og-archive-guide">
        <div><strong>查看当前结论</strong><p>到「合规报告」阅读本次扫描的完整内容。</p></div>
        <div><strong>保留历史版本</strong><p>在这里保存报告；每份归档有自己的固定链接。</p></div>
        <div><strong>分享与交付</strong><p>下载 HTML 离线阅读，或打印为 PDF；JSON 供技术核对。</p></div>
      </div>
      <div className="og-report-version-boundary" role="note"><strong>评估版次与材料结果分别保留</strong><p>这里归档所选评估的用途、判断与处理进度。P2 补充材料生成的 Result 修订及同版摘要独立保存。请分别按评估版次与 Result 编号查找。</p></div>
    </details>
    <details ref={saveSection} tabIndex={-1} className="og-archive-save" open={showCreate} onToggle={event => setShowCreate(event.currentTarget.open)}><summary>保存新归档</summary>
    <Panel title="创建固定版本报告" caption="保存一份当前评估和处理进度的副本，便于交付、复查或对比。只在你点击保存按钮后创建。">
      {scan.mode !== 'api' ? <p role="status">演示模式不创建正式报告。</p> : <div className="og-v2-create">
        <label>选择要保存的评估版本<select value={createAssessmentId} disabled={createLoading || creating} onChange={event => { const next = event.target.value; if (next === createAssessmentId) return; setTaskLoading(!!next); selectAssessment(next); }}><option value="">请选择</option>{assessments.map(item => <option key={item.id} value={item.id}>评估第 {item.version} 版</option>)}</select></label>
        <label>报告格式<select name="report-schema-version" value={reportVersion} disabled={creating} onChange={event => {
          const next = event.target.value;
          if ((next === '1.0' || next === '1.1' || next === '1.2') && next !== reportVersion) { setReportVersion(next); setCreateError(''); }
        }}><option value="1.0">标准归档（1.0）</option><option value="1.1">包含依赖证据（1.1）</option><option value="1.2">包含依赖证据与策略治理审计（1.2）</option></select></label>
        {reportVersion === '1.2' && <>
          <label>目标许可证（可选）<input name="report-target-license" value={targetLicense} maxLength={100}
            disabled={creating} placeholder="例如 Apache-2.0" onChange={event => { setTargetLicense(event.target.value); setCreateError(''); }} /></label>
          <p>留空时优先采用扫描确定的根许可证，缺少目标时可采用策略默认值。创建后将冻结此刻的兼容矩阵、组织策略版本与生效豁免。后续撤回或到期均不影响已保存报告。</p>
          <p>若受控采集确认 ZIP 没有 NOTICE 或许可证候选，仍可创建 1.2 归档。未采集、损坏或摘要失配的来源仍将拒绝归档。</p>
        </>}
        <p>一并保存 {reportTasks.length} 项当前处理记录。保存报告不会重新扫描或改变评估，也不会合并独立的 P2 Result 与材料摘要。</p>
        <details className="og-v2-notice-create"><summary>高级选项：附加 NOTICE 声明草稿</summary>
          <p>NOTICE 只有后端返回不可变草稿和 content hash 后才会加入；前端不生成正文、许可证、授权或 Obligation。</p>
          <button type="button" onClick={createNotice} disabled={!createAssessmentId || createLoading || creating || noticeCreating}>{noticeCreating ? '正在由后端创建草稿…' : '创建并固定 NOTICE 草稿'}</button>
          {noticeDraft && <div role="status">
            <strong>已固定 {noticeDraft.draft_id}</strong>
            <p>hash {noticeDraft.content_hash} · {noticeDraft.generator_version} · {noticeDraft.entries.length} 项</p>
            <p>草稿用于整理 Notice，摘录用于定位条款。缺少正式引用时，适用依据仍待核对。请对照完整原文及交付记录核对义务履行情况。</p>
            <details><summary>查看后端保留文本与缺口（{noticeDraft.coverage_gaps.length}）</summary>
              <ul>{noticeDraft.coverage_gaps.map(gap => <li key={gap}>{gap}</li>)}</ul>
              {noticeDraft.entries.map(entry => <section key={entry.entry_id}>
                <h3>{entry.entry_id}</h3>
                <p>资源引用：{entry.resource_ids.join('、') || '未映射 / 未知'}</p>
                <p>正式许可证引用：{entry.license_expression_ids.join('、') || '未提供 / 未知'}</p>
                <p>正式义务引用：{entry.obligation_refs.map(ref => `${ref.namespace}:${ref.source_id}:${ref.obligation_id}`).join('、') || '未提供正式引用，适用义务待核对'}</p>
                <p>missing：{entry.missing.join('、') || '后端未列出缺项，请对照原文核对覆盖范围'}</p>
                {entry.text === null ? <p>归档未保留正文。请在原件中查找 NOTICE。</p> : <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{entry.text}</pre>}
              </section>)}
            </details>
          </div>}
          {noticeError && <p role="alert" className="og-error">{noticeError}</p>}
        </details>
        <ActionButton type="button" onClick={create} disabled={createControl.disabled} aria-busy={creating}>{createControl.label}</ActionButton>
        {createLoading && <LoadingDots label="正在读取评估与处理记录…" />}
        {loadError && <p role="alert" className="og-error">{loadError}</p>}
        {createError && <div role="alert" className="og-error"><p>{createError}</p><p>手动重试当前格式会沿用同一请求标识、Assessment、Task 与 NOTICE 引用。</p></div>}
      </div>}
    </Panel>
    </details>
    <details className="og-archive-advanced"><summary>高级选项：按编号打开已有报告</summary>
      <p>有既有报告编号时使用；当前后端没有全量报告列表接口。</p>
      <form className="og-v2-picker" onSubmit={event => { event.preventDefault(); open(entryAssessment.trim(), entrySnapshot.trim()); }}>
        <label>评估编号<input value={entryAssessment} onChange={event => setEntryAssessment(event.target.value)} placeholder="asm_…" required /></label>
        <label>报告编号<input value={entrySnapshot} onChange={event => setEntrySnapshot(event.target.value)} placeholder="rptv2_…" required /></label>
        <button type="submit" disabled={scan.mode !== 'api'}>读取报告</button>
      </form>
    </details>
    <details className="og-archive-advanced"><summary>历史扫描附件</summary><p>这些附件属于扫描报告（附件由后端 GET 返回），与上方保存的评估归档分别保留。</p>
      {p0.length ? <div className="og-actions">{p0.map(format => <a key={format} className="og-download-button" href={reportDownloadUrl(scan.id, format)} download><DownloadGlyph /><span>下载扫描附件 {format.toUpperCase()}</span></a>)}</div> : <p>当前扫描没有已发布的历史附件。</p>}
    </details>
  </div>;
}
