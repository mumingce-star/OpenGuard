import { decodePage, isNullableText, isText, isUtc } from "./workbenchWire";
import { ApiError, request } from './scans';
import type { NoticeRef } from './noticeDrafts';
import { listAssessments, validateAssessment, type Assessment } from './assessments';
import { accountRequestOptions, handleAccountResponse } from './auth';
import {
  REPORT_DEPENDENCY_EVIDENCE_SCHEMA, validateDependencyEvidenceScanRef, validateReportDependencyEvidence,
  type ReportDependencyEvidence,
} from './dependencyEvidence';

import { REPORT_GOVERNANCE_SNAPSHOT_SCHEMA, REPORT_GOVERNANCE_TITLE, validateReportGovernance, type ReportGovernance } from './reportV2Governance';
export { REPORT_GOVERNANCE_SNAPSHOT_SCHEMA };

type Row = Record<string, unknown>;
const row = (value: unknown): value is Row => !!value && typeof value === 'object' && !Array.isArray(value);
const nonempty = (value: unknown): value is string => typeof value === 'string' && value.length > 0;
const rows = (value: unknown): value is Row[] => Array.isArray(value) && value.every(row);
const hash = (value: unknown): value is string => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const sectionAuthorities = ['scan_facts', 'formal_assessment', 'workflow', 'observation', 'ai_explanation'] as const;
const dependencyTitle = '依赖证据';
export type ReportV2Version = '1.0' | '1.1' | '1.2';
const reportVersion = (value: unknown): value is ReportV2Version => value === '1.0' || value === '1.1' || value === '1.2';

export async function loadReportAssessmentChoices(scanId: string, requestedId: string, signal?: AbortSignal) {
  const listed = await listAssessments(scanId, signal);
  const items = listed.items.filter(item => item.formal === true && !!item.facts_hash);
  if (!requestedId) return { items, selectedId: items[0]?.id ?? '' };
  // The list is paginated. A pinned older version must be read by its exact ID,
  // never silently replaced by the first (latest) item in that list.
  const exact: Assessment = validateAssessment(await request(
    `/scans/${encodeURIComponent(scanId)}/assessments/${encodeURIComponent(requestedId)}`,
    { method: 'GET' }, signal,
  ), scanId);
  if (exact.id !== requestedId || exact.formal !== true || !exact.facts_hash)
    throw new Error('所选正式评估身份不一致，已停止创建报告；不会改用最新评估。');
  return { items: [exact, ...items.filter(item => item.id !== exact.id)], selectedId: exact.id };
}

export function reportNavigationQuery(currentScanId: string, targetScanId: string, current: URLSearchParams) {
  const next = new URLSearchParams();
  if (!currentScanId || currentScanId !== targetScanId) return next;
  const assessment = current.get('assessment_id');
  if (!assessment) return next;
  next.set('assessment_id', assessment);
  const assessmentVersion = current.get('assessment_version');
  if (assessmentVersion && /^[1-9]\d*$/.test(assessmentVersion)) next.set('assessment_version', assessmentVersion);
  const snapshot = current.get('snapshot_id');
  if (snapshot) next.set('snapshot_id', snapshot);
  const result = current.get('p2_result');
  if (result) next.set('p2_result', result);
  return next;
}

// Navigation context only. These query values do not prove that a P2 Result is
// part of an Assessment report: the Workbench re-reads its exact bound objects.
export function reportP2ContextUrl(scanId: string, current: URLSearchParams): string | null {
  const assessment = current.get('assessment_id'), result = current.get('p2_result');
  const safeId = (value: string | null) => !!value && /^[A-Za-z0-9_-]{1,160}$/.test(value);
  if (!safeId(scanId) || !safeId(assessment) || !safeId(result)) return null;
  const params = new URLSearchParams({ mode: 'api', assessment_id: assessment!, p2_result: result! });
  const version = current.get('assessment_version');
  if (version !== null) {
    if (!/^[1-9]\d*$/.test(version)) return null;
    params.set('assessment_version', version);
  }
  return `/app/scans/${encodeURIComponent(scanId)}/assessment?${params}`;
}

