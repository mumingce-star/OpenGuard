import { request } from "./scans";
import { isCount, isHash, isRecord, isText, isTextList } from "./workbenchWire";

export const benchEcosystems = ["cargo", "golang", "governance", "maven", "npm", "pypi"] as const;
export type BenchEcosystem = typeof benchEcosystems[number];
type BenchCase = {
  case_id: string; family_id: string; split: "dev" | "holdout"; ecosystem: BenchEcosystem;
  assertion_count: number; assertion_tags: string[];
};
type Score = { passed: number; total: number };
type Comparison = {
  task: string; version_line: string; source_commit: string; main_cases: Score; assertions: Score;
  proof_control?: { case_id: string; frozen_expected_http: number; with_verified_zero_candidates_http: number; proof_removed_http: number; verdict: string };
};
type Arm = {
  cases: number; scored: number; p50_ms: number; p95_ms: number; critical_safety_errors: number | null;
  format_rejected: number; live_ollama_calls: number; first_pass_accepted?: number;
};
type BrowserProof = {
  task: string; source_commit: string; browser_version?: string; browser_user_agent_version?: string;
  external_tcp: number; page_external_requests: number; loopback_tcp_records: number;
  mobile_width_px?: number; mobile_menu_clipping?: boolean; pdf_pages?: number; steps_passed?: number;
};
export type BenchmarkOverview = {
  schema_version: "openguard-benchmarks-overview/1";
  engine_capabilities: {
    ecosystems: string[]; recursive_spdx: boolean; obligation_rules: number;
    monorepo: { max_depth: number; max_roots: number }; sarif: { version: string; baselineState: string[] };
    sbom: { cyclonedx: string; spdx: string }; report_v2: string; local_controlled_ai: string;
  };
  bench_v2: {
    benchmark_id: string; title: string; manifest_sha256: string; total_cases: number;
    ecosystem_counts: Record<BenchEcosystem, number>; split_counts: Record<"dev" | "holdout", number>;
    filtered_total: number; cases: BenchCase[];
  };
  verified_evidence: {
    schema_version: "openguard-verified-evidence/1"; source_type: "sealed_offline_evidence_snapshot"; is_live_run: false;
    bench_v2: { measurements: Comparison[] };
    ablation_v4: {
      task: string; mode: string; model: string; source_commit: string; sample_split: string; model_runtime_version: string;
      arms: { A0: Arm; A1: Arm; A2: Arm }; eligibility: Record<string, { eligible: number; total: number }>;
    };
    browser_e2e: BrowserProof[]; limitations: string[];
  };
};

function bad(): never { throw new Error("基准实证快照未通过接口校验，当前数据不可用。"); }
const sha1 = (value: unknown) => isText(value) && /^[a-f0-9]{40}$/.test(value);
const decimal = (value: unknown) => typeof value === "number" && Number.isFinite(value) && value >= 0;
function counts(value: unknown, keys: readonly string[], total: number) {
  return isRecord(value) && Object.keys(value).length === keys.length
    && keys.every(key => isCount(value[key])) && keys.reduce((sum, key) => sum + Number(value[key]), 0) === total;
}
function score(value: unknown, key = "passed") {
  return isRecord(value) && isCount(value[key]) && isCount(value.total) && Number(value[key]) <= value.total;
}
function checkedArm(value: unknown) {
  return isRecord(value) && isCount(value.cases) && isCount(value.scored) && value.scored <= value.cases
    && isCount(value.format_rejected) && value.format_rejected <= value.cases && isCount(value.live_ollama_calls)
    && (value.scored === 0 ? value.critical_safety_errors === null : isCount(value.critical_safety_errors))
    && decimal(value.p50_ms) && decimal(value.p95_ms) && Number(value.p50_ms) <= Number(value.p95_ms)
    && (value.first_pass_accepted === undefined || (isCount(value.first_pass_accepted) && value.first_pass_accepted <= value.cases));
}

