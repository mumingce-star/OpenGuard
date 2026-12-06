import type { Scan } from "../types/domain";
import { ApiError, request } from "./scans";
import { relativePath } from "./dependencyEvidence";
import { isCount, isRecord, isText } from "./workbenchWire";
import { readWorkbenchAttachment } from "./workbenchAttachment";

export const sarifLevels = ["error", "warning", "note"] as const;
export const sarifStates = ["new", "unchanged", "absent"] as const;
export type SarifLevel = typeof sarifLevels[number];
export type SarifState = typeof sarifStates[number];
export type SarifOptions = { baseScanId?: string; targetLicense?: string };
export type SarifFinding = {
  ruleId: string; level: SarifLevel; message: string; baselineState?: SarifState;
  locations: { path: string; line?: number; column?: number }[];
};
export type SarifRun = {
  tool: string; toolVersion: string; findings: SarifFinding[];
  baselineCounts?: Record<SarifState, number>;
  warnings: { field: string; before: string; after: string; message: string }[];
};

const idPattern = /^scn_(?:[0-9a-hjkmnp-tv-z]{26}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/;
const mediaType = "application/sarif+json";
const usageLabels = { commercial: "商业使用", distributed: "对外分发", modified: "已修改", network_service: "网络服务" };

export function canExportSarif(scan: Pick<Scan, "mode" | "status">) {
  return scan.mode === "api" && (scan.status === "completed" || scan.status === "partial");
}

export function sarifPath(scanId: string, options: SarifOptions = {}, download = false) {
  if (!idPattern.test(scanId) || (options.baseScanId && (!idPattern.test(options.baseScanId) || options.baseScanId === scanId))) {
    throw new Error("SARIF 扫描编号无效。");
  }
  const query = new URLSearchParams();
  if (options.baseScanId) query.set("base_scan_id", options.baseScanId);
  if (options.targetLicense) query.set("target_license", options.targetLicense);
  if (download) query.set("download", "true");
  return "/scans/" + encodeURIComponent(scanId) + "/sarif" + (query.size ? "?" + query : "");
}

function invalid(): never {
  throw new Error("SARIF 2.1.0 响应不符合接口约定。");
}

function isOneOf<T extends string>(value: unknown, choices: readonly T[]): value is T {
  return typeof value === "string" && choices.includes(value as T);
}

function contextValue(value: unknown) {
  if (value === null) return "未指定";
  if (typeof value === "string") return value;
  if (!isRecord(value) || Object.keys(value).length !== 4 ||
    !Object.keys(usageLabels).every(key => typeof value[key] === "boolean")) return invalid();
  return Object.entries(usageLabels).filter(([key]) => value[key]).map(([, label]) => label).join("、") || "无用途标记";
}

function decodeFinding(value: unknown): SarifFinding {
  if (!isRecord(value) || !isText(value.ruleId) || !isOneOf(value.level, sarifLevels) ||
    !isRecord(value.message) || !isText(value.message.text) ||
    (value.baselineState !== undefined && !isOneOf(value.baselineState, sarifStates))) return invalid();
  if (value.baselineState === "absent" && value.level !== "note") return invalid();
  if (value.locations !== undefined && !Array.isArray(value.locations)) return invalid();
  const locations = (value.locations ?? []).map(location => {
    if (!isRecord(location) || !isRecord(location.physicalLocation) ||
      !isRecord(location.physicalLocation.artifactLocation)) return invalid();
    const { uri } = location.physicalLocation.artifactLocation;
    const region = location.physicalLocation.region;
    if (!relativePath(uri) || (region !== undefined && !isRecord(region))) return invalid();
    const line = region?.startLine;
    const column = region?.startColumn;
    if ([line, column].some(entry => entry !== undefined && (!isCount(entry) || entry < 1))) return invalid();
    return { path: uri, line: line as number | undefined, column: column as number | undefined };
  });
  return { ruleId: value.ruleId, level: value.level, message: value.message.text, baselineState: value.baselineState, locations };
}

export function decodeSarif(value: unknown, compared: boolean): SarifRun {
  if (!isRecord(value) || value.version !== "2.1.0" || !Array.isArray(value.runs) || value.runs.length !== 1) return invalid();
  const run = value.runs[0];
  if (!isRecord(run) || !isRecord(run.tool) || !isRecord(run.tool.driver) ||
    !isText(run.tool.driver.name) || !isText(run.tool.driver.semanticVersion) ||
    !Array.isArray(run.results) || !Array.isArray(run.invocations) || !isRecord(run.invocations[0]) ||
    !isRecord(run.invocations[0].properties)) return invalid();

  const findings = run.results.map(decodeFinding);
  const props = run.invocations[0].properties;
  let baselineCounts: SarifRun["baselineCounts"];
  let warnings: SarifRun["warnings"] = [];
  if (compared) {
    const counts = props.baseline_counts;
    if (props.baseline_compared !== true || !isRecord(counts) ||
      !isCount(counts.new) || !isCount(counts.unchanged) || !isCount(counts.absent) ||
      !findings.every(row => row.baselineState !== undefined) ||
      !sarifStates.every(key => counts[key] === findings.filter(row => row.baselineState === key).length) ||
      !Array.isArray(props.context_warnings)) return invalid();
    baselineCounts = { new: counts.new, unchanged: counts.unchanged, absent: counts.absent };
    warnings = props.context_warnings.map(warning => {
      if (!isRecord(warning) || !isText(warning.field) || !isText(warning.message)) return invalid();
      return { field: warning.field, message: warning.message, before: contextValue(warning.baseline), after: contextValue(warning.current) };
    });
  } else if (props.baseline_counts !== undefined || props.baseline_compared !== undefined ||
    findings.some(row => row.baselineState !== undefined)) return invalid();
  return { tool: run.tool.driver.name, toolVersion: run.tool.driver.semanticVersion, findings, baselineCounts, warnings };
}

export async function readSarif(scanId: string, options: SarifOptions, signal?: AbortSignal) {
  const raw = await request(sarifPath(scanId, options), { method: "GET", cache: "no-store" }, signal, 200);
  return decodeSarif(raw, !!options.baseScanId);
}

export async function downloadSarif(scanId: string, options: SarifOptions, signal?: AbortSignal) {
  const blob = await readWorkbenchAttachment(sarifPath(scanId, options, true), mediaType, signal);
  const value: unknown = JSON.parse(await blob.text());
  decodeSarif(value, !!options.baseScanId);
  return { blob, filename: "openguard-" + scanId + ".sarif.json" };
}

export function sarifError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === "not_ready") return "扫描尚未就绪。请在完成或部分完成后重试。";
    if (error.code === "not_comparable") return "所选扫描当前无法导出或用于比较。";
    if (error.code === "policy_source_unavailable") return "当前扫描或策略来源无法核验，SARIF 暂不可用。";
    if (error.status === 400) return "SARIF 条件无效，请核对基线和目标许可证。";
  }
  return error instanceof Error ? error.message : "无法读取 SARIF。";
}
