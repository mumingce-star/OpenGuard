import { relativePath, validateDependencyEvidenceScanRef, type DependencyEvidenceScanRef } from './dependencyEvidence';
import { validateLicenseCompatibility, type LicenseCompatibilityReport } from './licenseCompatibility';
import { decodePolicyEvaluation, type PolicyEvaluation } from './policyGovernance';

export const REPORT_GOVERNANCE_SNAPSHOT_SCHEMA = 'openguard-report-v2-governance-snapshot/1';
export const REPORT_GOVERNANCE_TITLE = '兼容矩阵与组织策略审计';
const policyVersion = /^pol_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

type Row = Record<string, unknown>;
type Usage = PolicyEvaluation['usage'];
type WaiverAudit = {
  waiver_id: string; status: 'applied' | 'ignored'; reason: string; approver: string; expires_at: string;
  reason_code: string | null;
};
type Provenance = {
  policy_source: 'active' | 'explicit' | 'none'; policy_version_id: string | null; policy_sha256: string | null;
  policy_title: string | null; requested_target_license: string | null; applied_waiver_ids: string[];
  ignored_waiver_ids: string[]; waiver_snapshot_count: number; immutability_note: string; waiver_audit: WaiverAudit[];
};
type RootLicenseObservation = {
  file_path: string; sha256: string; text_license: string; copyleft_family: string | null;
  root_package_id: string | null; declared_license: string | null; spdx_text_conflict: boolean; support_state: "UNKNOWN";
};

export type ReportGovernance = {
  schema_version: typeof REPORT_GOVERNANCE_SNAPSHOT_SCHEMA;
  scan_ref: DependencyEvidenceScanRef; assessment_ref: Row; captured_at: string; usage: Usage;
  root_license_checks: RootLicenseObservation[]; license_compatibility: Omit<LicenseCompatibilityReport, 'scan_ref'>;
  policy_evaluation: Omit<PolicyEvaluation, 'scan_ref'>; governance_provenance: Provenance;
};

function valid(condition: unknown): asserts condition {
  if (!condition) throw new Error('report_governance_contract_invalid');
}
function record(input: unknown): input is Row {
  return !!input && typeof input === 'object' && !Array.isArray(input);
}
function fields(input: unknown, names: string[]): asserts input is Row {
  valid(record(input) && Object.keys(input).length === names.length && names.every(k => Object.hasOwn(input, k)));
}
function sameFields(left: Row, right: Row) {
  return Object.keys(right).length === Object.keys(left).length && Object.keys(right).every(k => left[k] === right[k]);
}
const text = (v: unknown): v is string => typeof v === 'string' && v.length > 0;
const hash = (v: unknown): v is string => typeof v === 'string' && /^[0-9a-f]{64}$/.test(v);
const waiverId = (v: unknown): v is string => typeof v === 'string' && /^wav_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(v);
const sortedIds = (v: unknown): v is string[] => Array.isArray(v) && v.every((x, i) => waiverId(x) && (i === 0 || v[i-1] < x));
const rootTextLicenses = ['MIT', 'Apache-2.0', 'ISC', 'BSD-2-Clause', 'BSD-3-Clause', 'MPL-2.0', 'GPL-2.0',
  'GPL-3.0', 'LGPL-2.1', 'LGPL-3.0', 'AGPL-3.0', 'UNKNOWN'];

