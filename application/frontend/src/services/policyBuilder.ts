import { aiPolicyTags, isAiLicenseId, type AiPolicyTag } from "./aiCompliance";
import { defaultTargets, ecosystems } from "./licenseCompatibility";
import { containerBaseFamilies, containerRiskPolicyTags, sourceHeaderPolicyTags,
  type ContainerRiskPolicyTag, type SourceHeaderPolicyTag } from "./sourceContainerCompliance";

export const policyActions = {
  review_required: "要求复核",
  deny: "阻断",
  allow: "允许",
} as const;
export const policyUsageNames = {
  commercial: "商业用途", distributed: "对外分发", modified: "源码修改", network_service: "网络服务",
} as const;

export const policySpdx = defaultTargets.filter(value => value !== "PROPRIETARY");
type Condition = Partial<Record<keyof typeof policyUsageNames, boolean>>;
type RuleInput = { key: number; id: string; action: keyof typeof policyActions; usage: Condition; rationale: string };
export type LicenseRuleInput = RuleInput & { licenses: string[] };
export type PackageRuleInput = RuleInput & { ecosystem: typeof ecosystems[number]; name: string; version: string };
export type AiPolicyRuleInput = Omit<RuleInput, "usage"> & { licenseIds: string[]; riskTags: AiPolicyTag[] };
export type SourceHeaderPolicyRuleInput = Omit<RuleInput, "usage"> & { tags: SourceHeaderPolicyTag[]; licenses: string[] };
export type ContainerPolicyRuleInput = Omit<RuleInput, "usage"> & { baseFamilies: string[]; imagePatterns: string[]; riskTags: ContainerRiskPolicyTag[] };
export type PolicyDraft = {
  id: string; name: string; version: string; description: string; targetLicense: string;
  rules: LicenseRuleInput[]; overrides: PackageRuleInput[]; aiRules?: AiPolicyRuleInput[];
  sourceHeaderRules?: SourceHeaderPolicyRuleInput[]; containerRules?: ContainerPolicyRuleInput[];
};

const exactId = /^[A-Za-z0-9._-]{1,80}$/;
const exactVersion = /^[A-Za-z0-9][A-Za-z0-9.!_+-]{0,119}$/;

