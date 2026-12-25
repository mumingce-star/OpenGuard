import { aiAssetTypes, aiPolicyTags, aiRiskLevels, isAiLicenseId, type AiPolicyTag } from "./aiCompliance";
import { containerRiskLevels, containerRiskPolicyTags, sourceHeaderPolicyTags, sourceHeaderStatuses,
  type ContainerRiskPolicyTag, type SourceHeaderPolicyTag } from "./sourceContainerCompliance";
import { decodePage, isRecord, type WorkbenchPage } from "./workbenchWire";
import { readWorkbenchAttachment } from "./workbenchAttachment";
import { accountRequestOptions, handleAccountResponse } from './auth';
import { relativePath, validateDependencyEvidenceScanRef } from './dependencyEvidence';
import { compatibilityStatuses, ecosystems } from './licenseCompatibility';
import { ApiError, request } from './scans';

type Decoder<T> = (input: unknown) => T;
type Decoded<F> = F extends Decoder<infer T> ? T : never;
function ensure(condition: unknown): asserts condition {
  if (!condition) throw new Error('组织策略或豁免响应不符合约定，请重新读取。');
}

function object<S extends Record<string, Decoder<unknown>>>(schema: S) {
  return (input: unknown): { [K in keyof S]: Decoded<S[K]> } => {
    ensure(input && typeof input === 'object' && !Array.isArray(input));
    const keys = Object.keys(schema);
    ensure(Object.keys(input).length === keys.length && keys.every(key => Object.hasOwn(input, key)));
    return Object.fromEntries(keys.map(key => [key, schema[key]((input as Record<string, unknown>)[key])])) as
      { [K in keyof S]: Decoded<S[K]> };
  };
}
function array<T>(decode: Decoder<T>, maximum = Infinity) {
  return (input: unknown): T[] => {
    ensure(Array.isArray(input) && input.length <= maximum);
    return input.map(decode);
  };
}
function nullable<T>(decode: Decoder<T>) {
  return (input: unknown): T | null => input === null ? null : decode(input);
}
function one<const T extends readonly string[]>(values: T) {
  return (input: unknown): T[number] => {
    ensure(typeof input === 'string' && values.includes(input));
    return input;
  };
}
function text(input: unknown): string {
  ensure(typeof input === 'string' && input.length > 0);
  return input;
}
function matches(pattern: RegExp) {
  return (input: unknown): string => {
    const value = text(input);
    ensure(pattern.test(value));
    return value;
  };
}
function timestamp(input: unknown): string {
  const value = text(input);
  ensure(/(?:Z|\+00:00)$/.test(value) && Number.isFinite(Date.parse(value)));
  return value;
}
function boolean(input: unknown): boolean {
  ensure(typeof input === 'boolean');
  return input;
}
function count(input: unknown): number {
  ensure(typeof input === 'number' && Number.isSafeInteger(input) && input >= 0);
  return input;
}
function literal<T extends string | number | boolean>(value: T) {
  return (input: unknown): T => { ensure(input === value); return value; };
}
const hash = matches(/^[0-9a-f]{64}$/);
const versionId = matches(/^pol_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
const waiverId = matches(/^wav_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
const scanIdValue = matches(/^scn_(?:[0-9a-hjkmnp-tv-z]{26}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/);
const decision = one(['PASS', 'WAIVED', 'BLOCKED', 'REVIEW_REQUIRED', 'UNKNOWN']);
const action = one(['allow', 'deny', 'review_required']);
const usage = object({ commercial: boolean, distributed: boolean, modified: boolean, network_service: boolean });
const condition = object({ commercial: nullable(boolean), distributed: nullable(boolean), modified: nullable(boolean), network_service: nullable(boolean) });
const rule = object({ rule_id: text, action, licenses: array(text, 50), when_usage: condition, rationale: text });
const override = object({ override_id: text, ecosystem: one(ecosystems), name: text, version: text, action, when_usage: condition, rationale: text });
const softwarePolicy = object({ schema_version: literal('openguard-policy/1'), policy_id: text, name: text, version: text,
  description: nullable(text), default_target_license: nullable(text), rules: array(rule, 200), package_overrides: array(override, 200) });
type AiPolicyRule = {
  rule_id: string; action: ReturnType<typeof action>; rationale: string;
  license_ids?: string[]; risk_tags?: AiPolicyTag[];
};
type SourceHeaderPolicyRule = {
  rule_id: string; action: ReturnType<typeof action>; rationale: string;
  tags?: SourceHeaderPolicyTag[]; licenses?: string[];
};
type ContainerPolicyRule = {
  rule_id: string; action: ReturnType<typeof action>; rationale: string;
  base_families?: string[]; image_patterns?: string[]; risk_tags?: ContainerRiskPolicyTag[];
};

const policyRuleId = matches(/^[A-Za-z0-9._-]{1,80}$/);
const aiRiskTag = one(aiPolicyTags);
const headerPolicyTag = one(sourceHeaderPolicyTags);
const containerPolicyTag = one(containerRiskPolicyTags);
function aiRule(input: unknown): AiPolicyRule {
  ensure(isRecord(input));
  const { license_ids, risk_tags, ...rest } = input;
  const fields = object({ rule_id: policyRuleId, action, rationale: text })(rest);
  const licenses = Object.hasOwn(input, "license_ids") ? array(text, 20)(license_ids) : undefined;
  const tags = Object.hasOwn(input, "risk_tags") ? array(aiRiskTag, 6)(risk_tags) : undefined;
  ensure(!!fields.rationale.trim() && Array.from(fields.rationale).length <= 500 &&
    ((licenses?.length ?? 0) > 0 || (tags?.length ?? 0) > 0));
  ensure(!licenses || (new Set(licenses).size === licenses.length &&
    licenses.every(id => id !== "UNKNOWN" && isAiLicenseId(id))));
  ensure(!tags || new Set(tags).size === tags.length);
  return { ...fields, ...(licenses ? { license_ids: licenses } : {}), ...(tags ? { risk_tags: tags } : {}) };
}

function sourceHeaderRule(input: unknown): SourceHeaderPolicyRule {
  ensure(isRecord(input));
  const { tags, licenses, ...rest } = input;
  const fields = object({ rule_id: policyRuleId, action, rationale: text })(rest);
  const decodedTags = Object.hasOwn(input, "tags") ? array(headerPolicyTag, 4)(tags) : undefined;
  const decodedLicenses = Object.hasOwn(input, "licenses") ? array(text, 50)(licenses) : undefined;
  ensure(!!fields.rationale.trim() && Array.from(fields.rationale).length <= 500 &&
    ((decodedTags?.length ?? 0) > 0 || (decodedLicenses?.length ?? 0) > 0));
  ensure(!decodedTags || new Set(decodedTags).size === decodedTags.length);
  ensure(!decodedLicenses || new Set(decodedLicenses).size === decodedLicenses.length);
  return { ...fields, ...(decodedTags ? { tags: decodedTags } : {}), ...(decodedLicenses ? { licenses: decodedLicenses } : {}) };
}

function containerRule(input: unknown): ContainerPolicyRule {
  ensure(isRecord(input));
  const { base_families, image_patterns, risk_tags, ...rest } = input;
  const fields = object({ rule_id: policyRuleId, action, rationale: text })(rest);
  const families = Object.hasOwn(input, "base_families") ? array(text, 30)(base_families) : undefined;
  const patterns = Object.hasOwn(input, "image_patterns") ? array(text, 30)(image_patterns) : undefined;
  const tags = Object.hasOwn(input, "risk_tags") ? array(containerPolicyTag, 4)(risk_tags) : undefined;
  ensure(!!fields.rationale.trim() && Array.from(fields.rationale).length <= 500 &&
    ((families?.length ?? 0) > 0 || (patterns?.length ?? 0) > 0 || (tags?.length ?? 0) > 0));
  ensure(!families || new Set(families).size === families.length);
  ensure(!patterns || new Set(patterns).size === patterns.length);
  ensure(!tags || new Set(tags).size === tags.length);
  return {
    ...fields,
    ...(families ? { base_families: families } : {}),
    ...(patterns ? { image_patterns: patterns } : {}),
    ...(tags ? { risk_tags: tags } : {}),
  };
}

export function decodeOrganizationPolicy(input: unknown): ReturnType<typeof softwarePolicy> & {
  ai_asset_rules?: AiPolicyRule[];
  source_header_rules?: SourceHeaderPolicyRule[];
  container_rules?: ContainerPolicyRule[];
} {
  ensure(isRecord(input));
  const { ai_asset_rules, source_header_rules, container_rules, ...rest } = input;
  const base = softwarePolicy(rest);
  const ids = new Set([...base.rules.map(rule => rule.rule_id), ...base.package_overrides.map(row => row.override_id)]);
  const register = (id: string) => { ensure(!ids.has(id)); ids.add(id); };
  const result: ReturnType<typeof softwarePolicy> & {
    ai_asset_rules?: AiPolicyRule[];
    source_header_rules?: SourceHeaderPolicyRule[];
    container_rules?: ContainerPolicyRule[];
  } = { ...base };
  if (Object.hasOwn(input, "ai_asset_rules")) {
    const rules = array(aiRule, 100)(ai_asset_rules);
    rules.forEach(row => register(row.rule_id));
    result.ai_asset_rules = rules;
  }
  if (Object.hasOwn(input, "source_header_rules")) {
    const rules = array(sourceHeaderRule, 100)(source_header_rules);
    rules.forEach(row => register(row.rule_id));
    result.source_header_rules = rules;
  }
  if (Object.hasOwn(input, "container_rules")) {
    const rules = array(containerRule, 100)(container_rules);
    rules.forEach(row => register(row.rule_id));
    result.container_rules = rules;
  }
  return result;
}

const policyRef = { policy_id: text, version: text, name: text, policy_sha256: hash };
function versionRecord(input: unknown) {
  const row = object({ version_id: versionId, ...policyRef, created_by: text, created_at: timestamp, is_active: boolean, policy: decodeOrganizationPolicy })(input);
  ensure(row.name === row.policy.name && row.policy_id === row.policy.policy_id && row.version === row.policy.version);
  return row;
}
export function decodePolicies(input: unknown) {
  const result = object({ schema_version: literal('openguard-policy-registry/1'), active_version_id: nullable(versionId),
    versions: array(versionRecord) })(input);
  const active = result.versions.filter(row => row.is_active);
  ensure(new Set(result.versions.map(row => row.version_id)).size === result.versions.length);
  ensure(active.length <= 1 && (active[0]?.version_id ?? null) === result.active_version_id);
  return result;
}

const scope = object({ ecosystem: one(ecosystems), name: text, version: text, declared_license: text, rule_id: text, usage });
const event = object({ event_id: text, seq: count, action: one(['REQUEST', 'APPROVE', 'REJECT', 'REVOKE']),
  actor: text, comment: text, occurred_at: timestamp, event_sha256: hash });
const waiverFields = { waiver_id: waiverId, scan_id: nullable(scanIdValue), scope, requester: text, reason: text, expires_at: timestamp, record_sha256: hash };
function waiverRecord(input: unknown) {
  const row = object({ ...waiverFields, approver: nullable(text), created_at: timestamp, updated_at: timestamp,
    status: one(['PENDING', 'APPROVED', 'REJECTED', 'REVOKED', 'EXPIRED']), events: array(event) })(input);
  ensure(row.events.length && row.events[0].action === 'REQUEST' && row.events.every((e, i) => e.seq === i + 1));
  return row;
}
export function decodeWaivers(input: unknown) {
  const result = object({ schema_version: literal('openguard-waiver-registry/1'), items: array(waiverRecord), total: count })(input);
  ensure(result.total === result.items.length && new Set(result.items.map(row => row.waiver_id)).size === result.total);
  return result;
}
export const decodeWaiverExport = object({ schema_version: literal('openguard-waivers/1'), exported_at: timestamp, bundle_sha256: hash,
  waivers: array(object({ ...waiverFields, approver: text, approved_at: timestamp }), 1000) });

const componentRef = { resource_id: text, name: text, version: nullable(text), ecosystem: one(ecosystems), evidence_ids: array(text) };
const applied = object({ waiver_id: waiverId, requester: text, approver: text, reason: text, expires_at: timestamp });
function componentResult(input: unknown) {
  const row = object({ ...componentRef, declared_license: nullable(text), baseline_status: one(compatibilityStatuses),
    baseline_rule_id: text, baseline_rationale: text, pre_waiver_decision: decision, decision,
    policy_source: one(['package_override', 'license_rule', 'baseline']), policy_rule_id: text, policy_rationale: text,
    waived: boolean, waiver: nullable(applied) })(input);
  ensure(row.waived === (row.decision === 'WAIVED') && row.waived === (row.waiver !== null));
  return row;
}
const pair = object({ license_a: text, license_b: text, baseline_status: one(['CONDITIONAL', 'REVIEW_REQUIRED', 'INCOMPATIBLE']),
  rule_id: text, decision, rationale: text, components_a: array(object(componentRef)), components_b: array(object(componentRef)) });
const aiDecision = object({ resource_id: text, asset_type: one(aiAssetTypes), name: text,
  declared_license: text, baseline_risk: one(aiRiskLevels), decision: one(["PASS", "REVIEW_REQUIRED", "BLOCKED"]),
  matched_rule_ids: array(policyRuleId, 100), block_codes: array(text, 5), rationale: text, waivable: literal(false) });

function decodeAiDecision(input: unknown) {
  const row = aiDecision(input);
  ensure(isAiLicenseId(row.declared_license) && !!row.rationale.trim()
    && new Set(row.matched_rule_ids).size === row.matched_rule_ids.length
    && new Set(row.block_codes).size === row.block_codes.length
    && (row.decision === "BLOCKED") === (row.block_codes.length > 0)
    && (row.decision !== "PASS" || row.declared_license !== "UNKNOWN"));
  return row;
}

function decodeSoftwareEvaluation(input: unknown, scanId: string) {
  return object({
    schema_version: literal('openguard-policy-evaluation/1'),
    scan_ref: (value: unknown) => validateDependencyEvidenceScanRef(value, scanId), usage,
    mode: one(['none', 'policy_only', 'waivers_only', 'policy_and_waivers']),
    policy_ref: nullable(object({ ...policyRef, version_id: nullable(versionId) })),
    waivers_ref: nullable(object({ waiver_count: count, active_count: count, bundle_sha256: nullable(hash) })),
    evaluated_at: nullable(timestamp), overall_decision: decision,
    counts: object({ PASS: count, WAIVED: count, BLOCKED: count, REVIEW_REQUIRED: count, UNKNOWN: count }),
    non_waivable_blocks: array(object({ code: text, waivable: literal(false), resource_id: nullable(text),
      file_path: nullable(text), license_id: nullable(text), rationale: text })),
    component_decisions: array(componentResult), pairwise_decisions: array(pair),
    ignored_waivers: array(object({ waiver_id: waiverId, reason_code: one(['expired', 'status_not_approved', 'scope_mismatch', 'non_waivable_rule']), detail: text })),
    formal_effect: literal('none'), model_calls: literal(0), limitations: array(text),
  })(input);
}

const sourceHeaderDecision = object({
  locator: text, status: one(sourceHeaderStatuses), declared_license: nullable(text),
  decision: one(["PASS", "REVIEW_REQUIRED", "BLOCKED"]),
  matched_rule_ids: array(policyRuleId, 100), block_codes: array(text, 5), rationale: text, waivable: literal(false),
});
function decodeSourceHeaderDecision(input: unknown) {
  const row = sourceHeaderDecision(input);
  ensure(relativePath(row.locator) && !!row.rationale.trim()
    && new Set(row.matched_rule_ids).size === row.matched_rule_ids.length
    && new Set(row.block_codes).size === row.block_codes.length
    && (row.decision === "BLOCKED") === (row.block_codes.length > 0));
  return row;
}
const containerDecision = object({
  image_id: matches(/^cnt_[0-9a-f]{24}$/), manifest_path: text, stage_or_service: text,
  image_ref: text, base_family: text, baseline_risk: one(containerRiskLevels),
  decision: one(["PASS", "REVIEW_REQUIRED", "BLOCKED"]),
  matched_rule_ids: array(policyRuleId, 100), block_codes: array(text, 5), rationale: text, waivable: literal(false),
});
function decodeContainerDecision(input: unknown) {
  const row = containerDecision(input);
  ensure(relativePath(row.manifest_path) && !!row.rationale.trim()
    && new Set(row.matched_rule_ids).size === row.matched_rule_ids.length
    && new Set(row.block_codes).size === row.block_codes.length
    && (row.decision === "BLOCKED") === (row.block_codes.length > 0));
  return row;
}

export function decodePolicyEvaluation(input: unknown, scanId: string):
  ReturnType<typeof decodeSoftwareEvaluation> & {
    ai_asset_decisions?: ReturnType<typeof decodeAiDecision>[];
    source_header_decisions?: ReturnType<typeof decodeSourceHeaderDecision>[];
    container_decisions?: ReturnType<typeof decodeContainerDecision>[];
  } {
  ensure(isRecord(input));
  const { ai_asset_decisions, source_header_decisions, container_decisions, ...rest } = input;
  const base = decodeSoftwareEvaluation(rest, scanId);
  const result: ReturnType<typeof decodeSoftwareEvaluation> & {
    ai_asset_decisions?: ReturnType<typeof decodeAiDecision>[];
    source_header_decisions?: ReturnType<typeof decodeSourceHeaderDecision>[];
    container_decisions?: ReturnType<typeof decodeContainerDecision>[];
  } = { ...base };
  if (Object.hasOwn(input, "ai_asset_decisions")) {
    const ai = array(decodeAiDecision, 4096)(ai_asset_decisions);
    ensure(new Set(ai.map(row => row.resource_id)).size === ai.length);
    result.ai_asset_decisions = ai;
  }
  if (Object.hasOwn(input, "source_header_decisions")) {
    const headers = array(decodeSourceHeaderDecision, 5000)(source_header_decisions);
    ensure(new Set(headers.map(row => row.locator)).size === headers.length);
    result.source_header_decisions = headers;
  }
  if (Object.hasOwn(input, "container_decisions")) {
    const containers = array(decodeContainerDecision, 1000)(container_decisions);
    ensure(new Set(containers.map(row => row.image_id)).size === containers.length);
    result.container_decisions = containers;
  }
  return result;
}
export type PolicyEvaluation = ReturnType<typeof decodePolicyEvaluation>;
export type PolicyRegistry = ReturnType<typeof decodePolicies>;
export type WaiverRegistry = ReturnType<typeof decodeWaivers>;
export type ComponentDecision = ReturnType<typeof componentResult>;
export type WaiverScope = ReturnType<typeof scope>;
export type WaiverRecord = ReturnType<typeof waiverRecord>;
export type WaiverChoice = 'APPROVE' | 'REJECT' | 'REVOKE';

export function waiverScopeFor(item: ComponentDecision, observedUsage: WaiverScope['usage']): WaiverScope | null {
  if (!item.version || !item.declared_license || !['BLOCKED', 'REVIEW_REQUIRED'].includes(item.decision)) return null;
  return { name: item.name, ecosystem: item.ecosystem, version: item.version, declared_license: item.declared_license,
    rule_id: item.policy_rule_id, usage: { ...observedUsage } };
}

type EvaluationState = { evaluation: PolicyEvaluation | null; loading: boolean; error: string | null };
export function evaluationLoading(_previous: EvaluationState): EvaluationState {
  return { evaluation: null, loading: true, error: null };
}
export function evaluationFailed(_previous: EvaluationState, error: string): EvaluationState {
  return { evaluation: null, loading: false, error };
}

export async function readPolicyEvaluation(scanId: string, signal: AbortSignal): Promise<PolicyEvaluation> {
  const raw = await request('/scans/' + encodeURIComponent(scanId) + '/policy-evaluation',
    { method: 'GET', cache: 'no-store' }, signal);
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
  return decodePolicyEvaluation(raw, scanId);
}

export async function readPolicyData(scanId: string, signal: AbortSignal) {
  const [policies, waivers, evaluation] = await Promise.all([
    request('/policies', { cache: 'no-store' }, signal).then(decodePolicies),
    request('/waivers', { cache: 'no-store' }, signal).then(decodeWaivers),
    readPolicyEvaluation(scanId, signal),
  ]);
  return { policies, waivers, evaluation };
}
function post(path: string, body: string, status: number) {
  return request(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body }, undefined, status);
}
export async function createPolicy(document: string, actor: string) {
  const parsed: unknown = JSON.parse(document);
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('请输入 JSON 策略对象。');
  // Preserve the user's policy bytes so the server can reject duplicate JSON keys.
  const body = '{"policy":' + document + ',"created_by":' + JSON.stringify(actor) + ',"activate":false}';
  return versionRecord(await post('/policies', body, 201));
}
export async function activatePolicy(id: string | null, actor: string) {
  return decodePolicies(await post('/policies/activate', JSON.stringify({ version_id: id, actor }), 200));
}
export async function createWaiver(scanId: string, binding: WaiverScope, requester: string, reason: string, expiresAt: string) {
  return waiverRecord(await post('/waivers', JSON.stringify({ scan_id: scanId, scope: binding, requester, reason, expires_at: expiresAt }), 201));
}
export async function decideWaiver(id: string, choice: WaiverChoice, actor: string, comment: string) {
  return waiverRecord(await post('/waivers/' + encodeURIComponent(id) + '/decisions', JSON.stringify({ decision: choice, actor, comment }), 200));
}

export async function exportWaivers(signal: AbortSignal) {
  const base = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/$/, '');
  const response = await fetch(base + '/waivers/export', accountRequestOptions({ cache: 'no-store',
    headers: { Accept: 'application/json' }, signal }));
  handleAccountResponse(response.status);
  if (response.status !== 200) throw new ApiError(response.status, '导出豁免清单失败（HTTP ' + response.status + '）。');
  const raw = await response.text();
  decodeWaiverExport(JSON.parse(raw));
  return raw;
}

const auditActions = {
  policy_version: ["CREATE_VERSION"],
  policy_activation: ["ACTIVATE", "DEACTIVATE"],
  waiver_event: ["REQUEST", "APPROVE", "REJECT", "REVOKE"],
} as const;
export type PolicyAuditKind = keyof typeof auditActions;
export type PolicyAuditEvent = ReturnType<typeof decodeAuditEvent>;
function decodeAuditEvent(raw: unknown) {
  const decodeKind = one(["policy_version", "policy_activation", "waiver_event"]);
  const event = object({
    event_id: text, kind: decodeKind, action: one(["CREATE_VERSION", "ACTIVATE", "DEACTIVATE", "REQUEST", "APPROVE", "REJECT", "REVOKE"]),
    actor: text, occurred_at: timestamp, target_id: nullable(text), target_label: nullable(text),
    summary: text, digest_sha256: hash,
    metadata(input: unknown) {
      ensure(isRecord(input) && Object.values(input).every(item => item === null || typeof item === "string"));
      return input as Record<string, string | null>;
    },
  })(raw);
  ensure(auditActions[event.kind].some(value => value === event.action));
  return event;
}

export function decodePolicyAudit(raw: unknown, kind?: PolicyAuditKind, expected?: { limit: number; offset: number }) {
  const page = decodePage(raw, "openguard-policy-audit-events/1", decodeAuditEvent, expected);
  ensure(new Set(page.items.map(event => event.event_id)).size === page.items.length
    && (!kind || page.items.every(event => event.kind === kind)));
  return page;
}

export async function readPolicyAudit(kind: PolicyAuditKind | "", offset: number, limit: number, signal?: AbortSignal): Promise<WorkbenchPage<PolicyAuditEvent>> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (kind) params.set("kind", kind);
  const raw = await request("/policy-audit-events?" + params, { method: "GET", cache: "no-store" }, signal, 200);
  return decodePolicyAudit(raw, kind || undefined, { limit, offset });
}