export function reportSnapshotQuery(currentScanId: string, targetScanId: string, current: URLSearchParams, assessmentId: string, snapshotId: string) {
  const next = current.get('assessment_id') === assessmentId
    ? reportNavigationQuery(currentScanId, targetScanId, current) : new URLSearchParams();
  if (assessmentId) next.set('assessment_id', assessmentId); else next.delete('assessment_id');
  if (snapshotId) next.set('snapshot_id', snapshotId); else next.delete('snapshot_id');
  return next;
}

export type ReportSection = {
  authority: typeof sectionAuthorities[number];
  schema_version: string;
  source_ids: string[];
  content_hash: string;
  content: unknown;
};
export type ReportDocument = {
  schema_version: ReportV2Version;
  snapshot_id: string;
  binding: {
    scan_ref: { scan_id: string; status: string; revision: string | null };
    assessment_ref: { assessment_id: string; version: number };
    notice_refs: NoticeRef[];
    algorithm_refs?: { kind: string; version: string; content_hash: string }[];
  };
  created_at: string;
  generator_version: string;
  sections: ReportSection[];
  provenance: Row;
};

export type ReportObservationGroups = {
  graph: ReportSection[];
  notice: ReportSection[];
  dependency: (ReportSection & { content: ReportDependencyEvidence }) | null;
  governance: (ReportSection & { content: ReportGovernance }) | null;
};

export function classifyReportObservations(document: ReportDocument): ReportObservationGroups {
  const graphRefs = (document.binding.algorithm_refs ?? []).filter(ref => ref.kind === 'graph');
  const noticeRefs = new Map(document.binding.notice_refs.map(ref => [ref.draft_id, ref.content_hash]));
  const groups: ReportObservationGroups = { graph: [], notice: [], dependency: null, governance: null };
  for (const section of document.sections) {
    if (section.authority !== 'observation' || !row(section.content)) continue;
    if (section.schema_version === REPORT_DEPENDENCY_EVIDENCE_SCHEMA && document.schema_version !== '1.0') {
      groups.dependency = section as ReportObservationGroups['dependency'];
      continue;
    }
    if (section.schema_version === REPORT_GOVERNANCE_SNAPSHOT_SCHEMA && document.schema_version === '1.2') {
      groups.governance = section as ReportObservationGroups['governance'];
      continue;
    }
    const content = section.content;
    const provenance = row(content.provenance) ? content.provenance : null;
    if (nonempty(content.view_id) && section.source_ids.includes(content.view_id) && provenance &&
        nonempty(provenance.algorithm_version) && graphRefs.some(ref => ref.version === provenance.algorithm_version)) {
      groups.graph.push(section);
      continue;
    }
    if (nonempty(content.draft_id) && section.source_ids.includes(content.draft_id) &&
        nonempty(content.content_hash) && noticeRefs.get(content.draft_id) === content.content_hash) {
      groups.notice.push(section);
    }
  }
  return groups;
}

export function reportCreateKeyScope(version: ReportV2Version, targetLicense = '', policyVersionId = '') {
  return version === '1.2' ? JSON.stringify([version, targetLicense.trim(), policyVersionId]) : version;
}

export function reportCreateControl(input: {
  assessmentId: string;
  createLoading: boolean;
  creating: boolean;
  loadError: string;
  createError: string;
}) {
  return {
    disabled: !input.assessmentId || input.createLoading || input.creating || !!input.loadError,
    label: input.creating ? '正在由后端保存…' : input.createError ? '重试创建（沿用同一请求标识）' : '创建并打开固定报告',
  };
}

export type ReportSnapshot = {
  schema_version: ReportV2Version;
  snapshot_id: string;
  binding: {
    scan_ref: { scan_id: string };
    assessment_ref: { assessment_id: string; version: number };
    task_refs: { task_id: string; version: number }[];
    notice_refs: NoticeRef[];
    algorithm_refs: unknown[];
  };
  artifacts: { format: 'json' | 'html'; content_hash: string; size_bytes: number; href: string }[];
  content_hash: string;
};

function reportSnapshotPath(scanId: string, assessmentId: string, snapshotId: string) {
  return `/scans/${encodeURIComponent(scanId)}/assessments/${encodeURIComponent(assessmentId)}/report-v2/${encodeURIComponent(snapshotId)}`;
}

