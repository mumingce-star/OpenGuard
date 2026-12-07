import { decodeProjectCoverage } from "./projectCoverage";
import type { DeclarationSnapshot } from '../types/domain';
import type { Scan, Mode, Handling, ScanInput, ReportFormat, ResourceType, RiskGrouping, FactVerification } from "../types/domain";
import { createSnapshot, type Scenario } from "../mocks/data";
import { validateGithub, validateZip } from "./model";
import { relativePath } from "./dependencyEvidence";
import { parseProgressEvents } from "./progressEvents";
import { accountAuthEnabled, accountRequestOptions, handleAccountResponse } from './auth';
export const defaultMode: Mode =
  import.meta.env.VITE_DATA_MODE === "mock" ? "mock" : "api";
const base = (
  import.meta.env.VITE_API_BASE_URL || "/api/v1"
).replace(/\/$/, "");
const mb = Number(import.meta.env.VITE_MAX_ZIP_MB);
export const zipLimit = Number.isFinite(mb) && mb > 0 ? mb * 1024 * 1024 : null;
const key = (id: string) => "openguard:scan:v2:" + id;
function record(x: unknown): x is Record<string, unknown> {
  return !!x && typeof x === "object" && !Array.isArray(x);
}
function text(x: unknown): x is string {
  return typeof x === "string";
}
function nullable(x: unknown) {
  return x === null || text(x);
}
function strings(x: unknown): x is string[] {
  return Array.isArray(x) && x.every(text);
}
function one(x: unknown, options: string[]) {
  return text(x) && options.includes(x);
}
const factStatuses: FactVerification[] = [
  "verified",
  "pending",
  "unknown",
  "not_applicable",
  "rejected",
];
function factStatus(x: unknown, fallback: FactVerification = "unknown"): FactVerification {
  if (x === undefined || x === null) return fallback;
  if (!one(x, factStatuses)) throw new Error("后端核验状态不符合冻结 API 契约。");
  return x as FactVerification;
}
function unique(items: Record<string, unknown>[]) {
  return (
    items.every((x) => text(x.id) && x.id.length > 0) &&
    new Set(items.map((x) => x.id)).size === items.length
  );
}
export function validateSnapshot(raw: unknown, mode: Mode, id?: string): Scan {
  const fail = () => {
    throw new Error(
      "任务数据结构不符合前端契约，请检查编号、状态、关联数据及全量快照标记。",
    );
  };
  if (!record(raw)) return fail();
  if (
    !text(raw.id) ||
    !raw.id ||
    (id && raw.id !== id) ||
    raw.mode !== mode ||
    raw.completeness !== "full" ||
    !text(raw.snapshotVersion) ||
    !text(raw.project) ||
    !text(raw.input) ||
    !text(raw.createdAt) ||
    !Number.isFinite(Date.parse(raw.createdAt)) ||
    !nullable(raw.finishedAt) ||
    (text(raw.finishedAt) && !Number.isFinite(Date.parse(raw.finishedAt))) ||
    !nullable(raw.error) ||
    !one(raw.status, ["queued", "running", "completed", "failed", "partial"]) ||
    !strings(raw.stages) ||
    !raw.stages.length ||
    !Number.isInteger(raw.stageIndex) ||
    Number(raw.stageIndex) < 0 ||
    Number(raw.stageIndex) > raw.stages.length ||
    !Array.isArray(raw.resources) ||
    !Array.isArray(raw.risks) ||
    !Array.isArray(raw.evidence)
  )
    return fail();
  if (raw.status === "completed" && raw.stageIndex !== raw.stages.length)
    return fail();
  if (
    !raw.resources.every(record) ||
    !raw.risks.every(record) ||
    !raw.evidence.every(record)
  )
    return fail();
  const resources = raw.resources as Record<string, unknown>[],
    risks = raw.risks as Record<string, unknown>[],
    evidence = raw.evidence as Record<string, unknown>[];
  if (!unique(resources) || !unique(risks) || !unique(evidence)) return fail();
  for (const r of resources)
    if (
      !text(r.name) ||
      !one(r.type, [
        "Package",
        "Model",
        "Dataset",
        "API",
        "Service",
        "Asset",
      ]) ||
      !nullable(r.version) ||
      !nullable(r.origin) ||
      !nullable(r.license) ||
      !one(r.licenseStatus, ["confirmed", "review_required", "unknown"]) ||
      !strings(r.evidenceIds) ||
      (r.provider !== undefined && !nullable(r.provider)) ||
      (r.ecosystem !== undefined && !nullable(r.ecosystem)) ||
      (r.authorizationStatus !== undefined && !one(r.authorizationStatus, factStatuses)) ||
      (r.licenseVerification !== undefined && !one(r.licenseVerification, factStatuses)) ||
      (r.detectedBy !== undefined && !strings(r.detectedBy)) ||
      (r.confidence !== undefined && r.confidence !== null &&
        (typeof r.confidence !== "number" || !Number.isFinite(r.confidence) || r.confidence < 0 || r.confidence > 1))
    )
      return fail();
  for (const r of risks)
    if (
      !text(r.title) ||
      !text(r.resourceId) ||
      !resources.some((x) => x.id === r.resourceId) ||
      !one(r.severity, ["critical", "high", "medium", "low"]) ||
      !one(r.handling, ["open", "reviewing", "resolved"]) ||
      !one(r.verification, ["unverified", "passed", "failed"]) ||
      !nullable(r.fact) ||
      !nullable(r.conclusion) ||
      !nullable(r.remediation) ||
      !strings(r.evidenceIds) ||
      !record(r.ai) ||
      !one(r.ai.status, ["ready", "failed", "unavailable"]) ||
      !nullable(r.ai.text)
    )
      return fail();
  for (const e of evidence)
    if (
      !one(e.kind, ["code", "license", "rule"]) ||
      !text(e.label) ||
      !text(e.source) ||
      !nullable(e.text) ||
      (e.verificationStatus !== undefined && !one(e.verificationStatus, factStatuses)) ||
      (e.path !== undefined && !text(e.path)) ||
      (e.url !== undefined && !text(e.url)) ||
      (e.startLine !== undefined &&
        (!Number.isInteger(e.startLine) || Number(e.startLine) < 1)) ||
      (e.highlightLines !== undefined &&
        (!Array.isArray(e.highlightLines) ||
          !e.highlightLines.every((n) => Number.isInteger(n) && n > 0)))
    )
      return fail();
  // Missing evidence references intentionally remain visible as "待补充".
  return raw as unknown as Scan;
}
export class ApiError extends Error { constructor(public status: number, message: string, public code?: string, public reason?: string) { super(message); } }
export async function request(
  path: string,
  options: RequestInit = {},
  signal?: AbortSignal,
  expectedStatus?: number,
): Promise<unknown> {
  const timeout = new AbortController();
  const timer = window.setTimeout(() => timeout.abort(), 15000);
  const stop = () => timeout.abort();
  signal?.addEventListener("abort", stop, { once: true });
  try {
    if (signal?.aborted) timeout.abort();
    const response = await fetch(base + path, accountRequestOptions({
      ...options,
      signal: timeout.signal,
    }));
    handleAccountResponse(response.status);
    if (!response.ok) {
      const payload = await response.json().catch(() => null);
      const detail = payload?.error;
      throw new ApiError(response.status, `接口请求失败（HTTP ${response.status}）` + (detail?.message ? `：${detail.message} (${detail.code})` : "，请检查后端或任务编号。"), detail?.code, detail?.details?.reason);
    }
    if (expectedStatus !== undefined && response.status !== expectedStatus) throw new Error('接口成功状态不符合契约；保存结果待确认。');
    return response.status === 204 ? null : await response.json();
  } catch (e) {
    if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
    if (e instanceof Error && e.name === "AbortError")
      throw new Error("请求超时，请检查后端服务后重试。");
    if (e instanceof TypeError)
      throw new Error(
        "无法连接后端，请检查网络、API 地址与 CORS。不会自动切换演示。",
      );
    throw e;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", stop);
  }
}
type Stored = { scan: Scan; scenario: Scenario; start: number; skip: boolean };
function readStored(id: string): Stored {
  let raw: unknown;
  try {
    raw = JSON.parse(localStorage.getItem(key(id)) ?? "null");
  } catch {
    throw new Error("演示快照无法读取，请主动重新载入演示。");
  }
  if (
    !record(raw) ||
    !record(raw.scan) ||
    !text(raw.scenario) ||
    !["standard", "clean", "empty", "missing", "partial", "failed"].includes(
      raw.scenario,
    ) ||
    typeof raw.start !== "number" ||
    !Number.isFinite(raw.start) ||
    typeof raw.skip !== "boolean"
  )
    throw new Error("未找到该演示任务，可能已清除本地数据。请重新载入演示。");
  return { ...raw, scan: validateSnapshot(raw.scan, "mock", id) } as Stored;
}
function save(s: Stored) {
  try {
    localStorage.setItem(key(s.scan.id), JSON.stringify(s));
  } catch {
    throw new Error("浏览器无法保存演示快照，请允许本地存储或释放空间后重试。");
  }
}
export function createDemo(scenario: Scenario = "standard"): Scan {
  if(accountAuthEnabled)throw new Error('账号工作台仅保存真实扫描，请新建项目扫描。');
  const id = "DEMO-" + crypto.randomUUID().slice(0, 8);
  const scan = createSnapshot(id, scenario);
  save({ scan, scenario, start: Date.now(), skip: false });
  return { ...scan, resources: [], risks: [], evidence: [] };
}
function demoSnapshot(id: string): Scan {
  const stored = readStored(id),
    { scan, scenario } = stored;
  const steps = stored.skip
    ? scan.stages.length
    : Math.max(0, Math.floor((Date.now() - stored.start) / 1200));
  const terminal = steps >= scan.stages.length;
  const failed = scenario === "failed" && steps >= 2;
  return {
    ...scan,
    status: failed
      ? "failed"
      : terminal
        ? scenario === "partial"
          ? "partial"
          : "completed"
        : steps === 0
          ? "queued"
          : "running",
    stageIndex: failed
      ? 2
      : terminal && scenario === "partial"
        ? 5
        : Math.min(steps, scan.stages.length),
    finishedAt:
      terminal || failed
        ? new Date(stored.start + (failed ? 2400 : 8400)).toISOString()
        : null,
    resources: terminal && !failed ? scan.resources : [],
    risks: terminal && !failed ? scan.risks : [],
    evidence: terminal && !failed ? scan.evidence : [],
    error: failed || (terminal && scenario === "partial") ? scan.error : null,
  };
}
const stages = ["安全读取", "文件清单", "依赖扫描", "标准化", "规则判断", "AI 辅助", "报告"];
const stageKeys = ["ingestion", "inventory", "scan", "normalize", "rules", "ai_assist", "report"];
const formats: ReportFormat[] = ["html", "json", "csv", "resource_inventory"];
function object(value: unknown): Record<string, any> {
  if (!record(value)) throw new Error("后端数据不符合冻结 API 契约。");
  return value;
}
function list(value: unknown): Record<string, any>[] {
  if (!Array.isArray(value) || !value.every(record)) throw new Error("后端列表不符合冻结 API 契约。");
  return value;
}
function collection(value: unknown) {
  const dto = object(value), items = list(dto.items);
  if (dto.total !== items.length) throw new Error("后端列表不完整，不能展示为完整结果。");
  return items;
}
function timestamp(primary: unknown, fallback: unknown): string | null {
  if (text(primary) && Number.isFinite(Date.parse(primary))) return primary;
  if (text(fallback) && Number.isFinite(Date.parse(fallback))) return fallback;
  return null;
}
function scanRoute(id: string) { return "/scans/" + encodeURIComponent(id); }
export function scanApiUrl(id: string) { return base + scanRoute(id); }
export function reportDownloadUrl(id: string, format: ReportFormat) {
  if (!formats.includes(format)) throw new Error("未知报告格式。");
  return base + scanRoute(id) + "/report?format=" + format + "&download=true";
}
function grouping(value: unknown, risks: Scan["risks"]): RiskGrouping | undefined {
  if (value === undefined || value === null) return undefined;
  const raw = object(value), groups = list(raw.groups);
  if (!text(raw.version) || !Number.isInteger(raw.finding_count) || !Number.isInteger(raw.resource_count)) throw new Error("后端分组不符合契约。");
  const ids = new Set(risks.map(r => r.id)); const used = new Set<string>();
  const parsed = groups.map(g => {
    if (!text(g.id) || !text(g.category_id) || !text(g.category_name) || !text(g.title) || !text(g.summary) || !strings(g.finding_ids) || !strings(g.resource_ids) || !record(g.severity_counts) || !record(g.advice) || !["group_ai", "historical", "rule", "unavailable"].includes(String(g.advice.kind)) || !text(g.advice.summary) || !strings(g.advice.steps)) throw new Error("后端分组不符合契约。");
    if (g.finding_ids.some(id => !ids.has(id) || used.has(id))) throw new Error("后端分组成员不符合契约。");
    g.finding_ids.forEach(id => used.add(id));
    return g as unknown as RiskGrouping["groups"][number];
  });
  if (raw.finding_count !== risks.length || used.size !== risks.length || raw.resource_count !== new Set(parsed.flatMap(g => g.resource_ids)).size) throw new Error("后端分组计数不符合契约。");
  return { version: raw.version, finding_count: raw.finding_count, resource_count: raw.resource_count, groups: parsed };
}
function workProgress(value: unknown): Scan["workProgress"] {
  if (value === undefined || value === null) return undefined;
  const raw = object(value);
  if (!Number.isFinite(raw.percent) || raw.percent < 0 || raw.percent >= 100 || !text(raw.operation)) throw new Error("后端工作进度不符合契约。");
  return { percent: raw.percent, operation: raw.operation };
}
export function scanPercent(scan: Scan): number {
  const raw = scan.mode === "api" ? scan.progress ?? 0 : scan.stageIndex / scan.stages.length * 100;
  const active = ["queued", "running"].includes(scan.status);
  const recorded = scan.progressEvents?.events.at(-1)?.percent ?? 0;
  return Math.max(0, Math.min(active ? 99 : 100, Math.max(raw, recorded, active && scan.workProgress ? scan.workProgress.percent : 0)));
}
function aiProgress(value: unknown): Scan["aiProgress"] {
  if (value === undefined || value === null) return undefined;
  const raw = object(value), nums = ["groups_total", "groups_done", "requests", "cache_hits", "successful_groups", "elapsed_seconds"];
  if (!nums.every(key => Number.isFinite(raw[key]) && Number(raw[key]) >= 0) || raw.eta_scope !== "ai_stage" || !(raw.eta_seconds === null || (Array.isArray(raw.eta_seconds) && raw.eta_seconds.length === 2 && raw.eta_seconds.every(x => Number.isFinite(x) && x >= 0)))) throw new Error("后端 AI 进度不符合契约。");
  return { groupsTotal: Number(raw.groups_total), groupsDone: Number(raw.groups_done), requests: Number(raw.requests), cacheHits: Number(raw.cache_hits), successfulGroups: Number(raw.successful_groups), elapsedSeconds: Number(raw.elapsed_seconds), etaSeconds: raw.eta_seconds as [number, number] | null, etaScope: "ai_stage" };
}
// Strict, optional projection of the already downloaded immutable scan report.
// Invalid/unavailable provenance disables only the new view, not historical APIs.
export function declarationSnapshotFromReport(id: string, run: any, resourceItems: any[]): DeclarationSnapshot | null {
  const record=(x:any)=>x!==null&&typeof x==='object'&&!Array.isArray(x);
  const identifier=(x:any)=>typeof x==='string'&&/^[A-Za-z0-9_.:-]{1,200}$/.test(x);
  const uniqueIds=(x:any)=>Array.isArray(x)&&x.every(identifier)&&new Set(x).size===x.length;
  const version=(x:any)=>x===null||typeof x==='string';
  if(!record(run)||run.id!==id||!record(run.project)||!version(run.project.revision)
    ||![run.components,run.ai_assets,run.licenses,run.evidence].every(Array.isArray))return null;
  const rs=[...run.components,...run.ai_assets],licenses=new Map<string,any>(),es=new Map<string,any>();
  if(rs.length!==resourceItems.length||new Set(rs.map(r=>r?.id)).size!==rs.length)return null;
  for(const l of run.licenses){
    if(!record(l)||!identifier(l.id)||licenses.has(l.id)||typeof l.expression!=='string'||!l.expression
      ||!Array.isArray(l.normalized_ids)||!l.normalized_ids.every((x:any)=>typeof x==='string'&&x.length>0)||!uniqueIds(l.evidence_ids))return null;
    licenses.set(l.id,l);
  }
  for(const e of run.evidence){
    if(!record(e)||!identifier(e.id)||es.has(e.id))return null;
    const h=e.content_hash;
    if(h!==null&&h!==undefined&&(!record(h)||typeof h.algorithm!=='string'||typeof h.value!=='string'))return null;
    if(h?.algorithm==='sha256'&&!/^[0-9a-f]{64}$/.test(h.value))return null;
    es.set(e.id,{evidence_id:e.id,source_sha256:h?.algorithm==='sha256'?h.value:null});
  }
  const output:DeclarationSnapshot['resources']=[];
  for(const r of rs){
    if(!record(r)||!identifier(r.id)||!version(r.version)||!uniqueIds(r.evidence_ids)||!r.evidence_ids.every((e:string)=>es.has(e)))return null;
    const matches=resourceItems.filter(w=>w?.resource?.id===r.id);
    if(matches.length!==1)return null;
    const current=matches[0].resource;
    if(current.version!==r.version||current.license_expression_id!==r.license_expression_id||!uniqueIds(current.evidence_ids)
      ||current.evidence_ids.length!==r.evidence_ids.length||!current.evidence_ids.every((e:string)=>r.evidence_ids.includes(e)))return null;
    if(r.license_expression_id!==null&&!identifier(r.license_expression_id))return null;
    const l=r.license_expression_id===null?null:licenses.get(r.license_expression_id);
    if(r.license_expression_id!==null&&!l)return null;
    if(l&&!l.evidence_ids.every((e:string)=>es.has(e)))return null;
    output.push({resource_id:r.id,version:r.version,resource_evidence_ids:[...r.evidence_ids],
      license_expression_id:r.license_expression_id,expression:l?.expression??'UNOBSERVED',normalized_ids:l?[...l.normalized_ids]:[],
      declaration_evidence_ids:l?[...l.evidence_ids]:[],evidence:l?l.evidence_ids.map((e:string)=>({...es.get(e)})):[]});
  }
  return {scan_id:id,project_revision:run.project.revision,resources:output};
}

