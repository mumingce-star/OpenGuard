import { useEffect, useMemo, useState } from "react";
import type { Scan } from "../types/domain";
import { useDebouncedText } from "../hooks/useDebouncedText";
import {
  containerManifestTypes, containerRiskLevels, readContainerCompliance, sourceContainerError,
  type ContainerCompliancePage, type ContainerFinding, type ContainerImage, type ContainerManifest,
  type ContainerManifestType, type ContainerPinningStatus, type ContainerRiskLevel,
} from "../services/sourceContainerCompliance";
import { AiChecklist, AiReference, AiSearchField } from "./AiComplianceDetails";
import { LoadingDots, ReadFailure } from "./ui";

export const containerRiskLabels: Record<ContainerRiskLevel, string> = {
  high: "高风险",
  medium: "中风险",
  review_required: "待复核",
  low: "低风险",
};

const manifestTypeLabels: Record<ContainerManifestType, string> = {
  dockerfile: "Dockerfile",
  compose: "Docker Compose",
};

const pinningLabels: Record<ContainerPinningStatus, string> = {
  exempt: "免固定（scratch）",
  digest_pinned: "已固定 @sha256",
  tag_only: "仅固定可变标签",
  floating_tag: "浮动标签（:latest/缺标签）",
};

const containerTagNames: Record<string, string> = {
  unpinned_image: "未固定不可变摘要",
  floating_tag: "浮动标签",
  dynamic_source_gap: "动态变量来源缺口",
  redistribution_notice: "基础层再分发提醒",
  unknown_base_image: "未知基础镜像家族",
};

const findingLabels: Record<ContainerFinding["code"], string> = {
  CONTAINER_IMAGE_UNPINNED: "基础镜像未固定不可变摘要",
  CONTAINER_BASE_REDISTRIBUTION_NOTICE: "基础镜像或系统包再分发提醒",
  CONTAINER_DYNAMIC_SOURCE_GAP: "存在动态构建参数或变量缺口",
};

function ManifestCard({ manifest }: { manifest: ContainerManifest }) {
  return <article className="og-v34-rule" data-container-manifest={manifest.path}>
    <details>
      <summary>
        <strong><code>{manifest.path}</code></strong>
        <small> · {manifestTypeLabels[manifest.manifest_type]} · {manifest.stages_or_services.length} 个阶段/服务 · {manifest.packages.length} 项静态系统包</small>
      </summary>
      <p>SHA-256 <code>{manifest.sha256.slice(0, 12)}…</code> · 证据 <code>{manifest.evidence_id}</code></p>
      {manifest.linked_manifests.length > 0 && <p>关联构建清单：{manifest.linked_manifests.map(item => <code key={item}>{item} </code>)}</p>}
      {manifest.stages_or_services.length > 0 && <ul>
        {manifest.stages_or_services.map((entry, idx) => <li key={entry.evidence_id + ":" + idx}>
          <strong>{entry.kind === "stage" ? "阶段" : "服务"} {entry.name}</strong>
          {entry.stage_role && <>（<code>{entry.stage_role}</code>）</>}
          {entry.raw_ref && <> · <code>{entry.raw_ref}</code></>}
          {entry.is_internal_stage_ref && " · 内部阶段引用"}
          {entry.linked_dockerfile && <> · 关联 <code>{entry.linked_dockerfile}</code></>}
          {" · "}第 {entry.start_line}{entry.end_line !== entry.start_line ? "–" + entry.end_line : ""} 行
        </li>)}
      </ul>}
      {manifest.packages.length > 0 && <div className="og-v34-disclosure">
        <strong>静态识别系统软件包（{manifest.packages.length}）</strong>
        <ul>{manifest.packages.map((pkg, idx) => <li key={pkg.evidence_id + ":" + idx}>
          <code>{pkg.manager}</code> · <strong>{pkg.package}</strong>（阶段 {pkg.stage_name}，第 {pkg.start_line} 行）
          {pkg.license_hint && <> · 提示许可 <code>{pkg.license_hint}</code></>}
        </li>)}</ul>
      </div>}
      {manifest.coverage_gaps.length > 0 && <div className="og-v34-gap">
        <strong>静态解析覆盖缺口（{manifest.coverage_gaps.length}）</strong>
        <ul>{manifest.coverage_gaps.map((gap, idx) => <li key={gap.evidence_id + ":" + idx}>
          <code>{gap.code}</code> · {gap.detail}
        </li>)}</ul>
      </div>}
    </details>
  </article>;
}

