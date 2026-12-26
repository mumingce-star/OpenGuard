import { copyText, useNotice } from "./ui";

export const offlineExamples = [
  {
    title: "核对分发材料",
    detail: "离线检查九份材料。严格模式还会拦截阻断风险和缺少上游原文的归档。",
    command: "python3.12 -B openguard.py verify-bundle materials.zip --strict --format json",
  },
  {
    title: "比较两个本地提交",
    detail: "确保两份提交都在本地。可将 review.md 的摘要贴入 PR，完整报告保存在 changes.json。",
    command: "python3.12 -B openguard.py diff-gate ./my-project --base HEAD~1 --head HEAD --usage distributed --fail-on blocked,conflict,incompatible,policy --format json --output changes.json --pr-comment review.md",
  },
  {
    title: "导出整改工单",
    detail: "waivers.json 来自豁免导出。按需调整到期窗口或改用 .md 和 .json。",
    command: "python3.12 -B openguard.py portfolio ./my-project --waivers waivers.json --expiring-within 30 --export-tasks tasks.csv",
  },
] as const;

export function ChangeGateCommands() {
  const notify = useNotice();
  return <>{offlineExamples.map(example =>
    <div key={example.title} className="og-offline-example">
      <h3>{example.title}</h3>
      <p>{example.detail}</p>
      <button type="button" onClick={() => void copyText(example.command, notify)}>复制{example.title}命令</button>
      <pre><code>{example.command}</code></pre>
    </div>)}</>;
}
