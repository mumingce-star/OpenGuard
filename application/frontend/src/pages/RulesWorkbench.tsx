import { AiLicenseWorkbench } from "./AiLicenseWorkbench";
import { ContainerRulesWorkbench } from "./ContainerRulesWorkbench";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { SpdxSyntaxTree } from "../components/SpdxSyntaxTree";
import { Header, LoadingDots, ReadFailure } from "../components/ui";
import { useDebouncedText } from "../hooks/useDebouncedText";
import { readAccountSession } from "../services/auth";
import { compatibilityStatusLabels, type CompatibilityUsageSummary } from "../services/licenseCompatibility";
import { evaluateExpression, expressionError, expressionUsageLabels, legalDisclaimer, readRulesCatalog,
  type ExpressionEvaluation, type ObligationRule, type RuleFilters, type RulesCatalog } from "../services/rulesWorkbench";
import { ApiError } from "../services/scans";

const severityLabels = { high: "高", medium: "中", low: "低", info: "提示" } as const;
const examples = [
  ["递归括号与白名单例外", "(MIT OR Apache-2.0) AND (GPL-3.0-only WITH Classpath-exception-2.0)"],
  ["联合声明", "MIT AND (Apache-2.0 OR BSD-3-Clause)"],
  ["未知许可证反例", "MIT OR Unknown-License"],
  ["非法例外反例", "GPL-3.0-only WITH Feature-Exception"],
] as const;
const initialUsage = { commercial: false, distributed: false, modified: false, network_service: false };

function RuleEntry({ rule }: { rule: ObligationRule }) {
  return <details className="og-v32-rule-entry">
    <summary>
      <strong>{rule.title}</strong>
      <span><code>{rule.id}</code> · {rule.license_ids.join("、")}</span>
      <span className="og-v32-tag" data-tone={rule.severity === "high" ? "error" : "note"}>{severityLabels[rule.severity]}</span>
    </summary>
    <dl className="og-v32-rule-data">
      <dt>义务动作</dt><dd><code>{rule.obligation.action}</code></dd>
      <dt>触发条件</dt><dd>{rule.obligation.trigger}</dd>
      <dt>义务描述</dt><dd>{rule.obligation.description}</dd>
      <dt>建议复核</dt><dd>{rule.remediation.summary}<ol>{rule.remediation.steps.map(step => <li key={step}>{step}</li>)}</ol></dd>
    </dl>
  </details>;
}

function ExpressionWorkbench({ targets }: { targets: string[] }) {
  const [expression, setExpression] = useState("");
  const [target, setTarget] = useState("");
  const [usage, setUsage] = useState<CompatibilityUsageSummary>(initialUsage);
  const [result, setResult] = useState<ExpressionEvaluation>();
  const [error, setError] = useState("");
  const [csrfRejected, setCsrfRejected] = useState(false);
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [sessionNote, setSessionNote] = useState("");
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  function clearResult() {
    active.current?.abort();
    active.current = null;
    setBusy(false);
    setResult(undefined);
    setError("");
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (active.current || csrfRejected || !expression.trim()) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setResult(undefined);
    setError("");
    setSessionNote("");
    try {
      const next = await evaluateExpression({ expression, target_license: target || null, usage }, controller.signal);
      if (!controller.signal.aborted) setResult(next);
    } catch (failure) {
      if (controller.signal.aborted) return;
      setCsrfRejected(failure instanceof ApiError && failure.code === "auth_csrf_rejected");
      setError(expressionError(failure));
    } finally {
      if (active.current === controller) {
        active.current = null;
        setBusy(false);
      }
    }
  }
  async function refreshSession() {
    setRefreshing(true);
    try {
      const session = await readAccountSession();
      setCsrfRejected(!session.user);
      setError(session.user ? "" : "请重新登录后再试算。");
      if (session.user) setSessionNote("会话已刷新。请核对输入后重新点按试算。");
    } catch (failure) {
      setError(expressionError(failure));
    } finally {
      setRefreshing(false);
    }
  }

  return <section className="og-v32-card" aria-labelledby="spdx-workbench-title">
    <h2 id="spdx-workbench-title">SPDX 表达式试算</h2>
    <form onSubmit={event => void submit(event)}>
      <label className="og-field">SPDX 表达式<textarea value={expression} rows={3}
        maxLength={1000} placeholder="例如 MIT OR Apache-2.0"
        onChange={event => { clearResult(); setExpression(event.target.value); }} /></label>
      <div className="og-actions og-v32-examples" aria-label="试算示例">{examples.map(([label, value]) =>
        <button type="button" key={label} onClick={() => { clearResult(); setExpression(value); }}>{label}</button>)}</div>
      <label className="og-field">试算目标许可证<select value={target} onChange={event => { clearResult(); setTarget(event.target.value); }}>
        <option value="">未指定目标</option>{targets.map(id => <option key={id}>{id}</option>)}
      </select></label>
      <fieldset className="og-v32-usage"><legend>本次试算用途</legend>
        {Object.keys(expressionUsageLabels).map(raw => {
          const key = raw as keyof CompatibilityUsageSummary;
          return <label key={key}><input type="checkbox" checked={usage[key]} onChange={event => {
            clearResult(); setUsage(previous => ({ ...previous, [key]: event.target.checked }));
          }} />{expressionUsageLabels[key]}</label>;
        })}
      </fieldset>
      <button type="submit" disabled={busy || csrfRejected || !expression.trim()}>提交 SPDX 试算</button>
    </form>
    {busy && <LoadingDots label="正在读取后端试算结果…" />}
    {error && <p role="alert" className="og-v32-note">{error}</p>}
    {csrfRejected && <button type="button" disabled={refreshing} onClick={() => void refreshSession()}>刷新会话</button>}
    {sessionNote && <p role="status">{sessionNote}</p>}
    {result && <section className="og-v32-spdx-result" aria-label="试算结果">
      <h3>试算结果</h3>
      <p className="og-v32-legal">{result.disclaimer}</p>
      <p><strong className="og-v32-tag" data-tone={result.compatibility.status === "INCOMPATIBLE" ? "error" : "unknown"}>
        {compatibilityStatusLabels[result.compatibility.status]} · {result.compatibility.status}
      </strong> · <code>{result.compatibility.rule_id}</code></p>
      <p>{result.compatibility.rationale}</p>
      <p>目标 <code>{result.target_license ?? "未指定"}</code> · 采用分支 <code>{result.compatibility.chosen_branch ?? "未返回"}</code></p>
      {result.normalized_expression && <p>规范表达式 <code>{result.normalized_expression}</code></p>}
      {result.unknown_tokens.length > 0 && <p className="og-v32-note">未知标识：{result.unknown_tokens.join("、")}。保留 UNKNOWN。</p>}
      {result.disallowed_exceptions.length > 0 && <p className="og-v32-note">WITH 不在白名单：{result.disallowed_exceptions.join("、")}。保留 UNKNOWN。</p>}
      {result.compatibility.obligations.length > 0 && <ul>{result.compatibility.obligations.map(item => <li key={item}>{item}</li>)}</ul>}
      {result.ast && <SpdxSyntaxTree ast={result.ast} />}
      <h3>命中义务规则（{result.matched_rules.length}）</h3>
      {result.matched_rules.map(rule => <RuleEntry key={rule.id} rule={rule} />)}
    </section>}
  </section>;
}

