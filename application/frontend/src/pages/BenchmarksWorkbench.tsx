import { useEffect, useState } from "react";
import { Header, LoadingDots, ReadFailure } from "../components/ui";
import { HorizontalBars } from "../components/WorkbenchCharts";
import { useDebouncedText } from "../hooks/useDebouncedText";
import { ablationSafety, benchEcosystems, readBenchmarks, type BenchEcosystem, type BenchmarkOverview } from "../services/benchmarksWorkbench";

function CapabilityCards({ engine }: { engine: BenchmarkOverview["engine_capabilities"] }) {
  const capabilities = [
    ["生态解析", engine.ecosystems.join("、")],
    ["SPDX 表达式", engine.recursive_spdx ? "递归 AND / OR / WITH" : "未记录递归支持"],
    ["义务规则", String(engine.obligation_rules) + " 条"],
    ["Monorepo 边界", engine.monorepo.max_depth + " 层 · " + engine.monorepo.max_roots + " 根"],
    ["SARIF " + engine.sarif.version, engine.sarif.baselineState.join(" / ")],
    ["SBOM 规范", "CycloneDX " + engine.sbom.cyclonedx + " / SPDX " + engine.sbom.spdx],
    ["固定归档", "Report V2 " + engine.report_v2],
    ["受控本地 AI", engine.local_controlled_ai],
  ];
  return <section className="og-v32-card">
    <h2>引擎能力</h2>
    <dl className="og-v32-capabilities">{capabilities.map(([label, value]) =>
      <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
  </section>;
}

function AblationChart({ values }: { values: BenchmarkOverview["verified_evidence"]["ablation_v4"] }) {
  const rows = Object.entries(values.arms);
  const ms = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 3 });
  const initial = values.eligibility["v2.9"], latest = values.eligibility["v2.10"];
  return <section className="og-v32-card">
    <h2>{values.task} 三臂消融</h2>
    <p>{values.model} · Ollama {values.model_runtime_version} · {values.sample_split} 分割样本</p>
    <p>来源提交 <code>{values.source_commit}</code></p>
    <h3>可评分结果</h3>
    <HorizontalBars points={rows.map(([label, arm]) => ({
      label, value: arm.scored, display: arm.scored + "/" + arm.cases,
    }))} maximum={Math.max(...rows.map(([, arm]) => arm.cases))} label="三臂可评分结果" />
    <ul className="og-v32-list">{rows.map(([label, arm]) => <li key={label}>
      <strong>{label}</strong> · {ablationSafety(arm)} · 模型调用 {arm.live_ollama_calls}
      {arm.first_pass_accepted !== undefined && <span> · 首轮采纳 {arm.first_pass_accepted}/{arm.cases}</span>}
    </li>)}</ul>
    <h3>延迟 P50 / P95</h3>
    <HorizontalBars label="三臂毫秒延迟对照" points={rows.flatMap(([label, arm]) => [
      { label: label + " P50", value: arm.p50_ms, display: ms.format(arm.p50_ms) + " ms" },
      { label: label + " P95", value: arm.p95_ms, display: ms.format(arm.p95_ms) + " ms", tone: "#516f88" },
    ])} />
    <p>五生态样本适用率 {initial.eligible}/{initial.total} → {latest.eligible}/{latest.total}。</p>
  </section>;
}

function EvidenceComparisons({ evidence }: { evidence: BenchmarkOverview["verified_evidence"] }) {
  return <>
    <section className="og-v32-card">
      <h2>版本对照实证</h2>
      <ul className="og-v32-list">{evidence.bench_v2.measurements.map(row =>
        <li key={row.task}>
          <strong>{row.task}</strong> · v{row.version_line} · 主考卷 {row.main_cases.passed}/{row.main_cases.total}
          {" · "}断言 {row.assertions.passed}/{row.assertions.total}
          <p>来源提交 <code>{row.source_commit}</code></p>
          {row.proof_control && <p><code>{row.proof_control.case_id}</code>：有已核验证明时 HTTP {row.proof_control.with_verified_zero_candidates_http}，
            冻结预期 {row.proof_control.frozen_expected_http}。移除证明后 HTTP {row.proof_control.proof_removed_http}，对照 {row.proof_control.verdict}。</p>}
        </li>)}</ul>
    </section>
    <section className="og-v32-card">
      <h2>Chrome 封存实测来源</h2>
      <ul className="og-v32-list">{evidence.browser_e2e.map(row =>
        <li key={row.task}>
          <strong>{row.task}</strong> · Chrome {row.browser_version ?? row.browser_user_agent_version}
          <p>页面非回环 {row.page_external_requests} · 外部 TCP {row.external_tcp} · 回环 TCP {row.loopback_tcp_records}</p>
          {row.mobile_width_px !== undefined && <p>移动视口 {row.mobile_width_px}px · {row.mobile_menu_clipping ? "记录有裁切" : "菜单无裁切"}
            {row.pdf_pages !== undefined && " · " + row.pdf_pages + " 页 PDF"}</p>}
          <p>来源提交 <code>{row.source_commit}</code></p>
        </li>)}</ul>
    </section>
  </>;
}

