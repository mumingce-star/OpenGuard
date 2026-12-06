import { request } from './scans';
import type { HistoryItem, ScanRef } from './scanDiff';

export type ComplianceFilter = 'regressions' | 'resolved' | 'unchanged' | 'all';
type CompareOptions = { targetLicense?: string; policyVersionId?: string };
type Transition<T> = { before: T | null; after: T | null };
type Findings = Record<'new' | 'regressed' | 'unchanged' | 'resolved', Transition<ComplianceFinding>[]>;
type Components = Record<'added' | 'removed' | 'changed' | 'unchanged', ComplianceComponentChange[]>;
type FindingCounts = Record<keyof Findings, number>;
type ComponentCounts = Record<keyof Components, number>;
type Waivers = Record<'activated' | 'invalidated' | 'removed', Transition<ComplianceWaiver>[]>;
type ContextValue = string | null | Record<string, boolean>;

export type ComplianceFinding = {
  status: string;
  resource_id?: string; name?: string; version?: string; ecosystem?: string;
  file_path?: string; root_dir?: string; manifest_path?: string; declared_license?: string;
  declaration_version?: string; lock_version?: string;
  rule_id?: string; license_id?: string; licenses?: [string, string]; evidence_ids?: string[];
  source?: string; code?: string; stage?: string; waiver_id?: string; expires_at?: string;
};
export type ComplianceComponent = {
  resource_id: string; component_type: string; ecosystem: string; name: string;
  version: string | null; declared_license: string | null;
  root_dir: string | null; manifest_path: string | null; evidence_ids: string[];
};
export type ComplianceComponentChange = Transition<ComplianceComponent> & {
  changed_fields: ('version' | 'declared_license')[];
};
export type ComplianceWaiver = {
  waiver_id: string; status: 'applied' | 'ignored'; expires_at?: string; reason_code?: string;
};
export type ComplianceDiff = {
  schema_version: 'openguard-compliance-diff/1'; base_scan: ScanRef; target_scan: ScanRef;
  identity_relation: 'same_project' | 'cross_snapshot'; boundary_notice: string;
  coverage: { base_complete: boolean; target_complete: boolean; status_regression: boolean };
  context_warnings: { field: string; baseline: ContextValue; current: ContextValue; message: string }[];
  summary: {
    new_blocked: number; new_incompatible: number; new_copyleft: number; waiver_regressions: number; resolved: number;
    components: ComponentCounts; dimensions: Record<string, FindingCounts>;
  };
  components: Components;
  license_compatibility: { target_assessments: Findings; pairwise_conflicts: Findings };
  policy_evaluation: { component_decisions: Findings; pairwise_decisions: Findings; non_waivable_blocks: Findings; waiver_changes: Waivers };
  copyleft_findings: Findings;
  conflicts: Findings;
  root_license_checks: Findings;
  diagnostics: Findings;
};

const findingStates = ['new', 'regressed', 'unchanged', 'resolved'];
const componentStates = ['added', 'removed', 'changed', 'unchanged'];
const waiverStates = ['activated', 'invalidated', 'removed'];
const summaryValues = ['new_blocked', 'new_incompatible', 'new_copyleft', 'waiver_regressions', 'resolved'];
const policyNames = ['component_decisions', 'pairwise_decisions', 'non_waivable_blocks'];
const compatibilityNames = ['target_assessments', 'pairwise_conflicts'];
const otherNames = ['copyleft_findings', 'conflicts', 'root_license_checks', 'diagnostics'];
const contextFields = ['scan.usage', 'license_compatibility.target.license', 'policy_evaluation.mode',
  'policy_evaluation.policy_ref.policy_sha256', 'input.scan_mode'];
const usageFields = ['commercial', 'distributed', 'modified', 'network_service'];
const ecosystems = ['npm', 'pypi', 'golang', 'cargo', 'maven', 'unknown'];
const statuses = ['confirmed', 'incomplete', 'ambiguous', 'pending', 'candidate', 'weak', 'strong',
  'spdx_text_conflict', 'no_conflict_observed', 'observed', 'COMPATIBLE', 'CONDITIONAL', 'INCOMPATIBLE',
  'REVIEW_REQUIRED', 'UNKNOWN', 'PASS', 'WAIVED', 'BLOCKED'];
const findingFields = ['resource_id', 'name', 'root_dir', 'manifest_path', 'file_path', 'version', 'ecosystem',
  'declared_license', 'declaration_version', 'lock_version', 'rule_id', 'license_id', 'source', 'code', 'stage',
  'waiver_id', 'expires_at'];
