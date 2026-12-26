import { ChangeGateCommands } from "../components/ChangeGateCommands";
import { copyText, useNotice } from "../components/ui";

export const cliSarif = "python3.12 -B openguard.py scan ./my-project --format sarif --output findings.sarif";

export const prGateWorkflow = `# Default: offline comparison of the two checked-out PR commits.
# Set the repository variable OPENGUARD_MODE to full for the original v3.0.0 scan.
name: OpenGuard PR gate
on:
  pull_request:
permissions:
  contents: read
  # If enabling upload-sarif for a trusted job, grant security-events: write.
jobs:
  openguard:
    if: vars.OPENGUARD_MODE == 'full'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
        with:
          persist-credentials: false
      - uses: mumingce-star/OpenGuard@v3.0.0
        id: openguard
        with:
          target: '.'
          usage: distributed
          fail-on: incompatible,policy
          # Replace empty paths with the downstream repository's local JSON files.
          policy: ''
          waivers: ''
          baseline: ''
          sbom-format: both
          upload-sarif: 'false'
          summary: 'true'
      - uses: actions/upload-artifact@v4
        if: \${{ always() && steps.openguard.outputs.report-file != '' }}
        with:
          name: openguard-scan
          path: |
            \${{ steps.openguard.outputs.report-file }}
            \${{ steps.openguard.outputs.markdown-file }}
            \${{ steps.openguard.outputs.sarif-file }}
            \${{ steps.openguard.outputs.cyclonedx-file }}
            \${{ steps.openguard.outputs.spdx-file }}

  changed-scope:
    if: vars.OPENGUARD_MODE != 'full'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: mumingce-star/OpenGuard@feat/v3.7-verify-trends-diffgate
        id: changes
        with:
          mode: diff-gate
          diff-base: \${{ github.event.pull_request.base.sha }}
          diff-head: \${{ github.event.pull_request.head.sha }}
          usage: distributed
          fail-on: blocked,conflict,incompatible,policy
          pr-comment-path: \${{ runner.temp }}/openguard-pr-comment.md
      - uses: actions/upload-artifact@v4
        if: \${{ always() && steps.changes.outputs.pr-comment-path != '' }}
        with:
          name: openguard-changes
          path: |
            \${{ steps.changes.outputs.report-file }}
            \${{ steps.changes.outputs.pr-comment-path }}
            \${{ steps.changes.outputs.sarif-file }}
`;

export function DevOpsGuide() {
  const notify = useNotice();
  return <details className="og-devops-guide">
    <summary>CLI、GitHub Action 与 SARIF 接入</summary>
    <h2>在工作台浏览 SARIF</h2>
    <p>完成或部分完成扫描后，可在「扫描概览」或「合规报告」预览、下载 SARIF 2.1.0。在「扫描差异」明确选择基线后，可按新增、未变和目标未观测筛选发现，并下载带基线状态的原件。</p>
    <h2>现代锁文件与扫描范围</h2>
    <p>工作台可按 pnpm-lock.yaml v6/v9、Yarn Classic/Berry 的 yarn.lock、requirements.lock、constraints.txt 和 build.gradle(.kts) 定位已记录证据。锁文件和约束声明仍需结合原文核验适用性。</p>
    <p>默认发现多根。只检查输入顶层时，在新建扫描中选「仅顶层单根」，或在 CLI 的 scan 命令附加 <code>--single-root</code>。仅有嵌套清单的仓库应选择多根。</p>
    <h3>从锁文件定位变更</h3>
    <p>将 pyproject.toml 与 uv.lock 或 poetry.lock 放在同一目录，Pipenv 使用 Pipfile.lock。Composer 读取 composer.json 与 composer.lock，多个许可选项按 SPDX 的 OR 关系核验。</p>
    <p>NuGet 从 packages.lock.json 按包名和解析版本归并跨框架证据。vcpkg.json 的版本下限和基线保留为线索，固定版本取自 overrides。</p>
    <p>在「资源清单」按来源格式筛选，核对冲突两侧后，使用下方增量命令生成 PR 摘要。需要审阅完整坐标时，可下载 CycloneDX 或 SPDX。</p>
    <h2>AI 资产用途与导出</h2>
    <p>在 CLI 的 <code>scan</code> 命令中用 <code>--usage training,redistributed_assets</code> 记录训练和再分发用途。用 <code>--fail-on conflict</code> 在自动化流程中检查不可豁免的许可冲突。</p>
    <p>从扫描概览下载 AI-BOM。CycloneDX 1.5 用 <code>machine-learning-model</code> 和 <code>data</code> 记录模型及数据集。SPDX 2.3 用 <code>OTHER</code> 和 <code>openguard:ai:*</code> 注释保留 AI 资产线索。请结合任务的证据与覆盖缺口复核导出。</p>
    <h2>在本地或 CI 扫描</h2>
    <p>在 OpenGuard 发布包目录中使用安装了锁定依赖的 CPython 3.12，扫描项目目录或 ZIP。输出文件必须是新文件。</p>
    <div className="og-actions"><button type="button" onClick={() => void copyText(cliSarif, notify)}>复制 SARIF 命令</button></div>
    <pre><code>{cliSarif}</code></pre>
    <p>退出码 0 为未命中所选门禁，1 为命中门禁，2 为参数、输入或运行环境错误。未知及待核验项仍需复核。</p>
    <p>基线比较使用 <code>--baseline</code> 指向先前生成的 <code>openguard-cli-scan/3</code> JSON。需要拒绝上下文不一致时，同时加上 <code>--strict-baseline-context</code>。仅扫描输入根清单可用 <code>--single-root</code>。</p>
    <ChangeGateCommands />
    <h3>在 GitHub Pull Request 中生成产物</h3>
    <p>将示例复制到下游仓库的工作流目录。默认使用 <code>mode: diff-gate</code> 比较两个提交，保存离线 PR 摘要、JSON 和 SARIF。设置仓库变量 <code>OPENGUARD_MODE=full</code> 可使用全量扫描。确需上传到 GitHub Code Scanning 时，在可信作业授予 <code>security-events: write</code>，再启用 <code>upload-sarif</code>。</p>
    <div className="og-actions"><button type="button" onClick={() => void copyText(prGateWorkflow, notify)}>复制 PR 工作流</button></div>
    <pre><code>{prGateWorkflow}</code></pre>
  </details>;
}