export function BenchmarksWorkbench() {
  const [ecosystem, setEcosystem] = useState<BenchEcosystem | "">("");
  const [q, setQuery] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [value, setValue] = useState<BenchmarkOverview>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const settled = useDebouncedText(q);
  useEffect(() => {
    const controller = new AbortController();
    setBusy(true);
    setError("");
    void readBenchmarks(ecosystem, settled, controller.signal).then(
      result => { if (!controller.signal.aborted) { setValue(result); setBusy(false); } },
      failure => {
        if (controller.signal.aborted) return;
        setError(failure instanceof Error ? failure.message : "基准实证读取失败。");
        setBusy(false);
      },
    );
    return () => controller.abort();
  }, [ecosystem, settled, attempt]);

  const corpus = value?.bench_v2;
  const evidence = value?.verified_evidence;
  return <div className="og-v32-workbench">
    <Header title="基准实证" description="查阅考卷、历史消融和浏览器验收的封存数据。" />
    <div className="og-v32-note"><strong>只读封存离线实证快照 · 非在线重跑</strong>
      {evidence && <p>快照协议 <code>{evidence.schema_version}</code></p>}</div>
    {value && evidence && corpus && <>
      <CapabilityCards engine={value.engine_capabilities} />
      <div className="og-v32-two">
        <section className="og-v32-card">
          <h2>Bench-v2 {corpus.total_cases} 例考卷分布</h2>
          <p>{corpus.title} · <code>{corpus.benchmark_id}</code></p>
          <p>Manifest SHA-256 <code>{corpus.manifest_sha256}</code></p>
          <HorizontalBars label="生态分布" points={benchEcosystems.map(label => ({ label, value: corpus.ecosystem_counts[label] }))} />
          <h3>冻结分割</h3>
          <HorizontalBars label="固定的开发与保留分割" maximum={corpus.total_cases}
            points={Object.entries(corpus.split_counts).map(([label, value]) => ({ label, value }))} />
        </section>
        <AblationChart values={evidence.ablation_v4} />
      </div>
      <div className="og-v32-two"><EvidenceComparisons evidence={evidence} /></div>
    </>}
    <section className="og-v32-card">
      <h2>考卷与断言标签</h2>
      <div className="og-v32-fields">
        <label className="og-field">搜索考卷<input type="search" value={q} maxLength={100} onChange={e => setQuery(e.target.value)} /></label>
        <label className="og-field">考卷生态<select value={ecosystem} onChange={e => setEcosystem(e.target.value as BenchEcosystem | "")}>
          <option value="">全部生态</option>{benchEcosystems.map(eco => <option key={eco}>{eco}</option>)}
        </select></label>
      </div>
      {error ? <ReadFailure title="考卷读取失败" error={error} retry={() => setAttempt(value => value + 1)} />
        : busy || q !== settled ? <LoadingDots label="正在读取封存考卷…" /> : corpus && <>
          <p role="status">匹配 {corpus.filtered_total} / {corpus.total_cases} 例。</p>
          <ol className="og-v32-list">{corpus.cases.map(item => <li key={item.case_id}>
            <details><summary><code>{item.case_id}</code> · {item.ecosystem} · {item.split} · {item.assertion_count} 条断言</summary>
              <p>项目族 <code>{item.family_id}</code></p><p>{item.assertion_tags.join("、") || "未记录标签"}</p>
            </details>
          </li>)}</ol>
          {!corpus.cases.length && <p>当前筛选无匹配考卷。</p>}
        </>}
    </section>
    {evidence && <section className="og-v32-card"><h2>实证限制</h2>
      <ul>{evidence.limitations.map(text => <li key={text}>{text}</li>)}</ul></section>}
  </div>;
}
