import { useEffect, useState } from "react";
import { accountLoginUrl, AccountError } from "../services/auth";
import {
  containerRiskLevels, readContainerRulesCatalog, sourceContainerError,
  type ContainerRiskLevel, type ContainerRulesCatalog,
} from "../services/sourceContainerCompliance";
import { ApiError } from "../services/scans";
import { foldedWorkbenchText } from "../services/workbenchQuery";
import { AiChecklist, AiReference, AiSearchField } from "../components/AiComplianceDetails";
import { containerRiskLabels } from "../components/ContainerComplianceWorkbench";
import { LoadingDots, ReadFailure } from "../components/ui";

const loginRequired = (value: unknown) => (value instanceof ApiError || value instanceof AccountError) && value.status === 401;

export function ContainerRulesCatalogView({ catalog }: { catalog: ContainerRulesCatalog }) {
  const [q, setQuery] = useState("");
  const [risk, setRisk] = useState<ContainerRiskLevel | "">("");
  const needle = foldedWorkbenchText(q.trim());

  const baseRules = catalog.base_image_rules.filter(rule =>
    (!risk || rule.redistribution_risk === risk) &&
    (!needle || [rule.family, rule.base_os_family, rule.license_summary, ...rule.aliases].some(v => foldedWorkbenchText(v).includes(needle))),
  );
  const pkgNotices = catalog.package_notices.filter(item =>
    (!risk || item.redistribution_risk === risk) &&
    (!needle || [item.package, item.license_hint, item.summary, ...item.aliases, ...item.managers].some(v => foldedWorkbenchText(v).includes(needle))),
  );

  return <>
    <p>规则版本 <code>{catalog.ruleset_version}</code> · {catalog.total_base_image_rules} 类基础镜像家族 · {catalog.total_package_notices} 项系统包提醒</p>
    <details className="og-v34-disclosure">
      <summary>查看规则库摘要</summary>
      <p>规则 SHA-256 <code>{catalog.rules_sha256}</code></p>
      <p>文件 SHA-256 <code>{catalog.file_sha256}</code></p>
    </details>
    <p className="og-v34-action">{catalog.disclaimer}</p>
    <div className="og-v34-filters og-v34-catalog-filters">
      <AiSearchField label="搜索容器规则" value={q} placeholder="基础镜像家族、系统包名或提示许可"
        onChange={event => setQuery(event.target.value)} />
      <label className="og-field">再分发风险分级<select value={risk}
        onChange={event => setRisk((event.target.value || "") as ContainerRiskLevel | "")}>
        <option value="">全部风险</option>
        {containerRiskLevels.map(value => <option key={value} value={value}>{containerRiskLabels[value]}</option>)}
      </select></label>
    </div>
    <div className="og-v34-license-layout">
      <section className="og-v34-section" aria-label="官方基础镜像家族规则">
        <h3>官方基础镜像家族（{baseRules.length} / {catalog.total_base_image_rules}）</h3>
        <ul className="og-v34-rules">
          {baseRules.map(rule => <li key={rule.family} className="og-v34-rule" data-container-base-rule={rule.family}>
            <details>
              <summary>
                <strong>{rule.family}</strong>
                <small> · 底层 <code>{rule.base_os_family}</code> · </small>
                <span className="og-v34-risk" data-ai-risk={rule.redistribution_risk}>{containerRiskLabels[rule.redistribution_risk]}</span>
              </summary>
              <p>{rule.license_summary}</p>
              {rule.aliases.length > 0 && <p>别名：{rule.aliases.join("、")}</p>}
              <AiChecklist items={rule.verification_checklist} />
              <AiReference source={rule.reference} />
            </details>
          </li>)}
        </ul>
        {!baseRules.length && <p>当前筛选无匹配的基础镜像家族规则。</p>}
      </section>
      <section className="og-v34-section" aria-label="高关注系统包分发提醒">
        <h3>高关注系统软件包提醒（{pkgNotices.length} / {catalog.total_package_notices}）</h3>
        <ul className="og-v34-rules">
          {pkgNotices.map(item => <li key={item.package} className="og-v34-rule" data-container-pkg-notice={item.package}>
            <details>
              <summary>
                <strong>{item.package}</strong>
                <small> · <code>{item.license_hint}</code> · </small>
                <span className="og-v34-risk" data-ai-risk={item.redistribution_risk}>{containerRiskLabels[item.redistribution_risk]}</span>
              </summary>
              <p>适用包管理器：{item.managers.join("、")}</p>
              <p>{item.summary}</p>
              <AiChecklist items={item.verification_checklist} />
              <AiReference source={item.reference} />
            </details>
          </li>)}
        </ul>
        {!pkgNotices.length && <p>当前筛选无匹配的系统软件包提醒。</p>}
      </section>
    </div>
  </>;
}

export function ContainerRulesWorkbench() {
  const [attempt, setAttempt] = useState(0);
  const [catalog, setCatalog] = useState<ContainerRulesCatalog>();
  const [failure, setFailure] = useState<unknown>();

  useEffect(() => {
    const controller = new AbortController();
    void readContainerRulesCatalog(controller.signal).then(value => {
      if (!controller.signal.aborted) setCatalog(value);
    }, error => {
      if (!controller.signal.aborted) setFailure(error);
    });
    return () => controller.abort();
  }, [attempt]);

  return <div className="og-v34-shell og-v34-workbench" aria-label="容器基础镜像与系统包规则" data-container-rules-workbench>
    <section className="og-v34-section" data-container-catalog>
      <h2>容器基础镜像与系统包合规规则目录</h2>
      {failure !== undefined ? <>
        <ReadFailure title="容器规则目录读取失败" error={sourceContainerError(failure)} retry={() => {
          setFailure(undefined);
          setAttempt(value => value + 1);
        }} />
        {loginRequired(failure) && <a href={accountLoginUrl("/app/rules?mode=api")}>登录后查看</a>}
      </> : catalog ? <ContainerRulesCatalogView catalog={catalog} /> : <LoadingDots label="正在读取容器合规规则目录…" />}
    </section>
  </div>;
}