function archivedSections(sections: unknown, version: ReportV2Version, scanId: string, path: string, document: boolean) {
  const matches = (s: Row, schema: string, title: string) => s.schema_version === schema || s.title === title ||
    (row(s.content) && s.content.schema_version === schema);
  const isDep = (s: Row) => matches(s, REPORT_DEPENDENCY_EVIDENCE_SCHEMA, dependencyTitle);
  const isGov = (s: Row) => matches(s, REPORT_GOVERNANCE_SNAPSHOT_SCHEMA, REPORT_GOVERNANCE_TITLE);
  if (version === '1.0') {
    if (rows(sections) && sections.some(s => isDep(s) || isGov(s))) throw new Error('report_unexpected_versioned_section');
    return {};
  }
  if (!rows(sections) || !sections.every((section, index) =>
    sectionAuthorities.some(authority => authority === section.authority) &&
    nonempty(section.schema_version) && Array.isArray(section.source_ids) && section.source_ids.every(nonempty) &&
    hash(section.content_hash) && section.snapshot_ref === `${path}?format=json#/sections/${index}/content` &&
    Object.keys(section).length === 5 + Number(document) + Number(isDep(section) || isGov(section)) &&
    ('content' in section) === document)) throw new Error('report_section_descriptor_invalid');
  for (const authority of sectionAuthorities) {
    if (authority !== 'observation' && sections.filter(section => section.authority === authority).length !== 1)
      throw new Error('report_section_descriptor_invalid');
  }
  const single = (filter: (s: Row) => boolean, schema: string, title: string) => {
    const list = sections.filter(filter);
    const s = list[0];
    if (list.length !== 1 || s.authority !== 'observation' || s.schema_version !== schema || s.title !== title ||
      !Array.isArray(s.source_ids) || s.source_ids.length !== 1 || s.source_ids[0] !== scanId)
      throw new Error('report_versioned_section_invalid');
    return s;
  };
  const dependency = single(isDep, REPORT_DEPENDENCY_EVIDENCE_SCHEMA, dependencyTitle);
  if (version === '1.2') return { dependency, governance: single(isGov, REPORT_GOVERNANCE_SNAPSHOT_SCHEMA, REPORT_GOVERNANCE_TITLE) };
  if (sections.some(isGov)) throw new Error('report_unexpected_governance_section');
  return { dependency };
}

function checkV12Fields(value: Row, snapshot: boolean) {
  const required = ['schema_version', 'snapshot_id', 'binding', 'created_at', 'generator_version', 'sections', 'provenance'];
  if (snapshot) required.push('content_hash', 'artifacts');
  if (Object.keys(value).length !== required.length || !required.every(k => Object.hasOwn(value, k)))
    throw new Error('report_v12_envelope_invalid');
  if (snapshot && (!rows(value.artifacts) || !value.artifacts.every(a => Object.keys(a).length === 4)))
    throw new Error('report_v12_artifact_invalid');
  const binding = value.binding;
  const assessmentKeys = ['assessment_id', 'version', 'scan_id', 'facts_hash', 'usage_hash', 'rule_version', 'formal'];
  if (!row(binding) || !row(binding.assessment_ref) ||
    Object.keys(binding.assessment_ref).length !== assessmentKeys.length ||
    !assessmentKeys.every(k => Object.hasOwn(binding.assessment_ref as Row, k)))
    throw new Error('report_v12_assessment_ref_invalid');
  const keys = ['scan_ref', 'assessment_ref', 'task_refs', 'notice_refs', 'algorithm_refs'];
  if (!row(binding) || Object.keys(binding).length !== keys.length || !keys.every(k => Object.hasOwn(binding, k)) ||
    !rows(binding.task_refs) || !binding.task_refs.every(ref => Object.keys(ref).length === 2 && nonempty(ref.task_id) && Number.isInteger(ref.version) && Number(ref.version) >= 1) ||
    !rows(binding.notice_refs) || !binding.notice_refs.every(ref => Object.keys(ref).length === 2 && nonempty(ref.draft_id) && hash(ref.content_hash)) ||
    !rows(binding.algorithm_refs) || !binding.algorithm_refs.every(ref => Object.keys(ref).length === 3 && (ref.kind === 'graph' || ref.kind === 'profile') && nonempty(ref.version) && hash(ref.content_hash)))
    throw new Error('report_v12_binding_invalid');
}