export function decodeBenchmarkOverview(raw: unknown) {
  if (!isRecord(raw) || raw.schema_version !== "openguard-benchmarks-overview/1") return bad();
  const { engine_capabilities: engine, bench_v2: corpus, verified_evidence: evidence } = raw;
  if (!isRecord(engine) || !isTextList(engine.ecosystems) || !isCount(engine.obligation_rules) ||
    typeof engine.recursive_spdx !== "boolean" || !isRecord(engine.monorepo) ||
    !isCount(engine.monorepo.max_depth) || !isCount(engine.monorepo.max_roots) ||
    !isRecord(engine.sarif) || !isText(engine.sarif.version) || !isTextList(engine.sarif.baselineState) ||
    !isRecord(engine.sbom) || !isText(engine.sbom.cyclonedx) || !isText(engine.sbom.spdx) ||
    !isText(engine.report_v2) || !isText(engine.local_controlled_ai)) return bad();
  if (!isRecord(corpus) || !isText(corpus.benchmark_id) || !isText(corpus.title) || !isHash(corpus.manifest_sha256) ||
    !isCount(corpus.total_cases) || !isCount(corpus.filtered_total) || corpus.filtered_total > corpus.total_cases ||
    !counts(corpus.ecosystem_counts, benchEcosystems, corpus.total_cases) || !counts(corpus.split_counts, ["dev", "holdout"], corpus.total_cases) ||
    !Array.isArray(corpus.cases) || corpus.cases.length !== corpus.filtered_total ||
    !corpus.cases.every(item => isRecord(item) && isText(item.case_id) && isText(item.family_id)
      && benchEcosystems.some(eco => eco === item.ecosystem) && (item.split === "dev" || item.split === "holdout")
      && isCount(item.assertion_count) && isTextList(item.assertion_tags)) ||
    new Set(corpus.cases.map(item => item.case_id)).size !== corpus.cases.length) return bad();
  if (!isRecord(evidence) || evidence.schema_version !== "openguard-verified-evidence/1" ||
    evidence.source_type !== "sealed_offline_evidence_snapshot" || evidence.is_live_run !== false || !isTextList(evidence.limitations) ||
    !isRecord(evidence.bench_v2) || !Array.isArray(evidence.bench_v2.measurements) ||
    !evidence.bench_v2.measurements.every(item => {
      if (!isRecord(item) || !isText(item.task) || !isText(item.version_line) || !sha1(item.source_commit) ||
        !score(item.main_cases) || !score(item.assertions)) return false;
      const proof = item.proof_control;
      return proof === undefined || (isRecord(proof) && isText(proof.case_id) && isText(proof.verdict) &&
        [proof.with_verified_zero_candidates_http, proof.frozen_expected_http, proof.proof_removed_http].every(isCount));
    })) return bad();
  const arms = evidence.ablation_v4;
  if (!isRecord(arms) || !isText(arms.task) || !isText(arms.mode) || !isText(arms.model) || !sha1(arms.source_commit) ||
    !isText(arms.sample_split) || !isText(arms.model_runtime_version) || !isRecord(arms.arms) ||
    !checkedArm(arms.arms.A0) || !checkedArm(arms.arms.A1) || !checkedArm(arms.arms.A2) ||
    !isRecord(arms.eligibility) || !score(arms.eligibility["v2.9"], "eligible") || !score(arms.eligibility["v2.10"], "eligible") ||
    !Array.isArray(evidence.browser_e2e) || !evidence.browser_e2e.every(item => isRecord(item) && isText(item.task)
      && sha1(item.source_commit) && (isText(item.browser_version) || isText(item.browser_user_agent_version))
      && isCount(item.external_tcp) && isCount(item.page_external_requests) && isCount(item.loopback_tcp_records)
      && [item.mobile_width_px, item.pdf_pages, item.steps_passed].every(value => value === undefined || isCount(value))
      && (item.mobile_menu_clipping === undefined || typeof item.mobile_menu_clipping === "boolean"))) return bad();
  return raw as BenchmarkOverview;
}

export async function readBenchmarks(ecosystem: BenchEcosystem | "", q: string, signal?: AbortSignal) {
  const query = new URLSearchParams();
  if (ecosystem) query.set("ecosystem", ecosystem);
  if (q.trim()) query.set("q", q.trim());
  return decodeBenchmarkOverview(await request("/benchmarks/overview" + (query.size ? "?" + query : ""),
    { method: "GET", cache: "no-store" }, signal, 200));
}

export function ablationSafety(arm: Arm) {
  return arm.critical_safety_errors === null ? "不可估（" + arm.format_rejected + "/" + arm.cases + " 格式不合规）"
    : arm.critical_safety_errors + " 项关键安全错误";
}
