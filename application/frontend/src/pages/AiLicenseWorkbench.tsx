import { useEffect, useRef, useState, type FormEvent } from "react";
import { accountLoginUrl, AccountError } from "../services/auth";
import { aiComplianceError, aiUsageFields, needsAiSessionRefresh, readAiLicenseCatalog,
  refreshAiLicenseSession, resolveAiLicense, type AiLicenseCatalog, type AiLicenseResolution, type AiUsage } from "../services/aiCompliance";
import { ApiError } from "../services/scans";
import { foldedWorkbenchText } from "../services/workbenchQuery";
import { AiChecklist, AiClauseRows, AiReference, AiRiskBadge, AiSearchField, AiTags, aiTagName, aiUsageNames } from "../components/AiComplianceDetails";
import { LoadingDots, ReadFailure } from "../components/ui";

const examples = ["llama2", "llama3.2", "cc-by-nc-4.0", "CC-BY-ND-4.0", "llama3"];
const usageChoices = [[null, "待定"], [true, "是"], [false, "否"]] as const;
const emptyUsage: AiUsage = { commercial: null, training: null, distributed: null, redistributed_assets: null };
const llamaVersions = ["Llama-2-Community", "Llama-3.1-Community", "Llama-3.2-Community", "Llama-3.3-Community"];
const loginRequired = (value: unknown) => (value instanceof ApiError || value instanceof AccountError) && value.status === 401;
const usageLabel = (value: boolean | null) => value === true ? "是" : value === false ? "否" : "待定";

function AiLicenseDirectory({ catalog }: { catalog: AiLicenseCatalog }) {
  const [q, setQuery] = useState("");
  const [tag, setTag] = useState("");
  const needle = foldedWorkbenchText(q.trim());
  const tags = [...new Set(catalog.rules.flatMap(item => item.risk_tags))].sort();
  const visible = catalog.rules.filter(item => (!tag || item.risk_tags.includes(tag))
    && (!needle || [item.id, ...item.aliases, ...item.risk_tags].some(value => foldedWorkbenchText(value).includes(needle))));
  const compared = llamaVersions.flatMap(id => catalog.rules.filter(rule => rule.id === id));
  return <>
    <p>规则版本 <code>{catalog.ruleset_version}</code> · {catalog.total_rules} 项</p>
    <details className="og-v34-disclosure"><summary>查看规则目录摘要</summary>
      <p>规则 SHA-256 <code>{catalog.rules_sha256}</code></p>
      <p>文件 SHA-256 <code>{catalog.file_sha256}</code></p>
    </details>
    <p className="og-v34-action">{catalog.disclaimer}</p>
    {compared.length > 0 && <details className="og-v34-disclosure">
      <summary>对照 Llama 2、3.1、3.2、3.3 条款</summary>
      <ul className="og-v34-rules">{compared.map(item => <li key={item.id} className="og-v34-rule">
        <strong>{item.id}</strong>
        <p>{item.clauses.derivative_and_retraining.note}</p>
        <p>{item.clauses.attribution_prefix_required.note}</p>
        <p>{item.clauses.use_restrictions_rail_aup.note}</p>
      </li>)}</ul>
    </details>}
    <div className="og-v34-filters og-v34-catalog-filters">
      <AiSearchField label="搜索 AI 许可" value={q} placeholder="许可标识或别名" onChange={event => setQuery(event.target.value)} />
      <label className="og-field">规则风险标签<select value={tag} onChange={event => setTag(event.target.value)}>
        <option value="">全部标签</option>
        {tags.map(value => <option value={value} key={value}>{aiTagName(value)}</option>)}
      </select></label>
    </div>
    <p role="status">匹配 {visible.length} / {catalog.total_rules} 项</p>
    <ul className="og-v34-rules">{visible.map(item => <li className="og-v34-rule" key={item.id} data-ai-rule={item.id}>
      <details>
        <summary><strong>{item.id}</strong>{item.risk_tags.length > 0 && <small> · {item.risk_tags.map(value => aiTagName(value)).join("、")}</small>}</summary>
        <p>别名 {item.aliases.length ? item.aliases.join("、") : "未登记"}</p>
        <AiTags values={item.risk_tags} />
        <AiReference source={item.reference} />
        <AiClauseRows clauses={item.clauses} />
      </details>
    </li>)}</ul>
    {!visible.length && <p>当前筛选无匹配许可。请调整关键词或标签。</p>}
  </>;
}