function usageFromProject(project: unknown): Scan["declaredUsage"] {
  if (!record(project)) return undefined;
  const usage = project.usage;
  if (usage == null) return null;
  if (!record(usage)) return undefined;
  const fields = ["commercial", "distributed", "modified", "network_service"] as const;
  const result = { commercial: null, distributed: null, modified: null, network_service: null } as NonNullable<Scan["declaredUsage"]>;
  for (const key of fields) {
    const value = usage[key];
    if (value != null && typeof value !== "boolean") return undefined;
    result[key] = value ?? null;
  }
  return result;
}

export function adaptApiScan(id: string, statusRaw: unknown, resourceRaw: unknown, riskRaw: unknown, evidenceRaw: unknown[], runRaw: unknown = null, available: ReportFormat[] = [], progressEvents?: Scan["progressEvents"]): Scan {
  const state = object(statusRaw);
  if (state.scan_id !== id || !one(state.status, ["queued", "running", "completed", "partial", "failed", "cancelled"]) || !Number.isInteger(state.progress) || state.progress < 0 || state.progress > 100 || !["queued", "completed", ...stageKeys].includes(state.stage)) throw new Error("后端状态不符合冻结 API 契约。");
  const run = runRaw === null ? null : object(runRaw);
  if (run && (run.id !== id || run.status !== state.status)) throw new Error("报告与当前任务不一致。");
  const licenses = run ? list(run.licenses) : [];
  const remediations = run ? list(run.remediations) : [];
  const runEvidence = new Map((Array.isArray(run?.evidence) ? list(run.evidence) : []).map(entry => [entry.id, entry]));
  const resources: Scan["resources"] = collection(resourceRaw).map(w => {
    const r = object(w.resource), lic = licenses.find(l => l.id === r.license_expression_id);
    if (!text(r.id) || !text(r.name) || !strings(r.evidence_ids) || !["component", "ai_asset"].includes(w.kind)) throw new Error("后端资源不符合冻结 API 契约。");
    const types: Record<string, ResourceType> = { model: "Model", dataset: "Dataset", api: "API", service: "Service", asset: "Asset" };
    const type = w.kind === "component" ? "Package" : types[r.asset_type];
    if (!type) throw new Error("未知资源类型。");
    if (r.detected_by !== undefined && !strings(r.detected_by)) throw new Error("后端资源发现来源不符合冻结 API 契约。");
    if (r.confidence !== undefined && (typeof r.confidence !== "number" || !Number.isFinite(r.confidence) || r.confidence < 0 || r.confidence > 1)) throw new Error("后端资源置信度不符合冻结 API 契约。");
    const licenseVerification = factStatus(lic?.verification_status);
    const authorizationStatus = w.kind === "ai_asset" ? factStatus(r.authorization_status) : "unknown";
    const rootPaths = new Set<string>();
    if (w.kind === "component" && r.component_type === "application") {
      for (const id of r.evidence_ids) {
        const ref = runEvidence.get(id);
        if (ref?.producer?.name !== "openguard.root-package-manifest" || typeof ref.locator !== "string") continue;
        const path = ref.locator.split(":")[0];
        if (relativePath(path)) rootPaths.add(path);
      }
    }
    const manifestPath = rootPaths.size === 1 ? rootPaths.values().next().value : undefined;
    return { id: r.id, name: r.name, type, version: r.version ?? null, origin: r.source_url ?? r.purl ?? null,
      ...(manifestPath ? { manifestPath } : {}),
      provider: w.kind === "ai_asset" && typeof r.provider === "string" ? r.provider : null,
      ecosystem: w.kind === "component" && typeof r.ecosystem === "string" ? r.ecosystem : null,
      authorizationStatus, licenseVerification,
      detectedBy: r.detected_by ?? [], confidence: typeof r.confidence === "number" ? r.confidence : null,
      license: lic?.expression ?? null, licenseStatus: licenseVerification === "verified" ? "confirmed" : lic ? "review_required" : "unknown", evidenceIds: r.evidence_ids };
  });
  const risks: Scan["risks"] = collection(riskRaw).map(r => {
    if (!text(r.id) || !text(r.title) || !resources.some(x => x.id === r.resource_id) || !one(r.severity, ["info", "low", "medium", "high"]) || !one(r.outcome, ["pass", "warning", "review_required", "unknown"]) || !strings(r.evidence_ids)) throw new Error("后端风险不符合冻结 API 契约。");
    const rem = remediations.find(x => x.id === r.remediation_id && x.finding_id === r.id);
    const advice = rem ? [rem.summary, ...rem.steps].join("\n") : null;
    const ai = rem?.generated_by?.type === "ai";
    const aiText = ai && typeof rem.summary === "string" && rem.summary.startsWith("【资源级AI解释】")
      ? rem.summary.split("\n【扫描事实】")[0] : advice;
    return { id: r.id, resourceId: r.resource_id, title: r.title, severity: r.severity, outcome: r.outcome, ruleId: typeof r.rule_id === "string" ? r.rule_id : undefined,
      handling: "open", verification: "unverified", fact: r.trigger, conclusion: r.description,
      remediation: advice, ai: { status: ai ? "ready" : "unavailable", text: ai ? aiText : null }, evidenceIds: r.evidence_ids };
  });
  const evidence: Scan["evidence"] = evidenceRaw.map(raw => {
    const e = object(raw);
    if (!text(e.id) || !text(e.locator) || !text(e.detected_by)) throw new Error("后端证据不符合冻结 API 契约。");
    return { id: e.id, sourceKind: typeof e.kind === "string" ? e.kind : undefined, kind: e.kind === "license_text" ? "license" : "code", label: e.locator, source: e.detected_by,
      ...(e.kind === "url" ? { url: e.locator } : { path: e.locator }),
      ...(e.start_line ? { startLine: e.start_line } : {}), text: e.excerpt ?? null,
      verificationStatus: factStatus(e.verification_status) };
  });
  const errors = list(state.errors);
  if (errors.some(e => !text(e.code) || !text(e.message))) throw new Error("后端诊断不符合冻结 API 契约。");
  const scanMode = state.scan_mode === "single-root" ? "single-root" : "monorepo";
  if (state.scan_mode !== undefined && state.scan_mode !== scanMode) throw new Error("扫描范围不符合 API 契约。");
  return { id, mode: "api", scanMode, declaredUsage: usageFromProject(run?.project), project: run?.project?.name ?? progressEvents?.project_name ?? "扫描任务", revision: typeof run?.project?.revision === "string" ? run.project.revision : null, input: run?.project?.source ?? progressEvents?.source ?? "未提供",
    // Status is the live source while a scan runs.  A JSON report is only
    // available after it reaches a terminal state, so retain it as a
    // backwards-compatible fallback for older API responses.
    createdAt: timestamp(state.created_at, run?.created_at), startedAt: timestamp(state.started_at, run?.started_at), finishedAt: timestamp(state.finished_at, run?.finished_at),
    status: state.status, stages: run?.provenance?.ai_enabled === false ? stages.map(label => label === "AI 辅助" ? "AI 辅助（本次未启用）" : label) : stages, stageIndex: state.stage === "completed" ? stages.length : Math.max(0, stageKeys.indexOf(state.stage)), progress: state.progress,
    workProgress: workProgress(state.work_progress), aiProgress: aiProgress(state.ai_progress), diagnostics: errors.map(e => ({ ...e, code: e.code, message: e.message })),
    error: errors.length ? errors.map(e => `${e.code}: ${e.message}`).join("；") : null,
    resources, ...decodeProjectCoverage(resourceRaw), risks, evidence, grouping: grouping(object(riskRaw).grouping, risks), resultsReady: ["completed", "partial"].includes(state.status), completeness: "full", snapshotVersion: run?.contract_version ?? "P0 API", declarationSnapshot: declarationSnapshotFromReport(id,run,collection(resourceRaw)), reportFormats: available };
}
export async function getScan(id: string, mode: Mode, signal?: AbortSignal): Promise<Scan> {
  if(accountAuthEnabled&&mode!=='api')throw new Error('账号工作台不读取合成演示任务。');
  if (mode === "mock") return demoSnapshot(id);
  const path = scanRoute(id), status = object(await request(path, {}, signal));
  const progressEvents = import.meta.env.VITE_PROGRESS_EVENTS === "1"
    ? parseProgressEvents(await request(path + "/progress-events", {}, signal), id) : undefined;
  if (!["completed", "partial"].includes(status.status)) {
    return { ...adaptApiScan(id, status, { items: [], total: 0 }, { items: [], total: 0 }, [], null, [], progressEvents), ...(progressEvents ? { progressEvents } : {}) };
  }
  const [resources, risks] = await Promise.all([request(path + "/resources", {}, signal), request(path + "/risks", {}, signal)]);
  const resourceItems = collection(resources), riskItems = collection(risks);
  let run: unknown = null;
  const available: ReportFormat[] = [];
  if (["completed", "partial"].includes(status.status)) {
    for (const format of formats) {
      try { const meta = object(await request(path + "/report?format=" + format, {}, signal));
        if (meta.format !== format) throw new Error("报告格式不一致。");
        available.push(format);
      } catch (error) { if (!(error instanceof ApiError && error.status === 409 && error.code === "report_not_ready" && error.reason === "not_generated")) throw error; }
    }
    if (available.includes("json")) run = object(await request(path + "/report?format=json&download=true", {}, signal)).scan_run;
  }
  const ids = [...new Set<string>([
    ...resourceItems.flatMap(w => object(w.resource).evidence_ids ?? []), ...riskItems.flatMap(r => r.evidence_ids ?? []),
    ...(run ? list(object(run).evidence).map(e => e.id) : [])
  ])];
  // The persisted JSON report already contains the immutable evidence snapshot.
  // Check its task identity before reusing it; fetch only genuinely missing IDs.
  const snapshot = run ? object(run) : null;
  if (snapshot && (snapshot.id !== id || snapshot.status !== status.status)) throw new Error("报告与当前任务不一致。");
  const evidence = snapshot ? [...list(snapshot.evidence)] : [];
  const seen = new Set<string>();
  for (const item of evidence) {
    if (!text(item.id) || !item.id || seen.has(item.id)) throw new Error("报告证据编号无效或重复。");
    seen.add(item.id);
  }
  const missing = ids.filter(id => !seen.has(id));
  for (let i = 0; i < missing.length; i += 8) {
    const batch = missing.slice(i, i + 8);
    evidence.push(...await Promise.all(batch.map(async e => {
      const item = object(await request(path + "/evidence/" + encodeURIComponent(e), {}, signal));
      if (item.id !== e) throw new Error("证据与请求编号不一致。");
      return item;
    })));
  }
  return { ...adaptApiScan(id, status, resources, risks, evidence, run, available, progressEvents), ...(progressEvents ? { progressEvents } : {}) };
}
export function skipDemo(id: string) {
  const s = readStored(id);
  s.skip = true;
  save(s);
}
export function restartDemo(id: string) {
  const s = readStored(id);
  save({
    scan: createSnapshot(id, s.scenario),
    scenario: s.scenario,
    start: Date.now(),
    skip: false,
  });
}
export async function updateHandling(
  id: string,
  riskId: string,
  handling: Handling,
  mode: Mode,
): Promise<void> {
  if (mode === "mock") {
    const s = readStored(id);
    const r = s.scan.risks.find((r) => r.id === riskId);
    if (!r) throw new Error("风险编号不存在。");
    r.handling = handling;
    save(s);
  } else throw new Error("当前真实扫描结果只读，未提供处理状态修改接口。");
}
export async function createApiScan(input: ScanInput, requestId: string): Promise<Pick<Scan, "id" | "mode">> {
  const error = input.kind === "github" ? validateGithub(input.url ?? "") : validateZip(input.file ?? null, zipLimit);
  if (error) throw new Error(error);
  if (input.resolveLocalMaterials === true) throw new Error("当前扫描接口尚未接入本地材料留存选项，请关闭该选项后再提交。");
  let body: BodyInit;
  const headers: Record<string, string> = {};
  if (input.kind === "zip") {
    const form = new FormData();
    form.append("source_type", "zip");
    form.append("idempotency_key", requestId);
    form.append("file", input.file!);
    if (input.singleRoot === true) form.append("single_root", "true");
    if (input.usage) form.append("usage", JSON.stringify(input.usage));
    body = form;
  } else {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify({ source_type: "git", source: input.url?.trim(), idempotency_key: requestId, ...(input.singleRoot === true ? { single_root: true } : {}), ...(input.usage ? { usage: input.usage } : {}) });
  }
  const accepted = object(await request("/scans", { method: "POST", headers, body }));
  if (!text(accepted.scan_id) || !accepted.scan_id || !one(accepted.status, ["queued", "running", "completed", "partial", "failed", "cancelled"]) || accepted.status_url !== "/api/v1/scans/" + accepted.scan_id) throw new Error("创建响应不符合冻结 API 契约。");
  return { id: accepted.scan_id, mode: "api" };
}