export function buildPolicyJson(draft: PolicyDraft) {
  function requireField(condition: boolean, message: string) {
    if (!condition) throw new Error(message);
  }
  const name = draft.name.trim(), version = draft.version.trim();
  requireField(exactId.test(draft.id.trim()), "策略标识限于字母、数字、点、下划线和连字符。");
  requireField(!!name && name.length <= 120 && !!version && version.length <= 64, "请填写策略名称和版本。");
  requireField(draft.description.length <= 500 && (!draft.targetLicense || defaultTargets.includes(draft.targetLicense)),
    "请核对策略说明和默认目标许可证。");
  requireField(draft.rules.length <= 200 && draft.overrides.length <= 200, "规则和包覆盖分别最多 200 条。");
  const ids = new Set<string>();
  function base(rule: RuleInput) {
    const id = rule.id.trim();
    requireField(exactId.test(id) && !ids.has(id), "规则与包覆盖需要各自唯一的有效标识。");
    ids.add(id);
    requireField(Object.hasOwn(policyActions, rule.action) && !!rule.rationale.trim() && rule.rationale.length <= 500,
      "每行需要动作和不超过 500 字的说明。");
    return { action: rule.action, when_usage: rule.usage, rationale: rule.rationale.trim() };
  }
  const rules = draft.rules.map(rule => {
    requireField(rule.licenses.length > 0 && rule.licenses.every(value => policySpdx.includes(value)), "每条规则至少选择一个支持的 SPDX。");
    return { rule_id: rule.id.trim(), licenses: [...new Set(rule.licenses)], ...base(rule) };
  });
  const package_overrides = draft.overrides.map(rule => {
    const name = rule.name.trim(), version = rule.version.trim();
    requireField(!!name && !/[\s*?[\]%]/.test(name) && !name.split("/").some(value => !value || value === "." || value === "..") &&
      ecosystems.includes(rule.ecosystem), "请填写包覆盖的生态和精确包名。");
    requireField(exactVersion.test(version) && !version.includes("..") && !/^(latest|release|next)$/i.test(version)
      && !/(^|\.)x(\.|$)/i.test(version), "包覆盖需要精确版本。");
    return { override_id: rule.id.trim(), ecosystem: rule.ecosystem, name, version, ...base(rule) };
  });
  const aiRules = draft.aiRules ?? [];
  requireField(aiRules.length <= 100, "AI 资产规则最多 100 条。");
  const ai_asset_rules = aiRules.map(rule => {
    const id = rule.id.trim(), rationale = rule.rationale.trim();
    requireField(exactId.test(id) && !ids.has(id), "AI 资产规则需要与其他规则不同的有效标识。");
    ids.add(id);
    const license_ids = [...new Set(rule.licenseIds)], risk_tags = [...new Set(rule.riskTags)];
    requireField(license_ids.length <= 20 && license_ids.every(value => value !== "UNKNOWN" && isAiLicenseId(value))
      && risk_tags.length <= 6 && risk_tags.every(value => aiPolicyTags.includes(value))
      && license_ids.length + risk_tags.length > 0, "每条 AI 资产规则至少选择一个规范许可或风险标签。");
    requireField(Object.hasOwn(policyActions, rule.action) && !!rationale && Array.from(rationale).length <= 500,
      "请填写 AI 资产规则的动作和依据说明。");
    return { rule_id: id, action: rule.action, license_ids, risk_tags, rationale };
  });
  const headerRules = draft.sourceHeaderRules ?? [];
  requireField(headerRules.length <= 100, "源码文件头规则最多 100 条。");
  const source_header_rules = headerRules.map(rule => {
    const id = rule.id.trim(), rationale = rule.rationale.trim();
    requireField(exactId.test(id) && !ids.has(id), "源码文件头规则需要与其他规则不同的有效标识。");
    ids.add(id);
    const tags = [...new Set(rule.tags)];
    const licenses = [...new Set(rule.licenses)];
    requireField(tags.length <= 4 && tags.every(value => sourceHeaderPolicyTags.includes(value))
      && licenses.length <= 50 && licenses.every(value => policySpdx.includes(value))
      && tags.length + licenses.length > 0, "每条源码文件头规则至少选择一个状态标签或规范 SPDX 许可。");
    requireField(Object.hasOwn(policyActions, rule.action) && !!rationale && Array.from(rationale).length <= 500,
      "请填写源码文件头规则的动作和依据说明。");
    return {
      rule_id: id, action: rule.action,
      ...(tags.length ? { tags } : {}),
      ...(licenses.length ? { licenses } : {}),
      rationale,
    };
  });
  const cRules = draft.containerRules ?? [];
  requireField(cRules.length <= 100, "容器合规规则最多 100 条。");
  const container_rules = cRules.map(rule => {
    const id = rule.id.trim(), rationale = rule.rationale.trim();
    requireField(exactId.test(id) && !ids.has(id), "容器合规规则需要与其他规则不同的有效标识。");
    ids.add(id);
    const base_families = [...new Set(rule.baseFamilies)];
    const image_patterns = [...new Set(rule.imagePatterns.map(item => item.trim()).filter(Boolean))];
    const risk_tags = [...new Set(rule.riskTags)];
    requireField(base_families.length <= 30 && base_families.every(value => (containerBaseFamilies as readonly string[]).includes(value))
      && image_patterns.length <= 30 && image_patterns.every(value => value.length <= 200 && !/\s/.test(value))
      && risk_tags.length <= 4 && risk_tags.every(value => containerRiskPolicyTags.includes(value))
      && base_families.length + image_patterns.length + risk_tags.length > 0,
      "每条容器规则至少选择基础镜像家族、镜像匹配模式或风险标签之一。");
    requireField(Object.hasOwn(policyActions, rule.action) && !!rationale && Array.from(rationale).length <= 500,
      "请填写容器规则的动作和依据说明。");
    return {
      rule_id: id, action: rule.action,
      ...(base_families.length ? { base_families } : {}),
      ...(image_patterns.length ? { image_patterns } : {}),
      ...(risk_tags.length ? { risk_tags } : {}),
      rationale,
    };
  });
  return JSON.stringify({
    schema_version: "openguard-policy/1", policy_id: draft.id.trim(), name, version,
    description: draft.description.trim() || null, default_target_license: draft.targetLicense || null, rules, package_overrides,
    ...(ai_asset_rules.length ? { ai_asset_rules } : {}),
    ...(source_header_rules.length ? { source_header_rules } : {}),
    ...(container_rules.length ? { container_rules } : {}),
  }, null, 2);
}
