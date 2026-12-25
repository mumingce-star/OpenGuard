"""Backend copy, literal evidence and fail-closed upgrade regressions."""

import ast
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re

import pytest

from app.ai.ollama import OllamaProvider
from app.ai.project import validate as validate_formal_answer
from app.assessment.project_facts import project_fact_view
from app.assessment.review_groups import AI_REASON, review_view
from app.domain.models import ReportFormat, ScanStatus
from app.p1.report_v2_html import _governance_parts, render_report_html
from app.p2.action_plan import ANALYSIS_PROTOCOL, prepare_plan_payload, validate_plan
from app.p2.action_plan_runner import validate_saved_plan
from app.p2.contract import canonical, digest
from app.p2.project_chat import validate_usage_prose
from app.persistence import ZipDispatchDescriptor, ZipDispatchError, ZipDispatchStore, ZipExecutionProfile
from app.pipeline.zip_dispatcher import ZipDispatcher
from app.reporting.render import REPORT_DISCLAIMER, render_report
from test_a3_durable_zip_dispatch import _archive, _prepared_without_registry, _private, _stop_dispatcher, _wait_terminal
from test_a6_report_exports import _partial
from test_action_plan_runner import payload_for, selection
from test_evaluation_export import flow as export_flow, package as export_package, parent_setup, unpack
from test_official_sources import flow as source_flow
from test_p1_report_v2_html import Page, content, example
from test_p2_automatic_review import make_source, project as automatic_project, sample as automatic_sample
from test_p2_contract import create
from test_task37_real_material_chain import database_state
from test_task39_p4_closure import MIT, _task43_endpoint, upload
from test_task50_v4_integration import base_setup, create_analysis, read_analysis, v4_app, v4_settings

APP = Path(__file__).resolve().parents[2] / "backend" / "app"
FORBIDDEN = re.compile(
    r"并不代表|并不等于|不代表|不等于|不表示|现在还不能说明|不能说明|不能据此|"
    r"不能视为|不能仅凭|不可视为|不视为|互不等同|尚未建立|暂不能确认"
)
UNJUSTIFIED_VERDICT = re.compile(r"已核验通过|已合规|可放心商用|无任何风险|禁止商用|已违规")
EXACT_DISCLAIMERS = {
    "api/rules_workbench.py": "OpenGuard 不构成法律意见",
    "licenses/compatibility.py": "本引擎输出不构成正式法律签认，不替代人工或专业合规审查。",
    "reporting/render.py": "本报告仅用于开源合规信息整理与风险提示，不构成法律意见；待核验内容须由项目负责人复核。",
}
# Every exception is a single named assignment with its reviewed AST digest.
# Only input validation and replay of exact historical bytes may use these.
EXACT_ASSIGNMENTS = {
    ("ai/project.py", "_FORMAL_CAUTION"): "66ba8e50dfd0b83721ee604a63c9e1fd88491a5e6ce7174bf27b7ceb6cd63a0d",
    ("ai/project.py", "_FORMAL_NEGATED_SCOPE"): "62f75c7890bed2ac99d45475b7b008e4f76e88b451b197c2d72c78390a71c8a1",
    ("p2/project_chat.py", "_COMPLETION_DOUBLE_NEGATION"): "b2019b1c78d1bd65a7290bbd1aed30fdf398a3f58c42ce109055534a9da52bb6",
    ("p2/project_chat.py", "_COMPLETION_NEGATION"): "58bd34cac3d5a13c5dab98d0ada052c6e096e92e854d9ed3c4c810a8d22d7de0",
    ("p2/project_chat.py", "_FILE_REQUIREMENT_NEGATION"): "8a155245264e4c0dd50644042d1dc4623aec9c4c55088d376674ed40654dd679",
    ("p2/project_chat.py", "_LICENSE_BODY_CAUTION"): "fae0477f2fa64c388badc378e39edb145f54e6c9f8f12dd1d6b15c7a674937e4",
    ("p2/project_chat.py", "_UPLOAD_PATH_CAUTION"): "03b4bce131fe6f8be07a2005f54f39efb77dcee24c73e20b16cc97fb7823d411",
    ("p2/action_plan.py", "_LEGACY_ACTION_TEXT"): "d5d86e095af9fdf2a4e55b3527a17531dc4694f5f6c357f5635e9c4731588975",
    ("p2/action_plan.py", "_LEGACY_RESOURCE_CHANGE_SUFFIX"): "40ed0b690a094cc9aa331515fba8d13062c43f3026544740f6969757a02c6bb1",
    ("p2/material_claims.py", "_LEGACY_RESTRICTION_COPY"): "c1a6f047c8378d93c6779f3a7a410b917562c7e2f9fd6f93477ee3841fc84389",
}


