import type { Scan, ScanMode } from "../types/domain";

export const scanModeNames: Record<ScanMode, string> = {
  monorepo: "多根工作区",
  "single-root": "仅顶层单根",
};

export function ScanModeBadge({ mode }: { mode: Scan["scanMode"] }) {
  if (!mode) return null;
  return <span className="og-v33-scope-badge" data-scan-mode={mode}>{scanModeNames[mode]} · <code>{mode}</code></span>;
}

export function SingleRootManifestNotice({ scan, onNewScan }: { scan: Scan; onNewScan?: () => void }) {
  const missing = scan.scanMode === "single-root" && scan.diagnostics?.find(row => row.code === "dependency_manifest_not_found");
  if (!missing) return null;
  return <aside className="og-v32-note og-v33-scope-notice" aria-label="单根扫描诊断">
    <strong>输入顶层未找到依赖清单</strong>
    <p>若清单位于子目录，请新建扫描，选择「多根工作区」并重新提交同一输入。</p>
    <p><code>{missing.code}</code> · {missing.message}</p>
    {onNewScan && <button type="button" onClick={onNewScan}>新建多根扫描</button>}
  </aside>;
}