function ImageCard({ image }: { image: ContainerImage }) {
  return <article className="og-v34-asset" data-container-image={image.image_id} data-container-risk={image.risk_level}>
    <header>
      <div>
        <h3><code>{image.raw_ref}</code></h3>
        <small><code>{image.manifest_path}</code> · {image.manifest_type === "dockerfile" ? "阶段" : "服务"} <strong>{image.stage_or_service}</strong> · 第 {image.start_line}{image.end_line !== image.start_line ? "–" + image.end_line : ""} 行</small>
      </div>
      <span className="og-v34-risk" data-ai-risk={image.risk_level}>{containerRiskLabels[image.risk_level]}</span>
    </header>
    <dl className="og-v34-facts">
      <div><dt>基础镜像家族</dt><dd><code>{image.base_family}</code></dd></div>
      <div><dt>底层系统家族</dt><dd><code>{image.base_os_family ?? "未识别"}</code></dd></div>
      <div><dt>固定状态</dt><dd>{pinningLabels[image.pinning_status]}</dd></div>
      <div><dt>阶段角色</dt><dd><code>{image.stage_role}</code></dd></div>
    </dl>
    <p>{image.license_summary}</p>
    {image.risk_tags.length > 0 && <ul className="og-v34-tags" aria-label="容器风险标签">
      {image.risk_tags.map(tag => <li key={tag} title={tag}>{containerTagNames[tag] ?? tag}</li>)}
    </ul>}
    {image.checklist.length > 0 && <details className="og-v34-disclosure">
      <summary>人工核验清单（{image.checklist.length}）</summary>
      <AiChecklist items={image.checklist} />
      {image.rule_matched && <AiReference source={image.rule_matched.reference} />}
    </details>}
    <small>镜像 ID <code>{image.image_id}</code> · SHA-256 <code>{image.sha256.slice(0, 12)}…</code></small>
  </article>;
}

