import { useEffect, useRef, useState, type FormEvent } from "react";
import { aiComplianceError, aiPolicyTags, readAiLicenseCatalog, type AiLicenseCatalog } from "../services/aiCompliance";
import { aiTagNames } from "./AiComplianceDetails";
import { defaultTargets, ecosystems } from "../services/licenseCompatibility";
import { buildPolicyJson, policyActions, policySpdx, policyUsageNames,
  type AiPolicyRuleInput, type ContainerPolicyRuleInput, type LicenseRuleInput, type PackageRuleInput,
  type PolicyDraft, type SourceHeaderPolicyRuleInput } from "../services/policyBuilder";
import { containerBaseFamilies, containerRiskPolicyTags, sourceHeaderPolicyTags } from "../services/sourceContainerCompliance";

const sourceHeaderTagLabels: Record<typeof sourceHeaderPolicyTags[number], string> = {
  source_header_conflict: "文件内声明冲突",
  source_header_root_conflict: "与项目根许可冲突",
  source_header_unknown: "未知 SPDX 声明",
  source_header_missing: "缺失 SPDX 文件头",
};
const containerPolicyTagLabels: Record<typeof containerRiskPolicyTags[number], string> = {
  unpinned_image: "未固定 @sha256 摘要",
  dynamic_source_gap: "动态来源缺口",
  redistribution_notice: "再分发提醒",
  unknown_base_image: "未知基础镜像家族",
};

const initialDraft: PolicyDraft = { id: "", name: "", version: "1", description: "", targetLicense: "", rules: [], overrides: [] };
type EditorRule = LicenseRuleInput | PackageRuleInput;