function validateReportBindingV11(scan: unknown, assessment: Row, scanId: string) {
  const boundScan = validateDependencyEvidenceScanRef(scan, scanId);
  if (assessment.scan_id !== scanId || assessment.formal !== true || assessment.facts_hash !== boundScan.facts_hash ||
    !hash(assessment.usage_hash) || !nonempty(assessment.rule_version) ||
    !Number.isSafeInteger(assessment.version) || Number(assessment.version) < 1)
    throw new Error('report_assessment_binding_invalid');
  return boundScan;
}

export function validateReportSnapshot(value: unknown, scanId: string, assessmentId: string): ReportSnapshot {
  const invalid = () => { throw new Error('Report V2 创建响应不符合接口契约，未作为正式快照打开。'); };
  if (!row(value) || !reportVersion(value.schema_version) || !nonempty(value.snapshot_id) ||
      !row(value.binding) || !row(value.binding.scan_ref) || !row(value.binding.assessment_ref) ||
      value.binding.scan_ref.scan_id !== scanId || value.binding.assessment_ref.assessment_id !== assessmentId ||
      !Number.isInteger(value.binding.assessment_ref.version) || !Array.isArray(value.binding.task_refs) ||
      !Array.isArray(value.binding.notice_refs) || !Array.isArray(value.binding.algorithm_refs) ||
      !Array.isArray(value.artifacts) || !hash(value.content_hash)) return invalid();
  if (!value.binding.task_refs.every(ref => row(ref) && nonempty(ref.task_id) && Number.isInteger(ref.version) && Number(ref.version) >= 1)) return invalid();
  if (!value.binding.notice_refs.every(ref => row(ref) && nonempty(ref.draft_id) && nonempty(ref.content_hash) && /^[a-f0-9]{64}$/.test(ref.content_hash))) return invalid();
  const artifacts = value.artifacts;
  if (artifacts.length !== 2 || new Set(artifacts.map(item => row(item) ? item.format : '')).size !== 2 ||
      !artifacts.every(item => row(item) && ['json', 'html'].includes(String(item.format)) &&
        nonempty(item.content_hash) && /^[a-f0-9]{64}$/.test(item.content_hash) &&
        Number.isInteger(item.size_bytes) && Number(item.size_bytes) > 0 && nonempty(item.href) &&
        item.href.startsWith(`/api/v1/scans/${encodeURIComponent(scanId)}/assessments/${encodeURIComponent(assessmentId)}/report-v2/`))) return invalid();
  const path = '/api/v1' + reportSnapshotPath(scanId, assessmentId, value.snapshot_id);
  try {
    archivedSections(value.sections, value.schema_version, scanId, path, false);
    if (value.schema_version === '1.2') checkV12Fields(value, true);
    if (value.schema_version !== '1.0') {
      validateReportBindingV11(value.binding.scan_ref, value.binding.assessment_ref, scanId);
      if (!nonempty(value.created_at) || !Number.isFinite(Date.parse(value.created_at)) ||
        !nonempty(value.generator_version) || !row(value.provenance) ||
        !artifacts.every(item => item.href === `${path}?format=${item.format}`))
        throw new Error('report_snapshot_metadata_invalid');
    }
  } catch { return invalid(); }
  return value as ReportSnapshot;
}