function AiLicenseCalculator() {
  const [license, setLicense] = useState("");
  const [usage, setUsage] = useState<AiUsage>(emptyUsage);
  const [result, setResult] = useState<AiLicenseResolution>();
  const [failure, setFailure] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [refreshRequired, setRefreshRequired] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [sessionNote, setSessionNote] = useState("");
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  function changed() {
    pending.current?.abort();
    pending.current = null;
    setBusy(false);
    setResult(undefined);
    setFailure(undefined);
    setSessionNote("");
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (pending.current || refreshRequired || !license.trim()) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setResult(undefined);
    setSessionNote("");
    setFailure(undefined);
    try {
      const checked = await resolveAiLicense(license, usage, controller.signal);
      if (!controller.signal.aborted) setResult(checked);
    } catch (error) {
      if (controller.signal.aborted) return;
      setRefreshRequired(needsAiSessionRefresh(error));
      setFailure(error);
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        setBusy(false);
      }
    }
  }

  async function refreshSession() {
    if (refreshing) return;
    setRefreshing(true);
    try {
      const signedIn = await refreshAiLicenseSession();
      setRefreshRequired(!signedIn);
      setFailure(signedIn ? undefined : new AccountError(401, "session_required", "请先登录工作台。"));
      setSessionNote(signedIn ? "会话已刷新。请核对输入，再提交试算。" : "");
    } catch (error) {
      setFailure(error);
    } finally {
      setRefreshing(false);
    }
  }

  return <section className="og-v34-section" data-ai-calculator aria-label="AI 许可用途试算">
    <h2>AI 许可用途试算</h2>
    <form onSubmit={event => void submit(event)}>
      <label className="og-field">AI 许可标识<input required value={license} maxLength={350}
        placeholder="例如 llama3.2" onChange={event => { changed(); setLicense(event.target.value); }} /></label>
      <div className="og-actions" aria-label="AI 试算示例">
        {examples.map(value => <button key={value} type="button" onClick={() => { changed(); setLicense(value); }}>{value}</button>)}
      </div>
      <div className="og-v34-tristate-grid">
        {aiUsageFields.map(field => <fieldset className="og-v34-tristate" key={field}>
          <legend>{aiUsageNames[field]}</legend>
          <div>{usageChoices.map(([value, label]) => <label key={label}>
            <input type="radio" name={"ai-usage-" + field} value={String(value)} checked={usage[field] === value}
              onChange={() => { changed(); setUsage(previous => ({ ...previous, [field]: value })); }} />{label}
          </label>)}</div>
        </fieldset>)}
      </div>
      <button type="submit" disabled={busy || refreshRequired || !license.trim()}>提交 AI 试算</button>
    </form>
    {busy && <LoadingDots label="正在读取试算结果…" />}
    {failure !== undefined && <p role="alert" className="og-v34-action">{aiComplianceError(failure)}</p>}
    {loginRequired(failure) && <a href={accountLoginUrl("/app/rules?mode=api")}>登录后试算</a>}
    {refreshRequired && !loginRequired(failure) && <button type="button" disabled={refreshing} onClick={() => void refreshSession()}>刷新会话</button>}
    {sessionNote && <p role="status">{sessionNote}</p>}
    {result && <section className="og-v34-resolution" aria-label="AI 试算结果" data-ai-resolution>
      <h3>试算结果</h3>
      <p><code data-ai-resolved-license>{result.resolved_license}</code> <AiRiskBadge risk={result.risk_level} /></p>
      <AiTags values={result.risk_tags} />
      <dl className="og-v34-facts">{aiUsageFields.map(field => <div key={field} data-ai-usage={field}>
        <dt>{aiUsageNames[field]}</dt><dd>{usageLabel(result.usage[field])}</dd>
      </div>)}</dl>
      <h4>建议核查</h4>
      <AiChecklist items={result.checklist} />
      {result.rules_matched && <><AiReference source={result.rules_matched.reference} /><AiClauseRows clauses={result.rules_matched} /></>}
      <p className="og-v34-action">{result.disclaimer}</p>
    </section>}
  </section>;
}

export function AiLicenseWorkbench() {
  const [attempt, setAttempt] = useState(0);
  const [catalog, setCatalog] = useState<AiLicenseCatalog>();
  const [failure, setFailure] = useState<unknown>();
  useEffect(() => {
    const controller = new AbortController();
    void readAiLicenseCatalog(controller.signal).then(value => {
      if (!controller.signal.aborted) setCatalog(value);
    }, error => { if (!controller.signal.aborted) setFailure(error); });
    return () => controller.abort();
  }, [attempt]);
  return <div className="og-v34-shell og-v34-license-layout" aria-label="AI 模型与数据集许可">
    <section className="og-v34-section" data-ai-catalog>
      <h2>AI 模型与数据集许可目录</h2>
      {failure !== undefined ? <>
        <ReadFailure title="AI 许可目录读取失败" error={aiComplianceError(failure)} retry={() => {
          setFailure(undefined);
          setAttempt(value => value + 1);
        }} />
        {loginRequired(failure) && <a href={accountLoginUrl("/app/rules?mode=api")}>登录后查看</a>}
      </> : catalog ? <AiLicenseDirectory catalog={catalog} /> : <LoadingDots label="正在读取 AI 许可目录…" />}
    </section>
    <AiLicenseCalculator />
  </div>;
}