function SoftwareRulesWorkbench() {
  const [q, setQuery] = useState("");
  const [severity, setSeverity] = useState<RuleFilters["severity"]>();
  const [action, setAction] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [catalog, setCatalog] = useState<RulesCatalog>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const settled = useDebouncedText(q);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    void readRulesCatalog({ q: settled, severity, action }, controller.signal).then(
      value => { if (!controller.signal.aborted) { setCatalog(value); setLoading(false); } },
      failure => {
        if (controller.signal.aborted) return;
        setError(failure instanceof Error ? failure.message : "规则目录读取失败。");
        setLoading(false);
      },
    );
    return () => controller.abort();
  }, [settled, severity, action, attempt]);

  return <>
    <p className="og-v32-legal">{legalDisclaimer}</p>
    <div className="og-v32-tools-layout">
      <section className="og-v32-card" aria-labelledby="rules-catalog-title">
        <h2 id="rules-catalog-title">义务规则目录{catalog && " · " + catalog.total_rules + " 条"}</h2>
        {catalog && <p>规则库 <code>{catalog.ruleset_version}</code></p>}
        <div className="og-v32-fields">
          <label className="og-field">搜索规则<input type="search" value={q} maxLength={100} onChange={e => setQuery(e.target.value)} /></label>
          <label className="og-field">规则严重度<select value={severity ?? ""} onChange={e => setSeverity((e.target.value || undefined) as RuleFilters["severity"])}>
            <option value="">全部严重度</option>
            {Object.entries(severityLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select></label>
          <label className="og-field">义务动作筛选<select value={action} onChange={e => setAction(e.target.value)}>
            <option value="">全部动作</option>{Object.keys(catalog?.action_counts ?? {}).sort().map(id => <option key={id}>{id}</option>)}
          </select></label>
        </div>
        {catalog && <details className="og-v32-note"><summary>{catalog.supported_spdx_count} 个规范 SPDX 与 {catalog.allowed_with_exceptions.length} 个 WITH 例外</summary>
          <p>{catalog.supported_targets.filter(item => item !== "PROPRIETARY").join("、")}</p>
          <p>{catalog.allowed_with_exceptions.join("、")}</p>
        </details>}
        {error ? <ReadFailure title="规则目录读取失败" error={error} retry={() => setAttempt(value => value + 1)} />
          : loading || settled !== q ? <LoadingDots label="正在读取规则目录…" />
            : catalog && <><p role="status">匹配 {catalog.filtered_total} / {catalog.total_rules} 条规则。</p>
              {catalog.rules.map(rule => <RuleEntry key={rule.id} rule={rule} />)}
              {!catalog.rules.length && <p>当前筛选无匹配规则。</p>}
            </>}
      </section>
      <ExpressionWorkbench targets={catalog?.supported_targets ?? []} />
    </div>
  </>;
}

export function RulesWorkbench() {
  const [tab, setTab] = useState<"software" | "ai" | "container">("software");
  return <div className="og-v32-workbench">
    <Header title="规则与 SPDX" description="查阅软件义务规则、AI 许可条款与容器基础镜像规则，并试算当前用途。" />
    <nav className="og-tabs" aria-label="许可规则目录">
      <button type="button" aria-pressed={tab === "software"} onClick={() => setTab("software")}>软件规则与 SPDX</button>
      <button type="button" aria-pressed={tab === "ai"} onClick={() => setTab("ai")}>AI 模型与数据集许可</button>
      <button type="button" aria-pressed={tab === "container"} onClick={() => setTab("container")}>容器基础镜像与系统包规则</button>
    </nav>
    {tab === "ai" ? <AiLicenseWorkbench /> : tab === "container" ? <ContainerRulesWorkbench /> : <SoftwareRulesWorkbench />}
  </div>;
}