export function decodePolicyExport(raw: unknown, onlyVersion?: string) {
  const bundle = object({
    schema_version: literal("openguard-policy-export/1"), exported_at: timestamp,
    active_version_id: nullable(versionId), versions: array(versionRecord), bundle_sha256: hash,
  })(raw);
  ensure(new Set(bundle.versions.map(row => row.version_id)).size === bundle.versions.length);
  if (onlyVersion) ensure(bundle.versions.length === 1 && bundle.versions[0].version_id === onlyVersion);
  else ensure((bundle.versions.find(row => row.is_active)?.version_id ?? null) === bundle.active_version_id);
  ensure(bundle.versions.every(row => row.is_active === (row.version_id === bundle.active_version_id)));
  return bundle;
}

export async function exportPolicyJson(onlyVersion?: string, signal?: AbortSignal) {
  const params = new URLSearchParams({ download: "true" });
  if (onlyVersion) params.set("version_id", versionId(onlyVersion));
  try {
    const blob = await readWorkbenchAttachment("/policies/export?" + params, "application/json", signal);
    decodePolicyExport(JSON.parse(await blob.text()), onlyVersion);
    return blob;
  } catch (failure) {
    if (failure instanceof ApiError && failure.code === "policy_export_sensitive_content") {
      throw new Error("策略导出已停止。后端检测到敏感内容，未返回任何所选策略。");
    }
    throw failure;
  }
}