export function validateReportGovernance(input: unknown, scan: DependencyEvidenceScanRef, assessment: Row, created: string): ReportGovernance {
  fields(input, ['schema_version', 'scan_ref', 'assessment_ref', 'captured_at', 'usage', 'root_license_checks',
    'license_compatibility', 'policy_evaluation', 'governance_provenance']);
  valid(input.schema_version === REPORT_GOVERNANCE_SNAPSHOT_SCHEMA && input.captured_at === created);
  const archivedRef = validateDependencyEvidenceScanRef(input.scan_ref, scan.scan_id);
  valid(sameFields(archivedRef, scan));
  fields(input.assessment_ref, ['assessment_id', 'version', 'scan_id', 'facts_hash', 'usage_hash', 'rule_version', 'formal']);
  valid(sameFields(input.assessment_ref, assessment));

  // The engines return their raw result; only their live API envelopes include scan_ref.
  valid(record(input.license_compatibility) && !Object.hasOwn(input.license_compatibility, 'scan_ref') &&
    record(input.policy_evaluation) && !Object.hasOwn(input.policy_evaluation, 'scan_ref'));
  const compat = validateLicenseCompatibility({ ...input.license_compatibility, scan_ref: scan }, scan.scan_id);
  const policy = decodePolicyEvaluation({ ...input.policy_evaluation, scan_ref: scan }, scan.scan_id);
  const width = compat.matrix.licenses.length;
  valid(!compat.matrix.truncated && compat.matrix.cells.length === width * width &&
    compat.matrix.cells.every((c, i) => c.row === Math.floor(i / width) && c.col === i % width));
  valid(record(input.usage) && sameFields(input.usage, compat.usage) && sameFields(input.usage, policy.usage));
  const targets = { COMPATIBLE: 0, CONDITIONAL: 0, INCOMPATIBLE: 0, UNKNOWN: 0, REVIEW_REQUIRED: 0 };
  for (const assessment of compat.target_assessments) targets[assessment.status]++;
  valid(compat.summary.dependency_count === compat.target_assessments.length && sameFields(targets, compat.summary.target_counts));
  const counts = { PASS: 0, WAIVED: 0, UNKNOWN: 0, REVIEW_REQUIRED: 0, BLOCKED: policy.non_waivable_blocks.length };
  for (const finding of policy.component_decisions) counts[finding.decision]++;
  for (const finding of policy.pairwise_decisions) counts[finding.decision]++;
  valid(sameFields(counts, policy.counts));
  const hasPolicy = policy.policy_ref !== null, hasBundle = policy.waivers_ref !== null;
  const mode = hasPolicy ? (hasBundle ? 'policy_and_waivers' : 'policy_only') : (hasBundle ? 'waivers_only' : 'none');
  valid(policy.mode === mode && policy.evaluated_at === (hasBundle ? created : null));
  valid(Array.isArray(input.root_license_checks));
  for (const check of input.root_license_checks) {
    fields(check, ['file_path', 'sha256', 'text_license', 'copyleft_family', 'root_package_id', 'declared_license', 'spdx_text_conflict', 'support_state']);
    valid(relativePath(check.file_path) && check.file_path.split('/').length <= 5 &&
      /^(?:license(?:\.txt|\.md)?|copying(?:\.txt)?)$/i.test(check.file_path.split('/').at(-1) ?? '') &&
      hash(check.sha256) && text(check.text_license) && rootTextLicenses.includes(check.text_license) && typeof check.spdx_text_conflict === 'boolean' &&
      check.support_state === 'UNKNOWN' && [check.root_package_id, check.declared_license, check.copyleft_family].every(v => v === null || text(v)));
  }

  const p = input.governance_provenance;
  fields(p, ['policy_source', 'policy_version_id', 'policy_sha256', 'policy_title', 'requested_target_license', 'applied_waiver_ids',
    'ignored_waiver_ids', 'waiver_snapshot_count', 'immutability_note', 'waiver_audit']);
  valid(typeof p.policy_source === 'string' && ['active', 'explicit', 'none'].includes(p.policy_source) &&
    (hasPolicy ? text(p.policy_version_id) && policyVersion.test(p.policy_version_id) : p.policy_version_id === null) && (p.policy_source === 'none') === (policy.policy_ref === null) &&
    p.policy_version_id === (policy.policy_ref?.version_id ?? null) && p.policy_sha256 === (policy.policy_ref?.policy_sha256 ?? null) &&
    p.policy_title === (policy.policy_ref?.name ?? null) && text(p.immutability_note) &&
    (p.requested_target_license === null || (text(p.requested_target_license) && p.requested_target_license === compat.target.license && compat.target.source === 'explicit')) &&
    sortedIds(p.applied_waiver_ids) && sortedIds(p.ignored_waiver_ids) &&
    p.waiver_snapshot_count === (policy.waivers_ref?.waiver_count ?? 0) && Array.isArray(p.waiver_audit));
  const applied = new Map(policy.component_decisions.flatMap(d => d.waiver ? [[d.waiver.waiver_id, d.waiver] as const] : []));
  const ignored = new Map(policy.ignored_waivers.map(w => [w.waiver_id, w]));
  valid(p.applied_waiver_ids.length === applied.size && p.applied_waiver_ids.every(id => applied.has(id)) &&
    p.ignored_waiver_ids.length === ignored.size && p.ignored_waiver_ids.every(id => ignored.has(id) && !applied.has(id)));
  const seen = new Set<string>();
  for (const w of p.waiver_audit) {
    fields(w, ['waiver_id', 'status', 'reason', 'approver', 'expires_at', 'reason_code']);
    valid(waiverId(w.waiver_id) && !seen.has(w.waiver_id) && text(w.reason) && text(w.approver) && text(w.expires_at) &&
      /(?:Z|\+00:00)$/.test(w.expires_at) && Number.isFinite(Date.parse(w.expires_at)));
    seen.add(w.waiver_id);
    const grant = applied.get(w.waiver_id);
    if (grant) valid(w.status === 'applied' && w.reason_code === null && w.reason === grant.reason && w.approver === grant.approver && w.expires_at === grant.expires_at);
    else valid(w.status === 'ignored' && ignored.has(w.waiver_id) && w.reason_code === ignored.get(w.waiver_id)?.reason_code);
  }
  valid(seen.size === applied.size + ignored.size && sortedIds([...seen]) && seen.size <= Number(p.waiver_snapshot_count));
  return input as ReportGovernance;
}
