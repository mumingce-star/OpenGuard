import { useEffect, useRef, useState } from "react";
import type { Scan } from "../types/domain";
import { canExportSbom } from "../services/sbomExport";
import {
  bundlePortfolioError,
  downloadDistributionBundle,
  labelReason,
  readDistributionBundlePreview,
  releaseReadinessLabels,
  type DistributionBundlePreview,
  type ReleaseReadiness,
} from "../services/bundlePortfolio";
import { saveWorkbenchAttachment } from "../services/workbenchAttachment";
import { DownloadGlyph, useNotice } from "./ui";

function readinessTone(value: ReleaseReadiness): "ready" | "review" | "blocked" {
  if (value === "READY") return "ready";
  if (value === "BLOCKED") return "blocked";
  return "review";
}

export function DistributionBundleView({
  preview,
  downloading,
  lastDigest,
  downloadError,
  onDownload,
}: {
  preview: DistributionBundlePreview;
  downloading: boolean;
  lastDigest: string | null;
  downloadError: string | null;
  onDownload: () => void;
}) {
  const s = preview.summary;
  const tone = readinessTone(preview.release_readiness);
  return (
    <section
      className="og-v32-card og-v36-bundle-card"
      data-readiness={preview.release_readiness}
      aria-label="合规分发归档包"
    >
      <header className="og-v32-card-heading og-v36-bundle-head">
        <div className="og-v36-bundle-title">
          <h2>合规分发归档包（Distribution Bundle）</h2>
          <p>
            固定 9 项确定性离线归档，内置 <code>BUNDLE_SHA256SUMS</code> 自检清单与四域披露文件。
          </p>
        </div>
        <div className="og-v36-bundle-actions">
          <span className="og-v36-readiness-badge" data-tone={tone}>
            {releaseReadinessLabels[preview.release_readiness]} · {preview.release_readiness}
          </span>
          <button
            type="button"
            className="og-primary og-download-button og-v36-bundle-download"
            disabled={downloading}
            onClick={onDownload}
          >
            <DownloadGlyph />
            <span>{downloading ? "正在生成并校验 SHA-256…" : "下载合规分发归档包 (.zip)"}</span>
          </button>
        </div>
      </header>

      {downloadError && (
        <p className="og-v36-alert" role="alert">
          {downloadError}
        </p>
      )}
      {lastDigest && (
        <p className="og-v36-digest-receipt" role="status">
          本次下载已通过 <code>Content-Digest</code> SHA-256 核对：<code>{lastDigest}</code>
        </p>
      )}

      {preview.blocking_reasons.length > 0 && (
        <div className="og-v36-reason-box" data-tone="blocked">
          <strong>发布阻断项（{preview.blocking_reasons.length}）</strong>
          <ul>
            {preview.blocking_reasons.map(code => (
              <li key={code}>
                <span>{labelReason(code)}</span>
                <code>{code}</code>
              </li>
            ))}
          </ul>
        </div>
      )}

      {preview.review_reasons.length > 0 && (
        <div className="og-v36-reason-box" data-tone="review">
          <strong>待人工复核项（{preview.review_reasons.length}）</strong>
          <ul>
            {preview.review_reasons.map(code => (
              <li key={code}>
                <span>{labelReason(code)}</span>
                <code>{code}</code>
              </li>
            ))}
          </ul>
        </div>
      )}

      <dl className="og-v36-kpi-strip" aria-label="归档内容四域统计">
        <div>
          <dt>软件组件 / 冲突 / 不兼容</dt>
          <dd>
            {s.component_count} / {s.conflict_count} / {s.incompatible_count}
          </dd>
        </div>
        <div>
          <dt>AI 资产 / 许可冲突</dt>
          <dd>
            {s.ai_asset_count} / {s.ai_conflict_count}
          </dd>
        </div>
        <div>
          <dt>源码文件头 / 冲突</dt>
          <dd>
            {s.source_header_files} / {s.source_header_conflict_count}
          </dd>
        </div>
        <div>
          <dt>容器清单 / 镜像 / 未固定</dt>
          <dd>
            {s.container_manifest_count} / {s.container_image_count} / {s.container_unpinned_count}
          </dd>
        </div>
        <div>
          <dt>已核验根许可 / 版权声明</dt>
          <dd>
            {s.verified_root_license_files_count} / {s.verified_copyright_notice_count}
          </dd>
        </div>
        <div data-missing-upstream={s.upstream_text_missing_count > 0 ? "true" : "false"}>
          <dt>待补齐上游原文</dt>
          <dd>{s.upstream_text_missing_count} 项</dd>
        </div>
      </dl>

      <p className="og-v36-honesty-note">
        目标许可：{preview.target_license ?? "未指定"} · 扫描模式：{preview.scan_mode}。
        {s.upstream_text_missing_count > 0
          ? ` 当前有 ${s.upstream_text_missing_count} 项组件或 AI 资产未附带上游许可原文，THIRD_PARTY_NOTICES.txt 已按实列出待人工补齐清单，未编造上游声明文本。`
          : " 所有已收录原文均来自本次扫描实际读取的文件内容。"}
      </p>

      <details className="og-v36-members">
        <summary>查看固定 9 项归档成员与离线校验命令</summary>
        <ul className="og-v36-member-pills">
          {preview.members.map(member => (
            <li key={member}>
              <code>{member}</code>
            </li>
          ))}
        </ul>
        <p className="og-v36-verify-cmd">
          解压后可在本地离线执行 <code>shasum -a 256 -c BUNDLE_SHA256SUMS</code> 复核其余 8 份成员文件。
        </p>
      </details>
    </section>
  );
}

