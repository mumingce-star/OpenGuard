import { compatibilityStatuses, type CompatibilityStatus, type CompatibilityUsageSummary } from "./licenseCompatibility";
import { ApiError, request } from "./scans";
import { isCount, isNullableText, isRecord, isText, isTextList } from "./workbenchWire";

export const legalDisclaimer = "OpenGuard 不构成法律意见";
const severities = ["high", "medium", "low", "info"] as const;
export const expressionUsageLabels: Record<keyof CompatibilityUsageSummary, string> = {
  commercial: "商业使用", distributed: "对外分发", modified: "已修改", network_service: "网络服务",
};

type RuleSeverity = typeof severities[number];
export type RuleFilters = { q?: string; severity?: RuleSeverity; action?: string };
export type ObligationRule = {
  id: string; version: string; license_ids: string[]; severity: RuleSeverity; title: string;
  obligation: { action: string; trigger: string; description: string };
  remediation: { summary: string; steps: string[] };
};
export type RulesCatalog = {
  schema_version: "openguard-rules-catalog/1"; ruleset_version: string; total_rules: number; filtered_total: number;
  supported_spdx_count: number; supported_targets: string[]; allowed_with_exceptions: string[];
  severity_counts: Record<RuleSeverity, number>; action_counts: Record<string, number>; rules: ObligationRule[];
};

function invalid(): never { throw new Error("规则目录或 SPDX 试算响应不符合接口约定。"); }

function decodeRule(raw: unknown): ObligationRule {
  if (!isRecord(raw) || !isText(raw.id) || !isText(raw.version) || !isText(raw.title) || !isTextList(raw.license_ids) ||
    !severities.some(item => item === raw.severity) || !isRecord(raw.obligation) || !isText(raw.obligation.action) ||
    !isText(raw.obligation.trigger) || !isText(raw.obligation.description) || !isRecord(raw.remediation) ||
    !isText(raw.remediation.summary) || !isTextList(raw.remediation.steps)) return invalid();
  return raw as ObligationRule;
}

export function decodeRulesCatalog(raw: unknown) {
  if (!isRecord(raw) || raw.schema_version !== "openguard-rules-catalog/1" || !isText(raw.ruleset_version) ||
    !isCount(raw.total_rules) || !isCount(raw.filtered_total) || raw.filtered_total > raw.total_rules ||
    !isCount(raw.supported_spdx_count) || !isTextList(raw.supported_targets) ||
    new Set(raw.supported_targets).size !== raw.supported_targets.length || !raw.supported_targets.includes("PROPRIETARY") ||
    raw.supported_targets.length !== raw.supported_spdx_count + 1 ||
    !isTextList(raw.allowed_with_exceptions) || new Set(raw.allowed_with_exceptions).size !== raw.allowed_with_exceptions.length ||
    !Array.isArray(raw.rules) || raw.rules.length !== raw.filtered_total ||
    !isRecord(raw.severity_counts) || !isRecord(raw.action_counts)) return invalid();
  for (const counts of [raw.severity_counts, raw.action_counts]) {
    const values = Object.values(counts);
    if (!values.every(isCount) || values.reduce((sum, value) => sum + value, 0) !== raw.total_rules) return invalid();
  }
  const rules = raw.rules.map(decodeRule);
  if (new Set(rules.map(rule => rule.id)).size !== rules.length) return invalid();
  return { ...(raw as RulesCatalog), rules };
}

export async function readRulesCatalog(filters: RuleFilters, signal?: AbortSignal) {
  const query = new URLSearchParams();
  if (filters.q?.trim()) query.set("q", filters.q.trim());
  if (filters.severity) query.set("severity", filters.severity);
  if (filters.action) query.set("action", filters.action);
  return decodeRulesCatalog(await request("/rules/obligations" + (query.size ? "?" + query : ""),
    { method: "GET", cache: "no-store" }, signal, 200));
}