export async function createReportV2(
  scanId: string,
  assessmentId: string,
  idempotencyKey: string,
  taskRefs: { task_id: string; version: number }[],
  noticeRefs: NoticeRef[] = [],
  version?: ReportV2Version,
  targetLicense?: string,
  policyVersionId?: string,
): Promise<ReportSnapshot> {
  if ((version !== undefined && !reportVersion(version)) ||
      (version !== '1.2' && (targetLicense !== undefined || policyVersionId !== undefined)) ||
      (targetLicense !== undefined && (typeof targetLicense !== 'string' || targetLicense.length > 100)) ||
      (policyVersionId !== undefined && !/^pol_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(policyVersionId)) ||
      !idempotencyKey.trim() || new Set(taskRefs.map(ref => ref.task_id)).size !== taskRefs.length ||
      taskRefs.some(ref => !ref.task_id || !Number.isInteger(ref.version) || ref.version < 1) ||
      new Set(noticeRefs.map(ref => ref.draft_id)).size !== noticeRefs.length ||
      noticeRefs.some(ref => !ref.draft_id || !/^[a-f0-9]{64}$/.test(ref.content_hash)))
    throw new Error('Report V2 创建参数无效。');
  try {
    const raw = await request(
      `/scans/${encodeURIComponent(scanId)}/assessments/${encodeURIComponent(assessmentId)}/report-v2`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ idempotency_key: idempotencyKey, task_refs: taskRefs, notice_refs: noticeRefs, algorithm_refs: [],
          ...(version === undefined ? {} : { schema_version: version }),
          ...(targetLicense?.trim() ? { target_license: targetLicense.trim() } : {}),
          ...(policyVersionId ? { policy_version_id: policyVersionId } : {}) }),
      },
    );
    const snapshot = validateReportSnapshot(raw, scanId, assessmentId);
    if (snapshot.schema_version !== (version ?? '1.0')) throw new Error('Report V2 返回的归档格式与所选版本不一致。');
    return snapshot;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404 && error.reason === 'notice_draft_not_found')
      throw new ApiError(error.status, '引用的 NOTICE 草稿不存在；请核对固定的 draft_id 与当前扫描、评估，不会自动生成替代草稿。', error.code, error.reason);
    if (error instanceof ApiError && error.status === 409 && error.reason === 'report_v2_1_1_write_disabled')
      throw new ApiError(error.status, '当前服务暂未开放新建含依赖证据的报告。已有归档仍可读取。', error.code, error.reason);
    if (error instanceof ApiError && version === '1.2') {
      if (error.status === 503 && error.reason === 'report_governance_source_unavailable')
        throw new ApiError(503, '无法归档治理证据。ZIP 根目录的许可证原件可能未暂存或无法核验，组织策略来源也可能暂时不可用。可以改选标准归档（1.0）或依赖证据归档（1.1）。', error.code, error.reason);
      if (error.status === 409 && error.reason === 'report_v2_1_2_write_disabled')
        throw new ApiError(409, '当前服务暂未开放新建治理归档。已有归档仍可读取。', error.code, error.reason);
      if (error.status === 400 && error.reason === 'invalid_target_license')
        throw new ApiError(400, '目标许可证无效，请输入受支持的 SPDX 标识或 PROPRIETARY。', error.code, error.reason);
      if (error.status === 404 && error.reason === 'policy_version_not_found')
        throw new ApiError(404, '找不到所选组织策略版本，请核对版本 ID。', error.code, error.reason);
    }
    throw error;
  }
}

export function reportV2Url(scanId: string, assessmentId: string, snapshotId: string, format: 'json' | 'html') {
  const base = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/$/, '');
  return `${base}${reportSnapshotPath(scanId, assessmentId, snapshotId)}?format=${format}`;
}