def _docstring_ids(tree):
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    return {id(node.body[0].value) for node in ast.walk(tree) if isinstance(node, owners)
            and node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str)}


def _hits(path, tree, exempt):
    return [(path, node.lineno, bad.group()) for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in exempt
            for bad in FORBIDDEN.finditer(node.value)]


def test_backend_ast_contains_no_unregistered_visible_copy():
    matches, registered, disclaimers = [], set(), set()
    for path in sorted(APP.rglob("*.py")):
        relative = path.relative_to(APP).as_posix()
        if relative == "p1/diff.py":  # Frozen P1 algorithm and presentation.
            continue
        tree = ast.parse(path.read_bytes(), filename=relative)
        exempt = _docstring_ids(tree)
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                key = (relative, node.targets[0].id)
                if key in EXACT_ASSIGNMENTS:
                    assert sha256(ast.dump(node.value, include_attributes=False).encode()).hexdigest() == EXACT_ASSIGNMENTS[key], key
                    exempt.update(id(value) for value in ast.walk(node.value))
                    registered.add(key)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value == EXACT_DISCLAIMERS.get(relative):
                exempt.add(id(node))
                disclaimers.add(relative)
        matches.extend(_hits(relative, tree, exempt))
    assert disclaimers == set(EXACT_DISCLAIMERS)
    assert registered == set(EXACT_ASSIGNMENTS)
    # The AI and container catalogs are data rather than ASTs. Their visible
    # strings use the same guard as the projection and resolver above.
    from app.ai_asset_rules import rule_directory
    from app.container_rules import container_rule_directory
    catalog_text = json.dumps(rule_directory(), ensure_ascii=False)
    assert not FORBIDDEN.search(catalog_text)
    container_catalog_text = json.dumps(container_rule_directory(), ensure_ascii=False)
    assert not FORBIDDEN.search(container_catalog_text)
    assert not UNJUSTIFIED_VERDICT.search(container_catalog_text)
    assert not matches, matches


def test_ast_gate_rejects_runtime_string_beside_documentation():
    tree = ast.parse('"""旧文案不代表应保留。"""\nlabel = "完成" "不代表安全"\n')
    assert _hits("sample.py", tree, _docstring_ids(tree)) == [("sample.py", 2, "不代表")]


def _assert_clear(text):
    assert not FORBIDDEN.search(text)
    assert not UNJUSTIFIED_VERDICT.search(text)


def test_report_body_covers_partial_empty_tasks_empty_obligations_without_labeling_permission():
    document = example()
    content(document, "scan_facts")["status"] = "partial"
    content(document, "formal_assessment")["obligations"] = []
    content(document, "workflow").update(tasks=[], task_refs=[])
    artifact = render_report_html(document)
    visible = artifact.decode().split('<pre id="report-document">', 1)[0]
    _assert_clear(visible)
    assert "本次扫描覆盖不完整" in visible
    assert "暂未记录关联整改任务" in visible and "按核验结果补充" in visible
    assert "暂未记录义务条目" in visible and "请核对涉及资源的适用许可证" in visible
    assert artifact.decode().count(REPORT_DISCLAIMER) == 1
    assert json.loads("".join(Page(artifact).appendix)) == document


