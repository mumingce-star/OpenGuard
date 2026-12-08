"""Account-isolated AI asset compliance and a stateless rules resolver."""

from collections import deque
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.ai_asset_rules import AiRulesUnavailable, evaluate_ai_license, rule_directory
from app.ai_compliance import ASSET_TYPES, build_ai_compliance
from app.api.workbench import account_query, query_page, workbench_error
from app.domain.usage import UsageDeclaration
from app.local_accounts import AI_LICENSE_RESOLVE_PATH
from app.p1.profile_store import ProfileError
from app.scan_report_safety import public_workbench_text, redact_workbench_values

AI_COMPLIANCE_PATH = "/api/v1/scans/{scan_id}/ai-compliance"
AI_CATALOG_PATH = "/api/v1/rules/ai-licenses"
AI_RESOLVE_BODY_LIMIT = 8192
AI_READ_LIMIT = 120
AI_RESOLVE_LIMIT = 30
WINDOW_SECONDS = 60
_RISKS = {"high", "review_required", "low"}
_REMOTE_LABEL = "远端观测声明（待核验）"


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commercial: StrictBool | None = None
    training: StrictBool | None = None
    redistributed_assets: StrictBool | None = None
    distributed: StrictBool | None = None


class ResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    license: str = Field(min_length=1, max_length=350)
    usage: Scenario = Field(default_factory=Scenario)


class _RequestWindow:
    """Bound in-memory request count within the existing account-local app."""

    def __init__(self, limit):
        self.limit = limit
        self.samples = deque()
        self.lock = Lock()

    def check(self):
        with self.lock:
            now = monotonic()
            while self.samples and self.samples[0] <= now - WINDOW_SECONDS:
                self.samples.popleft()
            if len(self.samples) >= self.limit:
                raise workbench_error(429, "ai_compliance_rate_limited", "请求较多，请稍后继续核对。")
            self.samples.append(now)


def _unavailable():
    return workbench_error(503, "ai_rules_unavailable", "AI 许可目录暂时无法读取。请稍后再试。")


def router():
    routes = APIRouter(tags=["AI asset compliance"])
    scan_limit, catalog_limit = _RequestWindow(AI_READ_LIMIT), _RequestWindow(AI_READ_LIMIT)
    resolve_limit = _RequestWindow(AI_RESOLVE_LIMIT)

    @routes.get(AI_COMPLIANCE_PATH)
    def scan_ai_compliance(scan_id: str, request: Request):
        params = account_query(request, {"asset_type", "risk_level", "q", "limit", "offset"})
        limit, offset = query_page(params, default_limit=50)
        kind, risk, q = params.get("asset_type"), params.get("risk_level"), params.get("q", "").strip()
        if (kind is not None and kind not in ASSET_TYPES or risk is not None and risk not in _RISKS
                or len(q) > 200 or (q and public_workbench_text(q) is None)):
            raise workbench_error(400, "invalid_argument", "请核对资产类型、风险或搜索条件。")
        scan_limit.check()
        run = request.app.state.scan_api_service._ready_run(scan_id)
        try:
            result = build_ai_compliance(run)
        except AiRulesUnavailable:
            raise _unavailable() from None
        search = q.casefold()
        matched = [row for row in result["assets"] if kind in (None,row["asset_type"]) and risk in (None,row["risk_level"])
                   and any(search in (row[field] or "").casefold() for field in ("name","provider","resolved_license","root_path"))]
        page = matched[offset:offset + limit]
        for row in page:
            if row["provider"] not in {"huggingface", "modelscope"}:
                row["remote_observation_status"] = "not_recorded"
                continue
            try:
                profile = request.app.state.profile_service.get(scan_id, row["asset_id"])
                observations = profile["metadata_observations"]
            except ProfileError:
                row["remote_observation_status"] = "unavailable"
                continue
            row["remote_unverified_observations"] = [
                {"label": _REMOTE_LABEL, "observation": redact_workbench_values(obs)} for obs in observations
            ]
            row["remote_observation_status"] = "unverified" if observations else "not_recorded"
        visible = {row["asset_id"] for row in page}
        return result | {"assets":page,"lineage_edges":[edge for edge in result["lineage_edges"] if edge["source_asset_id"] in visible],
                         "lineage_mismatches":[edge for edge in result["lineage_mismatches"] if edge["source_asset_id"] in visible],
                         "limit":limit,"offset":offset,"filtered_total":len(matched)}

    @routes.get(AI_CATALOG_PATH)
    def ai_license_catalog(request: Request):
        account_query(request, set())
        catalog_limit.check()
        try:
            catalog = rule_directory()
        except AiRulesUnavailable:
            raise _unavailable() from None
        return catalog | {"total_rules":len(catalog["rules"]), "formal_effect":"advisory_only",
                          "disclaimer":"OpenGuard 不构成法律意见"}

    @routes.post(AI_LICENSE_RESOLVE_PATH)
    def ai_license_resolve(payload: ResolveRequest, request: Request):
        account_query(request, set())
        resolve_limit.check()
        if public_workbench_text(payload.license.strip()) is None:
            raise workbench_error(422, "ai_license_request_invalid", "请输入公开的许可标识。")
        usage = payload.usage.model_dump(mode="python")
        try:
            result = evaluate_ai_license(payload.license, UsageDeclaration(**usage))
        except AiRulesUnavailable:
            raise _unavailable() from None
        return {"schema_version":"openguard-ai-license-resolution/1", **result,"usage":usage,
                "formal_effect":"advisory_only","disclaimer":"OpenGuard 不构成法律意见"}

    return routes