export function validateReportDocument(value: unknown, scanId: string, assessmentId: string, snapshotId: string): ReportDocument {
  const invalid = () => { throw new Error('Report V2 快照不符合接口契约，未展示为正式报告。'); };
  if (!row(value) || !reportVersion(value.schema_version) || value.snapshot_id !== snapshotId ||
      !row(value.binding) || !row(value.binding.scan_ref) || !row(value.binding.assessment_ref) ||
      value.binding.scan_ref.scan_id !== scanId || value.binding.assessment_ref.assessment_id !== assessmentId ||
      !nonempty(value.binding.scan_ref.status) || !(value.binding.scan_ref.revision === null || nonempty(value.binding.scan_ref.revision)) ||
      !Number.isInteger(value.binding.assessment_ref.version) ||
      !Array.isArray(value.binding.notice_refs) || !nonempty(value.created_at) || !Number.isFinite(Date.parse(value.created_at)) ||
      !nonempty(value.generator_version) || !rows(value.sections) || !row(value.provenance)) return invalid();
  if (!value.binding.notice_refs.every(ref => row(ref) && nonempty(ref.draft_id) && nonempty(ref.content_hash) && /^[a-f0-9]{64}$/.test(ref.content_hash))) return invalid();
  if ('algorithm_refs' in value.binding && (!Array.isArray(value.binding.algorithm_refs) ||
      !value.binding.algorithm_refs.every(ref => row(ref) && nonempty(ref.kind) && nonempty(ref.version) &&
        nonempty(ref.content_hash) && /^[a-f0-9]{64}$/.test(ref.content_hash)))) return invalid();
  const sections = value.sections;
  if (!sections.every(section => sectionAuthorities.some(authority => authority === section.authority) && nonempty(section.schema_version) &&
      Array.isArray(section.source_ids) && section.source_ids.every(nonempty) &&
      typeof section.content_hash === 'string' && /^[a-f0-9]{64}$/.test(section.content_hash) && 'content' in section)) return invalid();
  for (const authority of ['scan_facts', 'formal_assessment', 'workflow', 'ai_explanation']) {
    if (sections.filter(section => section.authority === authority).length !== 1) return invalid();
  }
  const formal = sections.find(section => section.authority === 'formal_assessment')?.content;
  if (!row(formal) || formal.formal !== true || formal.id !== assessmentId || formal.scan_id !== scanId) return invalid();
  try {
    if (value.schema_version === '1.2') checkV12Fields(value, false);
    const { dependency, governance } = archivedSections(sections, value.schema_version, scanId,
      '/api/v1' + reportSnapshotPath(scanId, assessmentId, snapshotId), true);
    if (dependency) {
      const bound = validateReportBindingV11(value.binding.scan_ref, value.binding.assessment_ref, scanId);
      const facts = sections.find(section => section.authority === 'scan_facts')?.content;
      if (formal.facts_hash !== bound.facts_hash || formal.version !== value.binding.assessment_ref.version ||
        !row(facts) || facts.id !== scanId || facts.status !== bound.status) return invalid();
      validateReportDependencyEvidence(dependency.content, bound);
      if (governance) validateReportGovernance(governance.content, bound, value.binding.assessment_ref, value.created_at);
    }
  } catch { return invalid(); }
  return value as ReportDocument;
}

async function artifact(url: string, format: 'json' | 'html', signal?: AbortSignal): Promise<Response> {
  let response: Response;
  try { response = await fetch(url, accountRequestOptions({ method: 'GET', signal, headers: { Accept: format === 'json' ? 'application/json' : 'text/html' } })); }
  catch (error) { if (signal?.aborted) throw error; throw new Error('无法读取后端固定报告，请检查连接后重试。'); }
  handleAccountResponse(response.status);
  if (!response.ok) {
    const details = await response.json().catch(() => null);
    const reason = details?.error?.details?.reason;
    throw new ApiError(response.status, response.status === 404 ? '固定报告不存在，或当前后端尚未发布该快照。' : `固定报告下载失败（HTTP ${response.status}）。`, details?.error?.code, reason);
  }
  const contentType = response.headers.get('Content-Type') || '';
  if (!contentType.toLowerCase().includes(format === 'json' ? 'application/json' : 'text/html')) throw new Error('后端返回的报告格式不符合请求，已停止展示。');
  return response;
}

export async function loadReportV2(scanId: string, assessmentId: string, snapshotId: string, signal?: AbortSignal) {
  const json = await artifact(reportV2Url(scanId, assessmentId, snapshotId, 'json'), 'json', signal);
  const document = validateReportDocument(await json.json(), scanId, assessmentId, snapshotId);
  const html = await artifact(reportV2Url(scanId, assessmentId, snapshotId, 'html'), 'html', signal);
  const htmlText = await html.text();
  if (!/^\s*<!doctype html>/i.test(htmlText) || !htmlText.includes('openguard-html-renderer')) throw new Error('后端 HTML 报告内容无效，已停止展示。');
  return { document, html: htmlText };
}