function RuleRow<T extends EditorRule>({ rule, change, remove, title, children }: {
  rule: T; change: (next: T) => void; remove: () => void; title: string; children: React.ReactNode;
}) {
  return <fieldset className="og-v32-rule-row">
    <legend>{title}</legend>
    <div className="og-v32-fields">
      <label className="og-field">规则标识<input value={rule.id} maxLength={80} onChange={e => change({ ...rule, id: e.target.value })} /></label>
      <label className="og-field">规则动作<select value={rule.action} onChange={e => change({ ...rule, action: e.target.value as T["action"] })}>
        {Object.entries(policyActions).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
      </select></label>
      {children}
    </div>
    <fieldset className="og-v32-usage"><legend>只匹配勾选的用途</legend>
      {Object.keys(policyUsageNames).map(raw => {
        const key = raw as keyof typeof policyUsageNames;
        return <label key={key}><input type="checkbox" checked={rule.usage[key] === true} onChange={event => {
          const usage = { ...rule.usage };
          if (event.target.checked) usage[key] = true;
          else delete usage[key];
          change({ ...rule, usage });
        }} />{policyUsageNames[key]}</label>;
      })}
    </fieldset>
    <label className="og-field">依据说明<textarea rows={2} value={rule.rationale} maxLength={500}
      onChange={e => change({ ...rule, rationale: e.target.value })} /></label>
    <button type="button" onClick={remove}>删除{title}</button>
  </fieldset>;
}

function AiPolicyRow({ rule, index, licenses, change, remove }: {
  rule: AiPolicyRuleInput; index: number; licenses: string[]; change: (value: AiPolicyRuleInput) => void; remove: () => void;
}) {
  return <fieldset className="og-v32-rule-row og-v34-policy-data">
    <legend>AI 资产规则 {index + 1}</legend>
    <div className="og-v32-fields">
      <label className="og-field">AI 规则标识<input value={rule.id} maxLength={80}
        onChange={event => change({ ...rule, id: event.target.value })} /></label>
      <label className="og-field">AI 规则动作<select value={rule.action}
        onChange={event => change({ ...rule, action: event.target.value as AiPolicyRuleInput["action"] })}>
        {Object.entries(policyActions).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
      </select></label>
      <label className="og-field">规范 AI 许可<select multiple size={5} value={rule.licenseIds} disabled={!licenses.length}
        onChange={event => change({ ...rule, licenseIds: Array.from(event.target.selectedOptions, option => option.value) })}>
        {licenses.map(id => <option key={id}>{id}</option>)}
      </select></label>
    </div>
    <fieldset className="og-v32-usage"><legend>匹配 AI 风险标签</legend>
      <div className="og-v34-policy-options">{aiPolicyTags.map(tag => <label key={tag}>
        <input type="checkbox" checked={rule.riskTags.includes(tag)} onChange={event => change({
          ...rule, riskTags: event.target.checked ? [...rule.riskTags, tag] : rule.riskTags.filter(item => item !== tag),
        })} />{aiTagNames[tag]}
      </label>)}</div>
    </fieldset>
    <label className="og-field">AI 规则依据<textarea rows={2} value={rule.rationale} maxLength={500}
      onChange={event => change({ ...rule, rationale: event.target.value })} /></label>
    <button type="button" onClick={remove}>删除 AI 资产规则 {index + 1}</button>
  </fieldset>;
}

function SourceHeaderPolicyRow({ rule, index, change, remove }: {
  rule: SourceHeaderPolicyRuleInput; index: number; change: (value: SourceHeaderPolicyRuleInput) => void; remove: () => void;
}) {
  return <fieldset className="og-v32-rule-row og-v34-policy-data">
    <legend>源码文件头规则 {index + 1}</legend>
    <div className="og-v32-fields">
      <label className="og-field">源码头规则标识<input value={rule.id} maxLength={80}
        onChange={event => change({ ...rule, id: event.target.value })} /></label>
      <label className="og-field">源码头规则动作<select value={rule.action}
        onChange={event => change({ ...rule, action: event.target.value as SourceHeaderPolicyRuleInput["action"] })}>
        {Object.entries(policyActions).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
      </select></label>
      <label className="og-field">规范 SPDX 许可<select multiple size={5} value={rule.licenses}
        onChange={event => change({ ...rule, licenses: Array.from(event.target.selectedOptions, option => option.value) })}>
        {policySpdx.map(id => <option key={id}>{id}</option>)}
      </select></label>
    </div>
    <fieldset className="og-v32-usage"><legend>匹配源码头状态标签</legend>
      <div className="og-v34-policy-options">{sourceHeaderPolicyTags.map(tag => <label key={tag}>
        <input type="checkbox" checked={rule.tags.includes(tag)} onChange={event => change({
          ...rule, tags: event.target.checked ? [...rule.tags, tag] : rule.tags.filter(item => item !== tag),
        })} />{sourceHeaderTagLabels[tag]}
      </label>)}</div>
    </fieldset>
    <label className="og-field">源码头规则依据<textarea rows={2} value={rule.rationale} maxLength={500}
      onChange={event => change({ ...rule, rationale: event.target.value })} /></label>
    <button type="button" onClick={remove}>删除源码文件头规则 {index + 1}</button>
  </fieldset>;
}

function ContainerPolicyRow({ rule, index, change, remove }: {
  rule: ContainerPolicyRuleInput; index: number; change: (value: ContainerPolicyRuleInput) => void; remove: () => void;
}) {
  const [patternInput, setPatternInput] = useState(rule.imagePatterns.join(", "));
  return <fieldset className="og-v32-rule-row og-v34-policy-data">
    <legend>容器合规规则 {index + 1}</legend>
    <div className="og-v32-fields">
      <label className="og-field">容器规则标识<input value={rule.id} maxLength={80}
        onChange={event => change({ ...rule, id: event.target.value })} /></label>
      <label className="og-field">容器规则动作<select value={rule.action}
        onChange={event => change({ ...rule, action: event.target.value as ContainerPolicyRuleInput["action"] })}>
        {Object.entries(policyActions).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
      </select></label>
      <label className="og-field">基础镜像家族<select multiple size={5} value={rule.baseFamilies}
        onChange={event => change({ ...rule, baseFamilies: Array.from(event.target.selectedOptions, option => option.value) })}>
        {containerBaseFamilies.map(id => <option key={id}>{id}</option>)}
      </select></label>
    </div>
    <label className="og-field">镜像通配符（逗号分隔，如 *:latest, ubuntu:*）<input value={patternInput} maxLength={400}
      onChange={event => {
        const next = event.target.value;
        setPatternInput(next);
        change({ ...rule, imagePatterns: next.split(",").map(item => item.trim()).filter(Boolean) });
      }} /></label>
    <fieldset className="og-v32-usage"><legend>匹配容器风险标签</legend>
      <div className="og-v34-policy-options">{containerRiskPolicyTags.map(tag => <label key={tag}>
        <input type="checkbox" checked={rule.riskTags.includes(tag)} onChange={event => change({
          ...rule, riskTags: event.target.checked ? [...rule.riskTags, tag] : rule.riskTags.filter(item => item !== tag),
        })} />{containerPolicyTagLabels[tag]}
      </label>)}</div>
    </fieldset>
    <label className="og-field">容器规则依据<textarea rows={2} value={rule.rationale} maxLength={500}
      onChange={event => change({ ...rule, rationale: event.target.value })} /></label>
    <button type="button" onClick={remove}>删除容器合规规则 {index + 1}</button>
  </fieldset>;
}

export function PolicyRuleEditor({ busy, canSave, save }: { busy: boolean; canSave: boolean; save: (source: string) => void }) {
  const [draft, setDraft] = useState(initialDraft);
  const [advanced, setAdvanced] = useState(false);
  const [raw, setRaw] = useState("");
  const nextKey = useRef(1);
  const [catalog, setCatalog] = useState<AiLicenseCatalog>();
  const [catalogAttempt, setCatalogAttempt] = useState(0);
  const [catalogError, setCatalogError] = useState("");
  const aiRows = draft.aiRules ?? [];
  const headerRows = draft.sourceHeaderRules ?? [];
  const containerRows = draft.containerRules ?? [];
  const needsCatalog = !advanced && aiRows.length > 0 && !catalog;
  useEffect(() => {
    if (!needsCatalog) return;
    const controller = new AbortController();
    void readAiLicenseCatalog(controller.signal).then(value => {
      if (!controller.signal.aborted) setCatalog(value);
    }, failure => {
      if (!controller.signal.aborted) setCatalogError(aiComplianceError(failure));
    });
    return () => controller.abort();
  }, [needsCatalog, catalogAttempt]);
  let preview = "", error = "";
  try { preview = buildPolicyJson(draft); }
  catch (failure) { error = failure instanceof Error ? failure.message : "请核对策略表单。"; }
  const document = advanced ? raw : preview;
  function changeField<K extends keyof PolicyDraft>(name: K, value: PolicyDraft[K]) {
    setDraft(previous => ({ ...previous, [name]: value }));
  }
  function addRow(kind: "rules" | "overrides") {
    const key = nextKey.current++;
    const shared = { key, id: (kind === "rules" ? "rule-" : "override-") + key, action: "review_required" as const, usage: {}, rationale: "" };
    if (kind === "rules") changeField("rules", [...draft.rules, { ...shared, licenses: [] }]);
    else changeField("overrides", [...draft.overrides, { ...shared, ecosystem: "npm", name: "", version: "" }]);
  }
  function addAiRule() {
    const key = nextKey.current++;
    changeField("aiRules", [...aiRows, { key, id: "ai-rule-" + key, action: "review_required",
      rationale: "", licenseIds: [], riskTags: [] }]);
  }
  function addSourceHeaderRule() {
    const key = nextKey.current++;
    changeField("sourceHeaderRules", [...headerRows, { key, id: "header-rule-" + key, action: "review_required",
      rationale: "", tags: [], licenses: [] }]);
  }
  function addContainerRule() {
    const key = nextKey.current++;
    changeField("containerRules", [...containerRows, { key, id: "container-rule-" + key, action: "review_required",
      rationale: "", baseFamilies: [], imagePatterns: [], riskTags: [] }]);
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    if (canSave && !busy && document.trim()) save(document);
  }
  return <form onSubmit={submit} className="og-policy-form og-v32-policy-editor">
    <div className="og-actions">
      <button type="button" aria-pressed={!advanced} onClick={() => setAdvanced(false)}>可视化构建器</button>
      <button type="button" aria-pressed={advanced} onClick={() => { if (!raw) setRaw(preview); setAdvanced(true); }}>高级 JSON</button>
    </div>
    {advanced ? <>
      <button type="button" disabled={!preview} onClick={() => setRaw(preview)}>载入当前构建器 JSON</button>
      <label className="og-field">策略 JSON<textarea required rows={12} spellCheck={false}
        value={raw} onChange={event => setRaw(event.target.value)} /></label>
    </> : <>
      <div className="og-v32-fields">
        <label className="og-field">策略标识<input value={draft.id} maxLength={80} onChange={e => changeField("id", e.target.value)} /></label>
        <label className="og-field">策略名称<input value={draft.name} maxLength={120} onChange={e => changeField("name", e.target.value)} /></label>
        <label className="og-field">策略版本号<input value={draft.version} maxLength={64} onChange={e => changeField("version", e.target.value)} /></label>
        <label className="og-field">默认目标许可<select value={draft.targetLicense} onChange={e => changeField("targetLicense", e.target.value)}>
          <option value="">未指定</option>{defaultTargets.map(id => <option key={id}>{id}</option>)}
        </select></label>
      </div>
      <label className="og-field">策略描述<textarea rows={2} value={draft.description} maxLength={500}
        onChange={e => changeField("description", e.target.value)} /></label>
      {draft.rules.map((rule, i) => <RuleRow key={rule.key} rule={rule} title={"许可证规则 " + (i + 1)}
        change={item => changeField("rules", draft.rules.map(current => current.key === item.key ? item : current))}
        remove={() => changeField("rules", draft.rules.filter(item => item.key !== rule.key))}>
        <label className="og-field">规范 SPDX 许可证<select multiple size={5} value={rule.licenses}
          onChange={e => changeField("rules", draft.rules.map(current => current.key === rule.key
            ? { ...current, licenses: Array.from(e.target.selectedOptions, option => option.value) } : current))}>
          {policySpdx.map(id => <option key={id}>{id}</option>)}
        </select></label>
      </RuleRow>)}
      {draft.overrides.map((rule, i) => <RuleRow key={rule.key} rule={rule} title={"包覆盖 " + (i + 1)}
        change={item => changeField("overrides", draft.overrides.map(current => current.key === item.key ? item : current))}
        remove={() => changeField("overrides", draft.overrides.filter(item => item.key !== rule.key))}>
        <label className="og-field">包生态<select value={rule.ecosystem} onChange={e => changeField("overrides",
          draft.overrides.map(current => current.key === rule.key ? { ...current, ecosystem: e.target.value as PackageRuleInput["ecosystem"] } : current))}>
          {ecosystems.map(item => <option key={item}>{item}</option>)}
        </select></label>
        <label className="og-field">精确包名<input value={rule.name} maxLength={200} onChange={e => changeField("overrides",
          draft.overrides.map(current => current.key === rule.key ? { ...current, name: e.target.value } : current))} /></label>
        <label className="og-field">精确版本<input value={rule.version} maxLength={120} onChange={e => changeField("overrides",
          draft.overrides.map(current => current.key === rule.key ? { ...current, version: e.target.value } : current))} /></label>
      </RuleRow>)}
      <div className="og-actions">
        <button type="button" disabled={draft.rules.length >= 200} onClick={() => addRow("rules")}>添加许可证规则</button>
        <button type="button" disabled={draft.overrides.length >= 200} onClick={() => addRow("overrides")}>添加包覆盖</button>
      </div>
      <section className="og-v34-policy-data" aria-label="可选 AI 资产规则">
        <button type="button" disabled={aiRows.length >= 100} onClick={addAiRule}>添加 AI 资产规则</button>
        {aiRows.length > 0 && <>
          <p>每条至少选择一种规范许可或风险标签。两组均填写时，资产须同时匹配两组。</p>
          {catalogError ? <div role="alert"><p>{catalogError}</p><button type="button" onClick={() => {
            setCatalogError(""); setCatalogAttempt(value => value + 1);
          }}>重读 AI 许可目录</button></div> : !catalog && <p role="status">正在读取 AI 许可目录…</p>}
          {aiRows.map((rule, index) => <AiPolicyRow key={rule.key} rule={rule} index={index}
            licenses={catalog?.rules.map(item => item.id) ?? []}
            change={item => changeField("aiRules", aiRows.map(previous => previous.key === item.key ? item : previous))}
            remove={() => changeField("aiRules", aiRows.filter(item => item.key !== rule.key))} />)}
        </>}
      </section>
      <section className="og-v34-policy-data" aria-label="可选源码文件头与容器规则">
        <div className="og-actions">
          <button type="button" disabled={headerRows.length >= 100} onClick={addSourceHeaderRule}>添加源码文件头规则</button>
          <button type="button" disabled={containerRows.length >= 100} onClick={addContainerRule}>添加容器合规规则</button>
        </div>
        {headerRows.map((rule, index) => <SourceHeaderPolicyRow key={rule.key} rule={rule} index={index}
          change={item => changeField("sourceHeaderRules", headerRows.map(prev => prev.key === item.key ? item : prev))}
          remove={() => changeField("sourceHeaderRules", headerRows.filter(item => item.key !== rule.key))} />)}
        {containerRows.map((rule, index) => <ContainerPolicyRow key={rule.key} rule={rule} index={index}
          change={item => changeField("containerRules", containerRows.map(prev => prev.key === item.key ? item : prev))}
          remove={() => changeField("containerRules", containerRows.filter(item => item.key !== rule.key))} />)}
      </section>
      {preview ? <details><summary>查看生成的策略 JSON</summary><pre>{preview}</pre></details> : <small>{error}</small>}
    </>}
    <button type="submit" disabled={busy || !canSave || !document.trim()}>保存策略版本</button>
  </form>;
}