const text = (v: unknown): v is string => typeof v === 'string' && v.length > 0;
const nullable = (v: unknown) => v === null || text(v);
const bool = (v: unknown) => typeof v === 'boolean';
const integer = (v: unknown) => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
const sha = (v: unknown) => typeof v === 'string' && /^[0-9a-f]{64}$/.test(v);
const strings = (v: unknown) => Array.isArray(v) && v.every(text);

function object(v: unknown, fields: string[], optional: string[] = []): v is Record<string, unknown> {
  return v !== null && typeof v === 'object' && !Array.isArray(v)
    && fields.every(key => Object.hasOwn(v, key))
    && Object.keys(v).every(key => fields.includes(key) || optional.includes(key));
}

function groups(v: unknown, keys: string[], item: (entry: unknown) => boolean) {
  return object(v, keys) && keys.every(key => Array.isArray(v[key]) && (v[key] as unknown[]).every(item));
}

function scan(v: unknown, id: string): v is ScanRef {
  return object(v, ['scan_id', 'registry_revision', 'revision', 'facts_hash', 'input_hash', 'inventory_hash', 'status'])
    && v.scan_id === id && nullable(v.revision) && integer(v.registry_revision) && Number(v.registry_revision) > 0
    && sha(v.facts_hash) && sha(v.input_hash) && (v.inventory_hash === null || sha(v.inventory_hash))
    && (v.status === 'completed' || v.status === 'partial');
}

function finding(v: unknown) {
  return object(v, ['status'], [...findingFields, 'licenses', 'evidence_ids'])
    && text(v.status) && statuses.includes(v.status)
    && findingFields.every(key => !Object.hasOwn(v, key) || text(v[key]))
    && (!Object.hasOwn(v, 'evidence_ids') || strings(v.evidence_ids))
    && (!Object.hasOwn(v, 'licenses') || (Array.isArray(v.licenses) && v.licenses.length === 2 && v.licenses.every(text)));
}

function component(v: unknown) {
  return object(v, ['resource_id', 'component_type', 'ecosystem', 'name', 'version', 'declared_license', 'root_dir', 'manifest_path', 'evidence_ids'])
    && text(v.resource_id) && text(v.name) && text(v.ecosystem) && ecosystems.includes(v.ecosystem)
    && text(v.component_type) && ['application', 'library', 'framework', 'runtime', 'unknown'].includes(v.component_type)
    && ['version', 'declared_license', 'root_dir', 'manifest_path'].every(key => nullable(v[key]))
    && strings(v.evidence_ids);
}

function waiver(v: unknown) {
  return object(v, ['status', 'waiver_id'], ['reason_code', 'expires_at']) && text(v.waiver_id)
    && (v.status === 'applied'
      ? text(v.expires_at) && !Object.hasOwn(v, 'reason_code')
      : v.status === 'ignored' && !Object.hasOwn(v, 'expires_at') && text(v.reason_code)
        && ['expired', 'status_not_approved', 'scope_mismatch', 'non_waivable_rule'].includes(v.reason_code));
}

function sides(v: unknown, item: (entry: unknown) => boolean, extra: string[] = []): v is Record<string, unknown> {
  return object(v, ['before', 'after', ...extra])
    && (v.before !== null || v.after !== null)
    && (v.before === null || item(v.before)) && (v.after === null || item(v.after));
}

function findings(v: unknown) {
  return groups(v, findingStates, item => sides(item, finding));
}

function contextValue(v: unknown) {
  return nullable(v) || object(v, usageFields) && usageFields.every(key => bool(v[key]));
}

function contextWarning(v: unknown) {
  return object(v, ['field', 'baseline', 'current', 'message']) && text(v.field)
    && contextFields.includes(v.field) && contextValue(v.baseline) && contextValue(v.current) && text(v.message);
}

function counts(v: unknown, keys: string[]) {
  return object(v, keys) && keys.every(key => integer(v[key]));
}

