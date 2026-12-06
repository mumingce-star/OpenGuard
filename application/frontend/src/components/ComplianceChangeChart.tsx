import { useState } from "react";
import { ciGatePreview, complianceDistribution, type ComplianceDiff } from "../services/complianceDiff";

const colors = [
  ["new", "新增", "#974a12"], ["regressed", "恶化", "#97303b"],
  ["resolved", "缓解", "#1c674e"], ["unchanged", "未变", "#516f88"],
] as const;

export function ComplianceChangeChart({ diff }: { diff: ComplianceDiff }) {
  const [rule, setRule] = useState<keyof ReturnType<typeof ciGatePreview>>("policy");
  const counts = complianceDistribution(diff);
  const total = Object.values(counts).reduce((sum, value) => sum + value, 0);
  let left = 0;
  const selected = ciGatePreview(diff)[rule];
  return <section className="og-v32-card" aria-label="合规变化分布条">
    <h3>合规变化分布条</h3>
    {total > 0 && <svg viewBox="0 0 100 6" preserveAspectRatio="none" className="og-v32-track" aria-hidden="true">
      {colors.map(([key, , tone]) => {
        const width = counts[key] / total * 100, start = left;
        left += width;
        return <rect key={key} x={start} width={width} height={6} fill={tone} />;
      })}
    </svg>}
    <dl className="og-v32-facts">{colors.map(([key, label, tone]) => <div key={key}>
      <dt><i className="og-v32-legend-swatch" style={{ background: tone }} />{label}</dt><dd>{counts[key]}</dd>
    </div>)}</dl>
    <p>按后端各维度记录汇总，一个对象可能出现在多个维度。</p>
    <div className="og-v32-gate">
      <label className="og-field">CI --fail-on 阻断模拟<select value={rule}
        onChange={event => setRule(event.target.value as typeof rule)}>
        {Object.keys(ciGatePreview(diff)).map(key => <option key={key}>{key}</option>)}
      </select></label>
      <output className="og-v32-tag" data-tone={selected === true ? "error" : selected === null ? "unknown" : "ok"}>
        {selected === true ? "将触发阻断" : selected === null ? "不兼容总数差缺失，结果未知" : "当前差异中未命中此门禁"}
      </output>
    </div>
    <p>依据当前已加载的增量数据预览。正式 CI 以同一目标、策略和基线上实际执行的 CLI 为准。</p>
  </section>;
}