def test_report_v12_keeps_the_fixed_empty_root_sentence():
    document = example()
    document["sections"].append({"authority": "observation", "schema_version": "openguard-report-v2-governance-snapshot/1", "content": {
        "usage": dict(commercial=False, distributed=False, modified=False, network_service=False),
        "captured_at": "2026-12-07T05:00:00Z", "root_license_checks": [],
        "license_compatibility": {
            "target": {"license": "MIT", "source": "fixture"},
            "summary": {key+"_count": 0 for key in ("compatible","conditional","review_required","incompatible","unknown")},
            "matrix": {"licenses": []}, "pairwise_conflicts": [],
        },
        "policy_evaluation": {"overall_decision":"REVIEW_REQUIRED", "counts": {}, "non_waivable_blocks": [], "component_decisions": []},
        "governance_provenance": {"immutability_note":"此处展示归档时的证据。","policy_source":"fixture","policy_title":"样例",
                                  "policy_version_id":"version-fixture","policy_sha256":"a"*64,"waiver_audit":[]},
    }})
    surface = "".join(_governance_parts(document))
    assert "<dt>根许可证原件</dt><dd>此归档未记录已核验的根许可证原件</dd>" in surface
    _assert_clear(surface)


def test_scan_and_assessment_facts_report_evidence_and_next_steps():
    run = _partial()
    facts = project_fact_view(run)
    _assert_clear(json.dumps(facts, ensure_ascii=False))
    rendered = render_report(run, ReportFormat.HTML).content.decode()
    _assert_clear(rendered.replace(REPORT_DISCLAIMER, ""))
    assert rendered.count(REPORT_DISCLAIMER) == 1
    assert "当前处理进度" in rendered and "优先核对高等级条目、证据缺口和未覆盖范围" in rendered


@pytest.mark.parametrize("reason", [AI_REASON, "模型、数据、素材和 API 需独立核验；未检出不等于不存在或不适用"])
def test_saved_ai_reason_keeps_its_original_group_and_reference(reason):
    assessment = content(example(), "formal_assessment")
    assessment["dimensions"][0]["unknowns"] = [reason]
    snapshot = deepcopy(assessment)
    result = review_view(assessment)
    ai, = [group for group in result["groups"] if group["code"] == "ai_review"]
    assert ai["items"][0]["text"] == reason
    _assert_clear(ai["title"] + ai["note"])
    assert assessment == snapshot


def test_automatic_review_has_evidence_bound_action_copy(automatic_sample):
    _, pin = make_source(automatic_sample)
    view = automatic_project(automatic_sample, pin)
    _assert_clear(json.dumps(view,ensure_ascii=False))
    assert view["resources"][0]["state"] == "CONDITIONAL"
    assert view["formal_effect"] == "none" and view["applicability_review"] == "NOT_SIGNED"


def test_export_visible_instructions_and_assessment_disclaimer(export_flow):
    client, app, route, _, _ = export_flow
    result = create(export_flow)
    files = unpack(export_package(client, route, result))
    response = b"".join(value for key, value in files.items() if key.endswith(".html") and key != "01_REPORT/Assessment.html")
    _assert_clear(response.decode())
    assert "本版结果暂未记录条件依据完整的建议" in response.decode()
    assert files["01_REPORT/Assessment.html"].decode().count(REPORT_DISCLAIMER) == 1


def test_v2_saved_actions_and_changes_require_one_complete_copy_version(source_flow):
    payload = payload_for(source_flow)
    payload["changes"] = [{"field": "gaps", "before": [], "after": ["uploaded_material_applicability_pending"]}]
    enriched = prepare_plan_payload({**payload, "analysis_protocol": ANALYSIS_PROTOCOL})
    selected = selection(enriched)
    raw_selection = canonical(selected).decode()
    clauses, actions, changes, details = validate_plan(raw_selection, enriched)
    _, old_actions, old_changes, _ = validate_plan(raw_selection, enriched, _historical_copy=True)
    _assert_clear(json.dumps([actions, changes],ensure_ascii=False))
    assert old_actions != actions and old_changes != changes
    assert old_changes[0]["explanation"] == "待核验缺口已按固定新旧结果发生变化；新增材料不等于许可通过。"
    value = {"analysis_protocol": ANALYSIS_PROTOCOL, "status": "succeeded", "plan": selected,
             "plan_input_sha256": digest(enriched), "validation_details": details,
             "clauses": [{("source_candidate_id" if key=="material_id" else key): item for key,item in row.items()} for row in clauses]}

    def candidate_copy(rows):
        return [{("source_candidate_ids" if key=="source_material_ids" else key): item for key,item in row.items()} for row in rows]

    for action_set, change_set in ((actions,changes),(old_actions,old_changes)):
        original = deepcopy(dict(value, actions=candidate_copy(action_set),changes=change_set))
        raw = canonical(original)
        validate_saved_plan(original,payload)
        assert canonical(original) == raw
    for action_set, change_set in ((old_actions,changes),(actions,old_changes)):
        with pytest.raises(ValueError, match="saved plan rendered output conflict"):
            validate_saved_plan(dict(value,actions=candidate_copy(action_set),changes=change_set),payload)
    altered = candidate_copy(old_actions)
    altered[0]["basis_ids"] = ["unbound-fixture"]
    with pytest.raises(ValueError, match="saved plan rendered output conflict"):
        validate_saved_plan(dict(value,actions=altered,changes=old_changes),payload)


