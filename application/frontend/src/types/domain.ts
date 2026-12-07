export type Severity = "critical" | "high" | "medium" | "low" | "info";
export type Mode = "mock" | "api";
export type ScanStatus =
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "partial"
  | "cancelled";
export type Handling = "open" | "reviewing" | "resolved";
export type Verification = "unverified" | "passed" | "failed";
export type FactVerification =
  | "verified"
  | "pending"
  | "unknown"
  | "not_applicable"
  | "rejected";
export type ResourceType =
  | "Package"
  | "Model"
  | "Dataset"
  | "API"
  | "Service"
  | "Asset";
export type EvidenceKind = "code" | "license" | "rule";
export interface Evidence {
  sourceKind?: string;
  id: string;
  kind: EvidenceKind;
  label: string;
  source: string;
  path?: string;
  url?: string;
  startLine?: number;
  highlightLines?: number[];
  text: string | null;
  verificationStatus?: FactVerification;
}
export interface Risk {
  id: string;
  resourceId: string;
  title: string;
  severity: Severity;
  handling: Handling;
  verification: Verification;
  fact: string | null;
  conclusion: string | null;
  remediation: string | null;
  ai: { status: "ready" | "failed" | "unavailable"; text: string | null };
  evidenceIds: string[];
  outcome?: string;
  ruleId?: string;
}
export interface Resource {
  id: string;
  name: string;
  type: ResourceType;
  version: string | null;
  origin: string | null;
  license: string | null;
  licenseStatus: "confirmed" | "review_required" | "unknown";
  evidenceIds: string[];
  provider?: string | null;
  ecosystem?: string | null;
  manifestPath?: string;
  sourceFormats?: import("../services/sourceFormats").SourceFormat[];
  authorizationStatus?: FactVerification;
  licenseVerification?: FactVerification;
  detectedBy?: string[];
  confidence?: number | null;
}
export type GroupAdviceKind = "group_ai" | "historical" | "rule" | "unavailable";
export interface RiskGroupingGroup {
  id: string;
  category_id: string;
  category_name: string;
  title: string;
  summary: string;
  finding_ids: string[];
  resource_ids: string[];
  severity_counts: Record<Severity, number>;
  advice: { kind: GroupAdviceKind; summary: string; steps: string[] };
}
export interface RiskGrouping {
  version: string;
  finding_count: number;
  resource_count: number;
  groups: RiskGroupingGroup[];
}
// Independent report projection, not synthesized from a material-claims response.
export interface DeclarationSnapshot {
  scan_id: string;
  project_revision: string | null;
  resources: {
    resource_id: string; version: string | null; resource_evidence_ids: string[];
    license_expression_id: string | null; expression: string; normalized_ids: string[];
    declaration_evidence_ids: string[];
    evidence: { evidence_id: string; source_sha256: string | null }[];
  }[];
}
export type ScanUsageFlags = Record<"commercial" | "distributed" | "modified" | "network_service", boolean | null>;

export interface ProjectRootCoverage {
  root_id: string | null;
  root_path: string;
  name: string;
  ecosystem: string | null;
  manifest_paths: string[];
  resource_count: number;
  licensed_resource_count: number;
  unlicensed_resource_count: number;
  finding_count: number;
  status: "ok" | "partial" | "unobserved";
}

export type ScanMode = "monorepo" | "single-root";

export interface Scan {
  id: string;
  mode: Mode;
  scanMode?: ScanMode;
  project: string;
  revision?: string | null;
  input: string;
  createdAt: string | null;
  startedAt?: string | null;
  finishedAt: string | null;
  status: ScanStatus;
  stageIndex: number;
  stages: string[];
  error: string | null;
  diagnostics?: { code: string; message: string; stage?: string; tool?: string | null; recoverable?: boolean; evidence_ids?: string[] }[];
  resources: Resource[];
  projectRoots?: ProjectRootCoverage[];
  resourceRootMap?: Readonly<Record<string, string>>;
  projectRootInventoryComplete?: boolean;
  risks: Risk[];
  evidence: Evidence[];
  progress?: number;
  workProgress?: { percent: number; operation: string };
  progressEvents?: ScanProgressEvents;
  aiProgress?: { groupsTotal: number; groupsDone: number; requests: number; cacheHits: number; successfulGroups: number; elapsedSeconds: number; etaSeconds: [number, number] | null; etaScope: "ai_stage" };
  reportFormats?: ReportFormat[];
  grouping?: RiskGrouping;
  resultsReady?: boolean;
  // This frontend contract requires complete snapshots; reject paginated fragments.
  completeness: "full";
  snapshotVersion: string;
  declarationSnapshot?: DeclarationSnapshot | null;
  // null is a known omitted declaration; undefined means the source was unavailable.
  declaredUsage?: ScanUsageFlags | null;
}
export interface ScanInput {
  singleRoot?: boolean;
  resolveLocalMaterials?: boolean;
  usage?: import("../services/assessments").Usage;
  kind: "github" | "zip";
  url?: string;
  file?: File;
  scopes?: string[];
}
export const statusLabels: Record<ScanStatus, string> = {
  queued: "等待中",
  running: "执行中",
  completed: "扫描完成",
  failed: "失败",
  partial: "扫描部分完成",
  cancelled: "已取消",
};
export const handlingLabels: Record<Handling, string> = {
  open: "待处理",
  reviewing: "复核中",
  resolved: "已处理",
};
export const verificationLabels: Record<Verification, string> = {
  unverified: "未复扫验证",
  passed: "复扫通过",
  failed: "复扫未通过",
};
export const severityLabels: Record<Severity, string> = {
  critical: "严重",
  high: "高风险",
  medium: "中风险",
  low: "低风险",
  info: "提示",
};
export const resourceTypes: ResourceType[] = [
  "Package",
  "Model",
  "Dataset",
  "API",
  "Service",
  "Asset",
];

export const factVerificationLabels: Record<FactVerification, string> = {
  verified: "已核验",
  pending: "待核验",
  unknown: "未知",
  not_applicable: "不适用",
  rejected: "已驳回",
};

export type ReportFormat = "html" | "json" | "csv" | "resource_inventory";


export interface ScanProgressEvent {
  sequence: number;
  phase: "ingestion" | "inventory" | "scan" | "normalize" | "rules" | "ai_assist" | "report";
  state: "start" | "end" | "completed" | "partial" | "failed" | "cancelled";
  percent: number;
  observed_at: string;
}
export interface ScanProgressEvents {
  schema_version: "openguard.progress-events/1";
  scan_id: string;
  terminal_status: ScanStatus;
  source?: string | null;
  project_name?: string | null;
  events: ScanProgressEvent[];
  recording_complete: boolean;
}