// Validate the saved artifact before creating any browser download. These are
// transport integrity checks, not a new source or license acceptance decision.
const MAX_REPORT_DOWNLOAD_BYTES = 32 * 1024 * 1024;
async function verifiedDownloadBytes(response: Response): Promise<Uint8Array<ArrayBuffer>> {
  const invalid = () => new Error('报告附件完整性校验失败，未保存；原归档保持不变。');
  const digestHeader = response.headers.get('Content-Digest');
  const etag = response.headers.get('ETag');
  if (response.status !== 200 || !/^sha-256=:[A-Za-z0-9+/]{43}=:$/.test(digestHeader ?? '') ||
      !/^"sha256:[a-f0-9]{64}"$/.test(etag ?? '')) throw invalid();
  const declared = response.headers.get('Content-Length');
  if (declared !== null && (!/^[1-9]\d*$/.test(declared) || Number(declared) > MAX_REPORT_DOWNLOAD_BYTES))
    throw new Error('报告附件为空或超过下载大小上限，未保存。');
  if (!response.body) throw invalid();
  const reader = response.body.getReader(), chunks: Uint8Array[] = [];
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > MAX_REPORT_DOWNLOAD_BYTES) throw new Error('报告附件超过下载大小上限，未保存。');
      chunks.push(value);
    }
    if (!size || (declared !== null && Number(declared) !== size)) throw invalid();
  } catch (error) {
    await reader.cancel().catch(() => {});
    throw error;
  } finally { reader.releaseLock(); }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  const hex = Array.from(hash, x => x.toString(16).padStart(2, '0')).join('');
  const base64 = btoa(Array.from(hash, x => String.fromCharCode(x)).join(''));
  if (etag !== `"sha256:${hex}"` || digestHeader !== `sha-256=:${base64}:`) throw invalid();
  return bytes;
}

export async function downloadReportV2(scanId: string, assessmentId: string, snapshotId: string, format: 'json' | 'html') {
  const response = await artifact(reportV2Url(scanId, assessmentId, snapshotId, format), format);
  const bytes = await verifiedDownloadBytes(response);
  let text: string;
  try { text = new TextDecoder('utf-8', { fatal: true }).decode(bytes); }
  catch { throw new Error('报告附件文字编码无效，未保存。'); }
  if (format === 'json') {
    let parsed: unknown;
    try { parsed = JSON.parse(text); }
    catch { throw new Error('报告 JSON 附件无法解析，未保存。'); }
    validateReportDocument(parsed, scanId, assessmentId, snapshotId);
  } else if (!/^\s*<!doctype html>/i.test(text) || !/<meta\s+name="openguard-html-renderer"\s+content="[^"]+"\s*\/?\s*>/i.test(text)) {
    throw new Error('后端 HTML 报告内容无效，未保存。');
  }
  const blob = new Blob([bytes], { type: format === 'json' ? 'application/json' : 'text/html;charset=utf-8' });
  const objectUrl = URL.createObjectURL(blob);
  try {
    const link = document.createElement('a');
    link.href = objectUrl;
    link.download = `openguard-${snapshotId}.${format}`;
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally { setTimeout(() => URL.revokeObjectURL(objectUrl), 1000); }
}