export function ContainerComplianceWorkbench({ scan }: { scan: Scan }) {
  const [q, setQuery] = useState("");
  const [manifestType, setManifestType] = useState<ContainerManifestType>();
  const [riskLevel, setRiskLevel] = useState<ContainerRiskLevel>();
  const [limit, setLimit] = useState(25);
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [reply, setReply] = useState<{ request: string; page?: ContainerCompliancePage; error?: string }>();
  const key = useDebouncedText(q);
  const options = useMemo(() => ({
    q: key, manifest_type: manifestType, risk_level: riskLevel, limit, offset,
  }), [key, manifestType, riskLevel, limit, offset]);
  const requestKey = JSON.stringify([scan.id, options, attempt]);
  const waitingForInput = q !== key;

  useEffect(() => {
    if (waitingForInput) return;
    const controller = new AbortController();
    void readContainerCompliance(scan.id, options, controller.signal).then(page => {
      if (!controller.signal.aborted) setReply({ request: requestKey, page });
    }, failure => {
      if (!controller.signal.aborted) setReply({ request: requestKey, error: sourceContainerError(failure) });
    });
    return () => controller.abort();
  }, [scan.id, requestKey, options, waitingForInput]);

  const current = !waitingForInput && reply?.request === requestKey ? reply : undefined;
  const page = current?.page;
  const retry = () => setAttempt(value => value + 1);

  return <section className="og-v34-shell og-v34-workbench" aria-label="容器与 Compose 合规工作台" data-container-compliance-workbench>
    <div className="og-v34-section">
      <h2>容器与 Compose 静态合规</h2>
      {page && <>
        <p>规则库版本 <code>{page.ruleset_version}</code>（纯离线静态解析，不拉取远端镜像层）</p>
        <dl className="og-v34-counts">
          <div><dt>容器清单</dt><dd>{page.summary.total_manifests}</dd></div>
          <div><dt>外部镜像</dt><dd>{page.summary.external_image_count}</dd></div>
          <div data-v35-count="unpinned_image_count"><dt>未固定摘要</dt><dd>{page.summary.unpinned_image_count}</dd></div>
          <div><dt>浮动标签</dt><dd>{page.summary.floating_tag_count}</dd></div>
          <div><dt>动态来源缺口</dt><dd>{page.summary.dynamic_gap_count}</dd></div>
          <div><dt>再分发提醒</dt><dd>{page.summary.redistribution_notice_count}</dd></div>
          <div><dt>未知基础镜像</dt><dd>{page.summary.unknown_base_image_count}</dd></div>
        </dl>
        <p className="og-v34-action">{page.next_action}</p>
      </>}
      <div className="og-v34-filters">
        <AiSearchField label="搜索容器镜像" placeholder="清单路径、阶段、服务或镜像坐标" value={q}
          onChange={event => { setQuery(event.target.value); setOffset(0); }} />
        <label className="og-field">清单类型<select value={manifestType ?? ""}
          onChange={event => { setManifestType(containerManifestTypes.find(item => item === event.target.value)); setOffset(0); }}>
          <option value="">全部清单</option>
          {containerManifestTypes.map(value => <option key={value} value={value}>{manifestTypeLabels[value]}</option>)}
        </select></label>
        <label className="og-field">容器风险<select value={riskLevel ?? ""}
          onChange={event => { setRiskLevel(containerRiskLevels.find(item => item === event.target.value)); setOffset(0); }}>
          <option value="">全部风险</option>
          {containerRiskLevels.map(value => <option key={value} value={value}>{containerRiskLabels[value]}</option>)}
        </select></label>
        <label className="og-field">每页镜像数<select value={limit}
          onChange={event => { setLimit(Number(event.target.value)); setOffset(0); }}>
          {[10, 25, 50, 100].map(value => <option key={value}>{value}</option>)}
        </select></label>
      </div>
      {current?.error ? <ReadFailure title="容器合规读取失败" error={current.error} retry={retry} />
        : !page ? <LoadingDots label="正在读取容器合规数据…" />
        : <div className="og-v34-pagination" aria-label="容器镜像分页">
          <p role="status">显示 {page.images.length ? page.offset + 1 : 0}–{page.images.length ? page.offset + page.images.length : 0}，共匹配 {page.filtered_total} 项</p>
          <div className="og-actions">
            <button type="button" disabled={!page.offset} onClick={() => setOffset(Math.max(0, page.offset - page.limit))}>上一页镜像</button>
            <button type="button" disabled={page.offset + page.images.length >= page.filtered_total || !page.images.length}
              onClick={() => setOffset(page.offset + page.limit)}>下一页镜像</button>
          </div>
        </div>}
    </div>
    {page && page.manifests.length > 0 && <section className="og-v34-section" aria-label="容器清单拓扑与系统包">
      <h3>容器清单拓扑与静态系统包（{page.manifests.length}）</h3>
      <div className="og-v34-rules">
        {page.manifests.map(manifest => <ManifestCard key={manifest.path} manifest={manifest} />)}
      </div>
    </section>}
    {page && page.findings.length > 0 && <section className="og-v34-section" aria-label="容器合规提示与发现">
      <h3>容器提示与发现（{page.findings.length}）</h3>
      {page.findings.map((finding, idx) => <article key={finding.code + ":" + finding.manifest_path + ":" + idx}
        className={finding.code === "CONTAINER_DYNAMIC_SOURCE_GAP" ? "og-v34-gap" : "og-v34-remote"}
        data-container-finding={finding.code}>
        <h4><code>{finding.code}</code> · {findingLabels[finding.code]}</h4>
        <p><code>{finding.manifest_path}</code>{finding.stage_or_service ? <> · {finding.stage_or_service}</> : ""}{finding.image_ref ? <> · <code>{finding.image_ref}</code></> : ""}</p>
        <p>{finding.message}</p>
      </article>)}
    </section>}
    {page && (page.images.length > 0 ? <div className="og-v34-asset-list">
      {page.images.map(image => <ImageCard key={image.image_id} image={image} />)}
    </div> : <div className="og-v34-section">
      <p role="status">{page.summary.total_manifests === 0 ? "本次扫描未发现 Dockerfile 或 Docker Compose 清单。" : "当前筛选条件无匹配容器镜像。请调整条件或翻页。"}</p>
    </div>)}
  </section>;
}