def test_v4_saved_restriction_replays_original_view_read_only(v4_app, monkeypatch):
    harness, initial, subject = _task43_endpoint(v4_app,"MIT",MIT)
    result = upload(harness,initial,subject,MIT)
    client, app, route, _, root = harness
    question = next(row for row in result["questions"] if row["question_code"] == "OBLIGATION_FULFILLMENT_IN_DELIVERY")
    request = {"binding":result["binding"],"expected_revision":result["revision"],
               "parent_result_id":result["result_id"],"idempotency_key":"task89b-unfulfilled-obligation",
               "question_id":question["question_id"],"question_code":question["question_code"],
               "answer_code":"NOT_FULFILLED","subjects":[subject],"evidence_ids":[]}
    answered = client.post(route+"/answers",json=request)
    assert answered.status_code == 201, answered.text
    restricted = answered.json()["result"]
    p2 = app.state.p2_service
    actual_claims = p2.material_claims
    with monkeypatch.context() as tools:
        # Simulate an object sealed by the former write path using its exact
        # restriction template. The production read below uses the new path.
        tools.setattr(p2,"material_claims",lambda *args, **kwargs: actual_claims(*args,_historical_copy=True))
        saved, context, model, _ = create_analysis(harness,restricted,subject)
    assert "RESTRICTION" in context["claim_states"].values()
    version=restricted["binding"]["assessment_version"]
    new=actual_claims(restricted["binding"]["scan_id"],restricted["binding"]["assessment_id"],restricted["result_id"],version)
    assert new["view_id"] != saved["material_claims_view_id"]
    assert all(not FORBIDDEN.search(item) for claim in new["claims"] for item in claim["conditions"])
    before=database_state(root)
    calls=len(model.generation_bodies)
    read=read_analysis(client,route,saved)
    assert read.status_code == 200 and read.json() == saved
    assert database_state(root) == before and len(model.generation_bodies) == calls

    # Re-seal a mixed-generation claim identifier into an isolated test row.
    # The outer integrity hash alone must not authorize the mismatched context.
    value={key:deepcopy(entry) for key,entry in saved.items() if key not in {"analysis_id","analysis_sha256"}}
    value["material_claims_view_id"]=new["view_id"]
    identity=digest(value)
    tampered=dict(value,analysis_id="p2ai_"+identity,analysis_sha256=identity)
    service=p2.ai_analysis
    raw=canonical(tampered)
    with service.store.connection(write=True) as db:
        db.execute("INSERT INTO ai_objects(id,scan_id,assessment_id,result_id,payload,sha256) VALUES(?,?,?,?,?,?)",
                   (tampered["analysis_id"],restricted["binding"]["scan_id"],restricted["binding"]["assessment_id"],
                    restricted["result_id"],raw,sha256(raw).hexdigest()))
    rejected=read_analysis(client,route,tampered)
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "p2_ai_saved_output_rejected"


USAGE = dict(commercial=True,modified=True,distributed=True,network_service=False,training=False,
             redistributed_assets=False,source_disclosure=False)


@pytest.mark.parametrize("text", [
    "本版保存了分发计划。实际交付情况仍待核实，请核对交付清单。",
    "是否已向他人交付仍待核实，建议核对发行记录。",
    "商业用途仍待确认，需人工核对实际使用和许可证原文。",
])
def test_natural_model_caution_passes_both_prose_guards(text):
    context = {"assessment_id":"TEST_ONLY","state_digest":"a"*64,
               "formal_state":{"dimensions":[{"id":"commercial","status":"unknown"}]},"evidence":[]}
    result = {"assessment_id":"TEST_ONLY","state_digest":"a"*64,"answer":text,"evidence_ids":[]}
    assert validate_formal_answer(json.dumps(result),json.dumps(context))
    validate_usage_prose(text,USAGE)


