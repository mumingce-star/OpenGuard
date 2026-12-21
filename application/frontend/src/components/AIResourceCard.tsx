import { useEffect, useRef, useState } from "react";
import type { Resource, Scan } from "../types/domain";
import { factVerificationLabels } from "../types/domain";
import type { ResourceProfileState } from "../types/p1ResourceProfile";
import { getResourceProfile, refreshResourceProfile } from "../services/p1ResourceProfiles";
import { evidenceSources, resourceCardFacts } from "../services/resourceCardPresentation";
import { HelpTip, LoadingDots } from "./ui";
import type { AiAsset } from "../services/aiCompliance";
import { AiChecklist, AiClauseRows, AiEvidenceLocation, AiEvidenceRow, AiReference, AiRiskBadge, AiTags, aiTypeNames } from "./AiComplianceDetails";

function FactBadge({ value }: { value: keyof typeof factVerificationLabels }) {
  return <span className={`og-fact-status ${value}`}>{factVerificationLabels[value]}</span>;
}

type ProfileCard = { scan: Scan; resource: Resource; onEvidence?: () => void; complianceView?: boolean; onProfileUpdated?: () => void };

function ProfileResourceCard({ scan, resource, onEvidence, complianceView, onProfileUpdated }: ProfileCard) {
  const [attempt, setAttempt] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshMessage, setRefreshMessage] = useState("");
  const refreshKey = useRef(crypto.randomUUID());
  const [profileState, setProfileState] = useState<ResourceProfileState>(() =>
    scan.mode === "api"
      ? { status: "loading" }
      : { status: "missing", detail: "演示模式不会请求真实 Resource Profile。" },
  );
  useEffect(() => {
    if (scan.mode !== "api") return;
    const controller = new AbortController();
    setProfileState({ status: "loading" });
    void getResourceProfile(scan.id, resource.id, controller.signal)
      .then((profile) =>
        setProfileState(
          profile
            ? { status: "ready", profile }
            : { status: "missing", detail: "后端尚未提供该资源的 Resource Profile。" },
        ),
      )
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setProfileState({
          status: "error",
          detail: error instanceof Error ? error.message : "Resource Profile 读取失败。",
        });
      });
    return () => controller.abort();
  }, [attempt, resource.id, scan.id, scan.mode]);
  const profile = profileState.status === "ready" ? profileState.profile : null;
  const facts = resourceCardFacts(resource, profile, scan.evidence);
  const sources = evidenceSources(facts.evidence);
  const typeLabel = resource.type === "Model" ? "模型" : "数据集";
  const profileIdentity = profile?.resource_ref.resource_identity_key ?? null;
  const profileInstance = profile?.resource_ref.resource_instance_key ?? null;
  async function refreshMetadata() {
    if (!profile || refreshing) return;
    setRefreshing(true); setRefreshMessage("");
    try {
      const job = await refreshResourceProfile(scan.id, resource.id, profile.scan_ref.facts_hash, refreshKey.current);
      const item = job.items.find(value => value.resource_id === resource.id);
      if (job.status === "succeeded" && item?.observation_id) {
        setRefreshMessage(`真实元数据观测已保存 · ${item.observation_id}`);
        refreshKey.current = crypto.randomUUID();
        setAttempt(value => value + 1);
        onProfileUpdated?.();
      } else {
        setRefreshMessage(`刷新未生成可信观测${item?.error_code ? `：${item.error_code}` : ""}；原状态保持不变。`);
      }
    } catch (error) {
      setRefreshMessage(error instanceof Error ? error.message : "真实元数据刷新失败，原状态保持不变。");
    } finally { setRefreshing(false); }
  }
  return (
    <article className={`og-ai-resource-card og-glass-card ${resource.type.toLowerCase()}`}>
      <header>
        <div className="og-ai-resource-title">
          <span className="og-resource-kind">{typeLabel}</span>
          <div>
            <h3>{resource.name}</h3>
            <code title={resource.id}>Resource ID · {resource.id}</code>
          </div>
        </div>
        <span className="og-evidence-count">{facts.evidence.length} 条 Evidence</span>
      </header>

      <dl className="og-ai-resource-facts">
        <div><dt>provider</dt><dd>{facts.provider ?? "未获取"}</dd></div>
        <div><dt>version <HelpTip label="资源版本说明">版本来自资源和资料记录。显示「未获取」时，请查询原始来源的准确版本。</HelpTip></dt><dd>{facts.version ?? "未获取"}</dd></div>
        <div><dt>revision</dt><dd>{facts.revision ?? (facts.revisionConflicted ? "证据不足（观测冲突）" : "未获取")}</dd></div>
        <div><dt>Evidence 来源</dt><dd>{sources.length ? sources.join("、") : "证据不足"}</dd></div>
      </dl>

      <details className="og-resource-identity"><summary>Profile 身份与追溯</summary><dl className="og-ai-resource-facts">
        <div><dt>Profile 身份键</dt><dd>{profileIdentity ?? "未获取"}</dd></div>
        <div><dt>Profile 实例键</dt><dd>{profileInstance ?? "未获取"}</dd></div>
      </dl></details>
      <div className="og-ai-resource-verification">
        <section>
          <span>扫描观测许可</span>
          <strong>{facts.license ?? (facts.licenseConflicted ? "证据不足（观测冲突）" : "未获取")}</strong>
          <FactBadge value={facts.licenseVerification} />
        </section>
        <section>
          <span>授权状态</span>
          <FactBadge value={facts.authorization} />
        </section>
      </div>

      {!complianceView && <div className="og-ai-resource-relation">
        <span>模型与数据集关联</span>
        <strong>未获取</strong>
        <small>当前公共 API 未提供模型—数据集事实关系；不会按名称、provider 或 URL 推断。</small>
      </div>}

      <div className={`og-profile-state ${profileState.status}`}>
        <span>Resource Profile</span>
        {profileState.status === "loading" && <LoadingDots label="正在只读查询 Profile…" />}
        {profileState.status === "ready" && <strong>已读取 · {profileState.profile.profile_id}</strong>}
        {profileState.status === "missing" && <strong>{profileState.detail}</strong>}
        {profileState.status === "error" && (
          <>
            <strong>{profileState.detail}</strong>
            <button type="button" onClick={() => setAttempt((value) => value + 1)}>重试 Profile</button>
          </>
        )}
        {profileState.status === "ready" && scan.mode === "api" && (
          <button type="button" disabled={refreshing || !["completed", "partial"].includes(scan.status)} onClick={refreshMetadata}>
            {refreshing ? "正在请求后端观测…" : "刷新真实元数据"}
          </button>
        )}
        {refreshMessage && <small role={refreshMessage.includes("已保存") ? "status" : "alert"}>{refreshMessage}</small>}
      </div>

      <div className="og-profile-observations">
        <span>元数据观测</span>
        {!profile?.metadata_observations.length ? <strong>未获取；不会根据名称、Logo、provider 或 URL 推断。</strong> :
          profile.metadata_observations.map(observation => <details key={observation.observation_id}>
            <summary><code>{observation.observation_id}</code><FactBadge value={observation.verification_status} /></summary>
            <dl>
              <div><dt>provider</dt><dd>{observation.provider}</dd></div>
              <div><dt>requested revision</dt><dd>{observation.requested_revision ?? "未获取"}</dd></div>
              <div><dt>resolved revision</dt><dd>{observation.resolved_revision ?? "未获取"}</dd></div>
              <div><dt>来源</dt><dd>{observation.source_url}</dd></div>
              <div><dt>观测时间</dt><dd>{observation.fetched_at}</dd></div>
              {observation.fields.map(field => <div key={`${observation.observation_id}:${field.name}:${field.locator}`}><dt>{field.name}</dt><dd>{field.value ?? "未获取"} <FactBadge value={field.verification_status} /></dd></div>)}
            </dl>
            {!!observation.coverage_gaps.length && <p>证据缺口：{observation.coverage_gaps.join("；")}</p>}
          </details>)}
      </div>

      <div className="og-ai-resource-missing">
        <span>缺失信息</span>
        <div>{facts.missing.map((item) => <em key={item}>{item}</em>)}</div>
      </div>

      <footer>
        <p>
          {facts.missingEvidenceIds.length
            ? `${facts.missingEvidenceIds.length} 个 Evidence 引用尚未取得原文。`
            : facts.evidence.length
              ? "Evidence 仅证明扫描观测，不自动证明授权或合规。"
              : "当前资源没有可读取 Evidence，结论保持证据不足。"}
        </p>
        <button type="button" onClick={onEvidence}>查看资源与 Evidence</button>
      </footer>
    </article>
  );
}