// Local navigation hints only: never a server report list or proof that a report
// still exists. Every selection is reopened through the exact bound GET above.
export type ReportReference = {
  scanId: string;
  assessmentId: string;
  assessmentVersion: number;
  snapshotId: string;
  createdAt: string;
};
function reportReferenceKey(scanId: string, assessmentId: string) {
  return `openguard.report-references.v1:${JSON.stringify([
    (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/$/, ''), scanId, assessmentId,
  ])}`;
}
export function readReportReferences(scanId: string, assessmentId: string): ReportReference[] {
  if (!scanId || !assessmentId) return [];
  try {
    const raw = localStorage.getItem(reportReferenceKey(scanId, assessmentId));
    if (!raw || raw.length > 32_000) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed) || parsed.length > 10) return [];
    const valid = parsed.every(ref => row(ref) && ref.scanId === scanId && ref.assessmentId === assessmentId &&
      typeof ref.snapshotId === 'string' && /^[A-Za-z0-9_-]{1,160}$/.test(ref.snapshotId) &&
      Number.isInteger(ref.assessmentVersion) && Number(ref.assessmentVersion) > 0 &&
      typeof ref.createdAt === 'string' && Number.isFinite(Date.parse(ref.createdAt)));
    if (!valid || new Set(parsed.map(ref => ref.snapshotId)).size !== parsed.length) return [];
    return parsed as ReportReference[];
  } catch { return []; }
}
export function rememberReportReference(document: ReportDocument): boolean {
  try {
    const { scan_id: scanId } = document.binding.scan_ref;
    const { assessment_id: assessmentId, version: assessmentVersion } = document.binding.assessment_ref;
    validateReportDocument(document, scanId, assessmentId, document.snapshot_id);
    if (!/^[A-Za-z0-9_-]{1,160}$/.test(document.snapshot_id) || assessmentVersion < 1) return false;
    const reference: ReportReference = { scanId, assessmentId, assessmentVersion,
      snapshotId: document.snapshot_id, createdAt: document.created_at };
    const previous = readReportReferences(scanId, assessmentId).filter(ref => ref.snapshotId !== reference.snapshotId);
    localStorage.setItem(reportReferenceKey(scanId, assessmentId), JSON.stringify([reference, ...previous].slice(0, 10)));
    return true;
  } catch { return false; }
}

const indexScanId = /^scn_(?:[0-9a-hjkmnp-tv-z]{26}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/;
const indexAssessmentId = /^asm_(?:[0-9a-hjkmnp-tv-z]{26}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/;
const indexSnapshotId = /^rptv2_(?:[0-9a-hjkmnp-tv-z]{26}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/;
type IndexFormat = "json" | "html";
export type ReportIndexItem = {
  snapshot_id: string; scan_id: string; assessment_id: string; schema_version: ReportV2Version;
  created_at: string; content_hash: string; project_name: string | null; overall_decision: string | null;
  artifact_formats: IndexFormat[]; download_urls: Partial<Record<IndexFormat, string>>;
};
export type ReportIndexOptions = { limit: number; offset: number; scanId?: string; assessmentId?: string };

export function decodeReportIndex(raw: unknown, expected?: ReportIndexOptions) {
  function invalid(): never { throw new Error("归档总索引身份或下载地址不符合接口约定。"); }
  const page = decodePage(raw, "openguard-report-v2-index/1", (item): ReportIndexItem => {
    if (!row(item) || !isText(item.scan_id) || !indexScanId.test(item.scan_id) ||
      !isText(item.assessment_id) || !indexAssessmentId.test(item.assessment_id) ||
      !isText(item.snapshot_id) || !indexSnapshotId.test(item.snapshot_id) ||
      !reportVersion(item.schema_version) || !isUtc(item.created_at) || !hash(item.content_hash) ||
      !isNullableText(item.project_name) || !isNullableText(item.overall_decision) ||
      !Array.isArray(item.artifact_formats) || !item.artifact_formats.length ||
      !item.artifact_formats.every(value => value === "html" || value === "json") ||
      new Set(item.artifact_formats).size !== item.artifact_formats.length ||
      !row(item.download_urls) || Object.keys(item.download_urls).length !== item.artifact_formats.length ||
      (expected?.scanId && expected.scanId !== item.scan_id) ||
      (expected?.assessmentId && expected.assessmentId !== item.assessment_id)) return invalid();
    const path = "/api/v1" + reportSnapshotPath(item.scan_id, item.assessment_id, item.snapshot_id);
    for (const format of item.artifact_formats) {
      if (item.download_urls[format] !== path + "?format=" + format) return invalid();
    }
    return item as ReportIndexItem;
  }, expected);
  if (new Set(page.items.map(item => item.snapshot_id)).size !== page.items.length) return invalid();
  return page;
}

export async function readReportIndex(options: ReportIndexOptions, signal?: AbortSignal) {
  const query = new URLSearchParams({ limit: String(options.limit), offset: String(options.offset) });
  if (options.scanId) query.set("scan_id", options.scanId);
  if (options.assessmentId) query.set("assessment_id", options.assessmentId);
  return decodeReportIndex(await request("/report-v2/snapshots?" + query, { method: "GET", cache: "no-store" }, signal, 200), options);
}