@pytest.mark.parametrize("text", [
    "本项目是否已交付仍待核实但已经分发。",
    "不能说未被证实已交付。",
    "不能确认已交付但已向他人分发。",
    "所有合规义务已全部完成，当前许可仍待核对。",
])
def test_caution_cannot_cover_affirmations_or_double_negation(text):
    with pytest.raises(ValueError,match="p2_chat_unverified_completion"):
        validate_usage_prose(text,USAGE)


@pytest.mark.parametrize("text", ["目前证据不足。整个项目可以直接商用。","尚待核实。当前禁止商用。",
                                 "所有许可义务已全部履行，许可证仍待核对。","目前证据不足。可放心商用。"])
def test_formal_answer_still_rejects_unfounded_conclusions(text):
    context = {"assessment_id":"TEST_ONLY","state_digest":"a"*64,
               "formal_state":{"dimensions":[{"id":"commercial","status":"unknown"}]},"evidence":[]}
    result = {"assessment_id":"TEST_ONLY","state_digest":"a"*64,"answer":text,"evidence_ids":[]}
    with pytest.raises(ValueError,match="project_contradiction|project_unknown_is_not_prohibition"):
        validate_formal_answer(json.dumps(result),json.dumps(context))


@pytest.mark.parametrize("enabled,code", [(True,"dispatch_profile_mismatch"),(False,"dispatch_profile_disabled")])
def test_retired_ai_descriptor_terminalizes_without_running_new_prompt(tmp_path, monkeypatch, enabled, code):
    registry,store,archive,descriptor,run = _prepared_without_registry(tmp_path,_archive())
    registry.create(run)
    store.promote(descriptor)
    provider = OllamaProvider()
    current = ZipExecutionProfile.from_provider(ai_requested=True,provider=provider,ai_timeout_seconds=10)
    old = "c4ca012d5ee7cc7cd804ccfc4c9375f5a6b9c2a1f800e3c9deadecb62118b096"
    assert current.ai_identity["prompt_schema_digest"] != old
    payload = descriptor.as_payload()
    payload["execution_profile"] = current.as_payload()
    payload["execution_profile"]["ai_identity"] = dict(current.ai_identity,prompt_schema_digest=old)
    candidate = ZipDispatchDescriptor.from_bytes(canonical(payload))
    assert candidate.to_bytes() == canonical(payload)
    assert not candidate.execution_profile.uses_current_prompt
    with pytest.raises(ZipDispatchError,match="dispatch_descriptor_invalid"):
        ZipDispatchDescriptor.from_run(run,candidate.execution_profile)
    forged = deepcopy(payload)
    forged["execution_profile"]["ai_identity"]["prompt_schema_digest"] = "b"*64
    with pytest.raises(ZipDispatchError,match="dispatch_descriptor_invalid"):
        ZipDispatchDescriptor.from_bytes(canonical(forged))
    path=store.dispatch_root/store._descriptor_name(run.id,"ready")
    path.write_bytes(candidate.to_bytes())
    recovery=ZipDispatchStore(store.dispatch_root,store.upload_root,recovery_mode=True)
    builds = []
    def blocked(*args, **kwargs):
        builds.append(True)
        raise AssertionError("Retired prompts cannot reach execution")
    monkeypatch.setattr("app.pipeline.zip_dispatcher.build_local_zip_dependency_plan",blocked)
    dispatcher=ZipDispatcher(registry,recovery,data_dir=tmp_path,workspace_root=_private(tmp_path/"workspaces"),
                             ai_enabled=enabled,ai_provider=provider if enabled else None)
    try:
        dispatcher.start()
        terminal=_wait_terminal(registry,run.id)
        assert terminal.run.status is ScanStatus.FAILED and terminal.run.errors[-1].code == code
        assert not builds
        dispatcher.stop_and_join()
        assert not builds
        assert not archive.exists()
        assert recovery.read(run.id, state="ready") is None
        assert dispatcher.diagnostic_for(run.id) is None
        assert dispatcher.fatal_diagnostic is None
    finally:
        _stop_dispatcher(dispatcher,registry)