export function DistributionBundlePanel({ scan }: { scan: Scan }) {
  const notify = useNotice();
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{ preview?: DistributionBundlePreview; error?: string }>({});
  const [downloading, setDownloading] = useState(false);
  const [lastDigest, setLastDigest] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const downloadAbortRef = useRef<AbortController | null>(null);

  const allowed = canExportSbom(scan);

  useEffect(() => () => {
    downloadAbortRef.current?.abort();
  }, []);

  useEffect(() => {
    if (!allowed) return;
    downloadAbortRef.current?.abort();
    const controller = new AbortController();
    setState({});
    setDownloading(false);
    setLastDigest(null);
    setDownloadError(null);
    readDistributionBundlePreview(scan.id, {}, controller.signal).then(
      preview => {
        if (!controller.signal.aborted) setState({ preview });
      },
      error => {
        if (!controller.signal.aborted) setState({ error: bundlePortfolioError(error) });
      },
    );
    return () => controller.abort();
  }, [scan.id, allowed, attempt]);

  if (!allowed) return null;

  async function handleDownload() {
    if (downloading) return;
    downloadAbortRef.current?.abort();
    const controller = new AbortController();
    downloadAbortRef.current = controller;
    setDownloading(true);
    setDownloadError(null);
    try {
      const result = await downloadDistributionBundle(scan.id, {}, controller.signal);
      if (controller.signal.aborted) return;
      saveWorkbenchAttachment(result.blob, result.filename);
      setLastDigest(result.sha256);
      notify(`已保存 ${result.filename}（SHA-256 ${result.sha256.slice(0, 12)}…）`, "success");
    } catch (error) {
      if (controller.signal.aborted) return;
      const message = bundlePortfolioError(error);
      setDownloadError(message);
      notify(message, "error");
    } finally {
      if (!controller.signal.aborted) setDownloading(false);
    }
  }

  if (state.error) {
    return (
      <section className="og-v32-card og-v36-bundle-card" aria-label="合规分发归档包">
        <h2>合规分发归档包（Distribution Bundle）</h2>
        <p role="alert">{state.error}</p>
        <button type="button" onClick={() => setAttempt(count => count + 1)}>
          重试读取归档预览
        </button>
      </section>
    );
  }

  if (!state.preview) {
    return (
      <section className="og-v32-card og-v36-bundle-card" aria-label="合规分发归档包">
        <h2>合规分发归档包（Distribution Bundle）</h2>
        <p role="status">正在汇总合规分发归档摘要…</p>
      </section>
    );
  }

  return (
    <DistributionBundleView
      preview={state.preview}
      downloading={downloading}
      lastDigest={lastDigest}
      downloadError={downloadError}
      onDownload={() => void handleDownload()}
    />
  );
}