type ComplianceCard = {
  scan: Scan; asset: AiAsset; resource?: Resource; onEvidence?: () => void; onProfileUpdated?: () => void;
};

function ComplianceAssetCard({ scan, asset, resource, onEvidence, onProfileUpdated }: ComplianceCard) {
  const [showProfile, setShowProfile] = useState(false);
  return <article className="og-v34-asset" data-ai-asset={asset.asset_id}>
    <header>
      <div><small>{aiTypeNames[asset.asset_type]}</small><h3>{asset.name}</h3></div>
      <AiRiskBadge risk={asset.risk_level} />
    </header>
    <dl className="og-v34-facts">
      <div><dt>规范许可</dt><dd><code data-ai-license="">{asset.resolved_license}</code></dd></div>
      <div><dt>已观测目录</dt><dd>{asset.root_path === "" ? "仓顶" : asset.root_path ?? "未记录唯一根目录"}</dd></div>
      <div><dt>来源</dt><dd>{asset.provider ?? "未记录"}</dd></div>
      <div><dt>版本</dt><dd>{asset.version ?? "未记录"}</dd></div>
      <div><dt>血缘</dt><dd>{asset.lineage_status === "declared" ? "有显式声明，见本页血缘记录" : "未声明关联"}</dd></div>
    </dl>
    <AiTags values={asset.risk_tags} />
    <p className="og-v34-action"><strong>优先核对</strong> {asset.next_action}</p>
    {asset.conflicts.map(conflict => <section className="og-v34-conflict" key={conflict.code} data-ai-conflict>
      <h4><code>{conflict.code}</code>（不可豁免）</h4>
      <ul>{conflict.parties.map(party => <li key={party.evidence_id}>
        <p><strong>{party.license_id}</strong> · 原始值 <code>{party.raw_value}</code> · {party.source_format}</p>
        <AiEvidenceLocation row={party} />
      </li>)}</ul>
    </section>)}
    <details className="og-v34-disclosure">
      <summary>查看核验清单、条款与证据</summary>
      <p>资产 ID <code>{asset.asset_id}</code></p>
      <AiChecklist items={asset.checklist} />
      {asset.rules_matched && <>
        <h4>七维许可条款</h4>
        <p>规则版本 <code>{asset.rules_matched.ruleset_version}</code></p>
        <AiReference source={asset.rules_matched.reference} />
        <AiClauseRows clauses={asset.rules_matched} />
      </>}
      {!asset.conflicts.length && asset.license_claims.length > 0 && <details>
        <summary>本地许可声明（{asset.license_claims.length}）</summary>
        <ul>{asset.license_claims.map(claim => <li key={claim.evidence_id}>
          <p><code>{claim.license_id}</code> · 原始值 <code>{claim.raw_value}</code> · {claim.source_format}</p>
          <AiEvidenceLocation row={claim} />
        </li>)}</ul>
      </details>}
      {asset.coverage_gaps.length > 0 && <section className="og-v34-gap" data-ai-coverage-gaps>
        <h4>覆盖缺口（{asset.coverage_gaps.length}）</h4>
        <ul>{asset.coverage_gaps.map(row => <AiEvidenceRow key={row.evidence_id} row={row} />)}</ul>
      </section>}
      <details>
        <summary>本地证据（{asset.evidence.length}）</summary>
        {asset.evidence.length ? <ul>{asset.evidence.map(row => <AiEvidenceRow key={row.evidence_id} row={row} />)}</ul> : <p>本次扫描未记录本地证据。</p>}
      </details>
    </details>
    {asset.remote_unverified_observations.length > 0 && <aside className="og-v34-remote" data-ai-remote-observations aria-label="远端观测声明（待核验）">
      <h4>{asset.remote_unverified_observations[0].label}</h4>
      <p>本地规范许可 <code>{asset.resolved_license}</code>。请核对公开观测与本次扫描原件的对应关系。</p>
      <details>
        <summary>查看观测明细（{asset.remote_unverified_observations.length}）</summary>
        {asset.remote_unverified_observations.map((row, index) => <pre key={index}>{JSON.stringify(row.observation, null, 2)}</pre>)}
      </details>
    </aside>}
    {resource && <details className="og-v34-disclosure" onToggle={event => setShowProfile(event.currentTarget.open)}>
      <summary>查看 Resource Profile</summary>
      {showProfile && <ProfileResourceCard scan={scan} resource={resource} onEvidence={onEvidence}
        complianceView onProfileUpdated={onProfileUpdated} />}
    </details>}
  </article>;
}

export function AIResourceCard(props: ProfileCard | ComplianceCard) {
  return "asset" in props ? <ComplianceAssetCard {...props} /> : <ProfileResourceCard {...props} />;
}