export type ExpressionNode = {
  kind: "term" | "and" | "or"; license_id: string | null; exception: string | null;
  exception_allowed: boolean | null; children: ExpressionNode[];
};
export type ExpressionRequest = { expression: string; target_license?: string | null; usage?: Partial<CompatibilityUsageSummary> };
export type ExpressionEvaluation = {
  schema_version: "openguard-spdx-evaluation/1"; input_expression: string; normalized_expression: string | null;
  valid_spdx: boolean; ast: ExpressionNode | null; leaf_licenses: string[];
  unknown_tokens: string[]; disallowed_exceptions: string[]; target_license: string | null;
  usage: CompatibilityUsageSummary;
  compatibility: { status: CompatibilityStatus; rule_id: string; rationale: string; chosen_branch: string | null; obligations: string[] };
  matched_rules: ObligationRule[]; formal_effect: "advisory_only"; disclaimer: typeof legalDisclaimer;
};

export function decodeExpressionEvaluation(raw: unknown, submitted?: string) {
  if (!isRecord(raw) || raw.schema_version !== "openguard-spdx-evaluation/1" || raw.formal_effect !== "advisory_only" ||
    raw.disclaimer !== legalDisclaimer || !isText(raw.input_expression) ||
    (submitted !== undefined && raw.input_expression !== submitted.trim()) ||
    !isNullableText(raw.normalized_expression) || !isNullableText(raw.target_license) ||
    typeof raw.valid_spdx !== "boolean" || !isTextList(raw.leaf_licenses) || !isTextList(raw.unknown_tokens) ||
    !isTextList(raw.disallowed_exceptions) || !isRecord(raw.compatibility) || !isText(raw.compatibility.rule_id) ||
    !isText(raw.compatibility.rationale) || !isNullableText(raw.compatibility.chosen_branch) ||
    !isTextList(raw.compatibility.obligations) || !isRecord(raw.usage) || !Array.isArray(raw.matched_rules)) return invalid();
  const usage = raw.usage;
  if (Object.keys(usage).length !== 4 || !Object.keys(expressionUsageLabels).every(key => typeof usage[key] === "boolean") ||
    !compatibilityStatuses.some(status => status === (raw.compatibility as Record<string, unknown>).status)) return invalid();
  let visits = 0;
  function decodeNode(value: unknown, depth: number): ExpressionNode {
    if (++visits > 1000 || depth > 100 || !isRecord(value) ||
      !isNullableText(value.license_id) || !isNullableText(value.exception) || !Array.isArray(value.children) ||
      !(value.kind === "term" || value.kind === "and" || value.kind === "or")) return invalid();
    if (value.kind === "term") {
      if (!value.license_id || value.children.length > 0 ||
        (value.exception === null ? value.exception_allowed !== null : typeof value.exception_allowed !== "boolean")) return invalid();
      return { kind: "term", license_id: value.license_id, exception: value.exception,
        exception_allowed: value.exception_allowed as boolean | null, children: [] };
    }
    if (value.license_id !== null || value.exception !== null || value.exception_allowed !== null || value.children.length < 2) return invalid();
    return { kind: value.kind, license_id: null, exception: null, exception_allowed: null,
      children: value.children.map(child => decodeNode(child, depth + 1)) };
  }
  if (raw.valid_spdx !== (raw.ast !== null && raw.normalized_expression !== null) ||
    (!raw.valid_spdx && (raw.ast !== null || raw.normalized_expression !== null || raw.compatibility.status !== "UNKNOWN"))) return invalid();
  return { ...(raw as ExpressionEvaluation), ast: raw.ast === null ? null : decodeNode(raw.ast, 0),
    matched_rules: raw.matched_rules.map(decodeRule) };
}

export async function evaluateExpression(input: ExpressionRequest, signal?: AbortSignal) {
  const expression = input.expression.trim();
  if (!expression || Array.from(expression).length > 1000) throw new Error("请输入 1–1000 个字符的 SPDX 表达式。");
  // request() applies the current same-origin session and CSRF token once. A rejection is never replayed.
  return decodeExpressionEvaluation(await request("/licenses/evaluate-expression", {
    method: "POST", cache: "no-store", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...input, expression }),
  }, signal, 200), expression);
}

export function expressionError(failure: unknown) {
  if (failure instanceof ApiError && failure.code === "auth_csrf_rejected") {
    return "当前会话已变化。请刷新会话，确认输入后重新点按试算。原请求未重放。";
  }
  if (failure instanceof ApiError && failure.code === "expression_budget_exceeded") {
    return "表达式超出组合试算预算。请缩小候选范围再试。当前没有可用的兼容结论。";
  }
  return failure instanceof Error ? failure.message : "SPDX 试算失败。";
}