export function validateComplianceDiff(value: unknown, baseId: string, targetId: string): ComplianceDiff {
  if (!object(value, ['schema_version', 'base_scan', 'target_scan', 'identity_relation', 'boundary_notice',
    'coverage', 'context_warnings', 'summary', 'components', 'license_compatibility', 'policy_evaluation', ...otherNames])
    || value.schema_version !== 'openguard-compliance-diff/1'
    || !scan(value.base_scan, baseId) || !scan(value.target_scan, targetId) || baseId === targetId
    || (value.identity_relation !== 'same_project' && value.identity_relation !== 'cross_snapshot')
    || !text(value.boundary_notice)
    || !object(value.coverage, ['base_complete', 'target_complete', 'status_regression'])
    || value.coverage.base_complete !== (value.base_scan.status === 'completed')
    || value.coverage.target_complete !== (value.target_scan.status === 'completed')
    || value.coverage.status_regression !== (value.coverage.base_complete && !value.coverage.target_complete)
    || !Array.isArray(value.context_warnings) || !value.context_warnings.every(contextWarning)
    || !object(value.summary, [...summaryValues, 'components', 'dimensions'])
    || !summaryValues.every(key => integer((value.summary as Record<string, unknown>)[key]))
    || !counts(value.summary.components, componentStates)
    || !object(value.summary.dimensions, [...policyNames, ...compatibilityNames, ...otherNames])
    || !Object.values(value.summary.dimensions).every(item => counts(item, findingStates))
    || !groups(value.components, componentStates, item => sides(item, component, ['changed_fields'])
      && Array.isArray(item.changed_fields) && item.changed_fields.every(key => key === 'version' || key === 'declared_license'))
    || !object(value.license_compatibility, compatibilityNames) || !Object.values(value.license_compatibility).every(findings)
    || !object(value.policy_evaluation, [...policyNames, 'waiver_changes'])
    || !policyNames.every(key => findings((value.policy_evaluation as Record<string, unknown>)[key]))
    || !groups(value.policy_evaluation.waiver_changes, waiverStates, item => sides(item, waiver))
    || !otherNames.every(key => findings(value[key]))) {
    throw new Error('合规对比数据不符合接口契约。');
  }
  return value as ComplianceDiff;
}

export function complianceComparisonGate(base: Pick<HistoryItem, 'scan_id' | 'status'> | undefined,
  target: Pick<HistoryItem, 'scan_id' | 'status'> | undefined): string | null {
  if (!base || !target) return '请选择基准和目标扫描。';
  if (base.scan_id === target.scan_id) return '请选择两次不同的扫描。';
  if (![base.status, target.status].every(status => status === 'completed' || status === 'partial')) {
    return '仅比较已完成或部分完成的扫描。';
  }
  return null;
}

export async function getComplianceDiff(baseId: string, targetId: string, options: CompareOptions = {}, signal?: AbortSignal) {
  if (!baseId || !targetId || baseId === targetId) throw new Error('请选择两次不同的扫描。');
  const params = new URLSearchParams({ base_scan_id: baseId });
  if (options.targetLicense !== undefined) params.set('target_license', options.targetLicense);
  if (options.policyVersionId !== undefined) params.set('policy_version_id', options.policyVersionId);
  const value = await request('/scans/' + encodeURIComponent(targetId) + '/compliance-diff?' + params, {
    method: 'GET', cache: 'no-store',
  }, signal);
  return validateComplianceDiff(value, baseId, targetId);
}

const filters: Record<Exclude<ComplianceFilter, 'all'>, string[]> = {
  regressions: ['new', 'regressed', 'added', 'changed', 'activated', 'invalidated'],
  resolved: ['resolved', 'removed'],
  unchanged: ['unchanged'],
};

export function filterComplianceChanges<T>(changes: Partial<Record<string, T[]>>, filter: ComplianceFilter) {
  return Object.entries(changes).flatMap(([state, rows]) =>
    filter === 'all' || filters[filter].includes(state) ? (rows ?? []).map(change => ({ state, change })) : [],
  );
}

export function complianceDistribution(diff: ComplianceDiff) {
  const counts = { new: 0, regressed: 0, resolved: 0, unchanged: 0 };
  for (const values of Object.values(diff.summary.dimensions)) {
    counts.new += values.new;
    counts.regressed += values.regressed;
    counts.resolved += values.resolved;
    counts.unchanged += values.unchanged;
  }
  return counts;
}

// Match the CLI's incremental rules only where the visible diff carries the required values.
export function ciGatePreview(diff: ComplianceDiff) {
  return {
    policy: diff.summary.new_blocked > 0,
    copyleft: diff.summary.new_copyleft > 0,
    partial: diff.coverage.status_regression || diff.diagnostics.new.length > 0,
    conflict: [...diff.conflicts.new, ...diff.conflicts.regressed].some(change => change.after?.status === "confirmed"),
    incompatible: diff.summary.new_incompatible > 0 ? true : null,
  } as const;
}
