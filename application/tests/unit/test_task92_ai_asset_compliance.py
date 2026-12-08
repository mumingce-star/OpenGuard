from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
import json
import os
import struct

import pytest

from app.ai_asset_facts import read_fact
from app.detectors.local_ai_metadata import MetadataGap, parse_local_metadata
from app.detectors.structured_models import structured_asset_references
from app.ingestion import ZipIngestionService
from app.pipeline.local_zip import _consume_dependencies
from app.security.errors import IngestionSecurityError

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
PROJECT = Path(__file__).resolve().parents[3]
PREFIX = 256 * 1024


def archive(files):
    data = BytesIO()
    with ZipFile(data, "w") as z:
        for name, body in sorted(files.items()):
            z.writestr(name, body)
    data.seek(0)
    return data


def safetensors(fields):
    data = json.dumps({"__metadata__": fields}).encode()
    return struct.pack("<Q", len(data)) + data


def gguf(fields):
    def string(value):
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw
    return (b"GGUF" + struct.pack("<IQQ", 3, 0, len(fields))
            + b"".join(string(k) + struct.pack("<I", 8) + string(v) for k, v in fields.items()))


def private(tmp_path):
    root = tmp_path / "workspaces"
    root.mkdir(mode=0o700)
    return root


def test_prefix_charges_and_reads_only_requested_bytes(tmp_path, monkeypatch):
    content = b"header" + b"x" * (2 * PREFIX)
    real_read = os.read

    def consume(session):
        counts = []
        def logged(fd, count):
            result = real_read(fd, count)
            counts.append(len(result))
            return result
        budget = session.remaining_read_bytes
        with monkeypatch.context() as patch:
            patch.setattr(os, "read", logged)
            prefix = session.read_prefix_bytes("model.safetensors")
        assert prefix == content[:PREFIX]
        assert sum(counts) == PREFIX
        assert session.remaining_read_bytes == budget - PREFIX
        assert session.inventory.entries[0].sha256 == sha256(content).hexdigest()
        return session

    result = ZipIngestionService(private(tmp_path)).ingest_with_consumer(archive({"model.safetensors": content}), consume)
    with pytest.raises(IngestionSecurityError) as error:
        result.consumer_result.read_prefix_bytes("model.safetensors")
    assert error.value.reason == "scan_session_expired"


def test_prefix_rejects_same_size_rewrite_in_place(tmp_path):
    def consume(session):
        descriptor = session._workspace.open_directory(("tree",))
        try:
            fd = os.open("weight.gguf", os.O_WRONLY, dir_fd=descriptor)
            try:
                os.write(fd, b"stuff")
            finally:
                os.close(fd)
        finally:
            os.close(descriptor)
        return session.read_prefix_bytes("weight.gguf")
    with pytest.raises(IngestionSecurityError) as error:
        ZipIngestionService(private(tmp_path)).ingest_with_consumer(archive({"weight.gguf": b"model"}), consume)
    assert error.value.reason == "scan_file_integrity_failed"


@pytest.mark.parametrize("raw,gap", [
    (b"---\nlicense: &known MIT\n---\n", "unsupported_yaml_indirection"),
    (b"---\nlicense: *known\n---\n", "unsupported_yaml_indirection"),
    (b"---\nlicense: !custom MIT\n---\n", "unsupported_yaml_indirection"),
    (b"---\nlicense: MIT\nlicense: Apache-2.0\n---\n", "invalid_card_frontmatter"),
    (b"---\nlicense: MIT\n", "card_frontmatter_truncated"),
])
def test_card_rejects_indirection_and_invalid_structure(raw, gap):
    with pytest.raises(MetadataGap, match=gap):
        parse_local_metadata("MODEL_CARD.md", raw, len(raw))


@pytest.mark.parametrize("file,body,expected", [
    ("MODEL_CARD.md", b"---\nlicense: mit\nbase_model: ['org/base', org/other]\ndatasets:\n- org/corpus\n---\n",
        {("license", "mit"), ("base_model", "org/base"), ("base_model", "org/other"), ("datasets", "org/corpus")}),
    ("adapter_config.json", b'{"base_model_name_or_path":"org/base","license":"MIT"}',
        {("license", "MIT"), ("base_model", "org/base")}),
    ("tokenizer_config.json", b'{"tokenizer_class":"Tokenizer","license":"MIT"}',
        {("tokenizer_class", "Tokenizer"), ("license", "MIT")}),
    ("config.json", b'{"model_type":"example","license":"MIT"}', {("model_type", "example"), ("license", "MIT")}),
    ("Modelfile", b'FROM org/base\nLICENSE MIT\nPARAMETER temperature 0.3\n',
        {("base_model", "org/base"), ("license", "MIT"), ("parameter", "temperature 0.3")}),
    ("croissant.json", b'{"@type":"Dataset","name":"Sample","license":{"@id":"https://creativecommons.org/licenses/by/4.0/"}}',
        {("name", "Sample"), ("license", "https://creativecommons.org/licenses/by/4.0/")}),
    ("dataset_infos.json", b'{"default":{"license":"MIT"}}', {("license", "MIT")}),
    ("dataset_dict.json", b'{"license":"MIT"}', {("license", "MIT")}),
    ("model.safetensors", safetensors({"license": "MIT", "base_model": "org/base"}),
        {("license", "MIT"), ("base_model", "org/base")}),
    ("model.gguf", gguf({"general.name": "tiny", "general.license": "MIT", "general.base_model.0.name": "org/base"}),
        {("name", "tiny"), ("license", "MIT"), ("base_model", "org/base")}),
])
def test_bounded_metadata_sources(file, body, expected):
    meta = parse_local_metadata(file, body, len(body))
    assert {(f.name, f.value) for f in meta.fields} >= expected
    assert all(f.pointer for f in meta.fields)


@pytest.mark.parametrize("file,body,code", [
    ("model.safetensors", struct.pack("<Q", PREFIX + 1), "weight_header_limit"),
    ("model.safetensors", struct.pack("<Q", 25) + b'{}', "weight_header_truncated"),
    ("model.gguf", struct.pack("<4sIQQ", b"GGUF", 3, 0, 1025), "gguf_key_limit"),
    ("model.gguf", gguf({"general.name": "x" * 4097}), "gguf_value_limit"),
    ("model.gguf", gguf({"general.license": "MIT"})[:-1], "weight_header_truncated"),
])
def test_binary_header_limits(file, body, code):
    with pytest.raises(MetadataGap, match=code):
        parse_local_metadata(file, body, len(body))


def test_opaque_models_use_inventory_without_opening_payload(tmp_path, monkeypatch):
    files = {"models/example.pt": b"opaque-test-weight", "models/example.onnx": b"opaque-test-data"}
    def consume(session):
        def reject(*_args, **_kwargs):
            raise AssertionError("opaque weight reached the prefix reader")
        with monkeypatch.context() as patch:
            patch.setattr(type(session), "read_prefix_bytes", reject)
            result = _consume_dependencies(session, lambda: NOW)
        return result.ai_scan
    result = ZipIngestionService(private(tmp_path)).ingest_with_consumer(archive(files), consume)
    asset, = result.consumer_result.assets
    assert asset.asset_type == "model"
    saved = {ev.locator: (ev.content_hash.value, read_fact(ev)["value"]) for ev in result.consumer_result.evidence}
    assert saved == {name: (sha256(body).hexdigest(), len(body)) for name, body in files.items()}


def test_static_sdk_references_maintain_import_and_shadow_boundaries():
    src = """import vllm
import ollama
from diffusers import DiffusionPipeline
from peft import PeftModel
from modelscope import MsDataset
from huggingface_hub import snapshot_download
vllm.LLM('owner/one')
ollama.chat(model='local-model')
DiffusionPipeline.from_pretrained('owner/diffusion')
PeftModel.from_pretrained('owner/adapter')
MsDataset.load('owner/data')
snapshot_download('owner/hub-data', repo_type='dataset')
ollama.chat(model='/private/temporary/model')
"""
    refs = list(structured_asset_references("runner.py", src))
    assert {(r[0],r[2]) for r in refs} == {
        ("model","owner/one"),("model","local-model"),("model","owner/diffusion"),
        ("model","owner/adapter"),("dataset","owner/data"),("dataset","owner/hub-data"),
    }
    assert not list(structured_asset_references("other.py", "import vllm\nvllm=object()\nvllm.LLM('owner/no')\n"))


def test_ai_catalog_exact_twenty_and_source_digests():
    from app.ai_asset_rules import RULE_PATH, CLAUSE_KEYS, rule_directory
    catalog = rule_directory()
    assert len(catalog["rules"]) == len({r["id"] for r in catalog["rules"]}) == 20
    canonical = json.dumps(catalog["rules"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    assert catalog["rules_sha256"] == sha256(canonical).hexdigest()
    assert catalog["file_sha256"] == sha256(RULE_PATH.read_bytes()).hexdigest()
    assert all(set(row["clauses"]) == set(CLAUSE_KEYS) for row in catalog["rules"])


@pytest.mark.parametrize("identifier", ["CC-BY-ND-4.0", "ODC-By-1.0", "llama3", "Meta-Llama-3",
                                         "Llama-3.1-Community-extra", "none", None])
def test_unknown_licences_hold_for_review(identifier):
    from app.ai_asset_rules import evaluate_ai_license
    from app.domain.usage import UsageDeclaration
    result = evaluate_ai_license(identifier, UsageDeclaration(commercial=True))
    assert (result["resolved_license"], result["risk_level"],result["rules_matched"]) == ("UNKNOWN","review_required",None)


def test_usage_risk_distinguishes_unknown_commercial_training_and_distribution():
    from app.ai_asset_rules import evaluate_ai_license
    from app.domain.usage import UsageDeclaration
    lookup = lambda i, **usage: evaluate_ai_license(i, UsageDeclaration(**usage))
    assert lookup("cc-by-nc-4.0",commercial=True)["risk_level"] == "high"
    assert lookup("cc-by-nc-4.0")["risk_level"] == "review_required"
    assert lookup("qwen-research",commercial=True)["risk_level"] == "high"
    assert lookup("cc-by-nc-4.0",commercial=False)["risk_level"] == "low"
    l2 = lookup("llama2",training=True,distributed=True)
    assert l2["risk_level"] == "high" and "Built with Llama" not in str(l2)
    for version in ("3.1","3.2","3.3"):
        result = lookup("llama"+version,training=True,redistributed_assets=True)
        assert result["risk_level"] == "review_required"
        assert result["rules_matched"]["derivative_and_retraining"]["condition"] == "distribution_naming_condition"
        assert "Built with Llama" in str(result) and "命名前缀" in str(result)
    l32 = lookup("llama3.2",training=True)
    assert "欧盟" in l32["rules_matched"]["scale_or_gating_conditions"]["note"]
    assert "欧盟" in l32["rules_matched"]["use_restrictions_rail_aup"]["note"]
    for i in ("CC-BY-SA-4.0","CDLA-Sharing-1.0","ODbL-1.0"):
        assert lookup(i,redistributed_assets=True)["rules_matched"]["redistribution_share_alike"]["condition"] == "share_alike"


def asset_repository():
    return {
        "base/MODEL_CARD.md": b"---\nmodel_id: org/base\nlicense: llama3.1\n---\n",
        "base/config.json": b'{"model_type":"test_transformer","license":"llama-3.1"}',
        "adapt/MODEL_CARD.md": b"---\nmodel_id: org/adapter\nlicense: MIT\nbase_model: org/base\ndatasets: [org/corpus]\n---\n",
        "adapt/adapter_config.json": b'{"base_model_name_or_path":"org/base","peft_type":"LORA"}',
        "adapt/lora.safetensors": safetensors({"license": "mit", "base_model": "org/base"}),
        "data/DATASET_CARD.md": b"---\ndataset_id: org/corpus\nlicense: cc-by-nc-4.0\n---\n",
        "data/croissant.json": b'{"@type":"Dataset","name":"org/corpus","license":"https://creativecommons.org/licenses/by-nc/4.0/"}',
        "mixed/MODEL_CARD.md": b"---\nmodel_id: org/mixed\nlicense: apache-2.0\n---\n",
        "mixed/LICENSE": b"SPDX-License-Identifier: CC-BY-NC-4.0\n",
        "mixed/weights.gguf": gguf({"general.name":"org/mixed","general.license":"llama3.1"}),
        "consumer.py": b"from transformers import AutoModel\nAutoModel.from_pretrained('meta-llama/Llama-3.1-8B')\n",
    }


def scanned(tmp_path, files, usage=None):
    from app.headless_scan import scan_target
    root = tmp_path / "offline-scan.zip"
    root.write_bytes(archive(files).getvalue())
    return scan_target(root, usage=usage or {}, package_root=PROJECT).run


def test_local_conflict_and_only_explicit_lineage_survive_scan_persistence(tmp_path):
    from app.ai_compliance import build_ai_compliance
    run = scanned(tmp_path, asset_repository(), {"commercial": True, "training": True})
    report = build_ai_compliance(run)
    by_name = {a["name"]:a for a in report["assets"]}
    assert report["summary"]["license_conflicts"] == 1
    assert report["summary"]["lineage_mismatches"] == 2
    assert report["summary"]["high_risk_assets"] == 3
    assert by_name["org/base"]["resolved_license"] == "Llama-3.1-Community"
    assert len(by_name["org/base"]["license_claims"]) == 2
    mismatch = by_name["org/mixed"]["conflicts"][0]
    assert mismatch["code"] == "AI_LICENSE_CONFLICT" and mismatch["non_waivable"]
    assert {x["license_id"] for x in mismatch["parties"]} == {"Apache-2.0","CC-BY-NC-4.0","Llama-3.1-Community"}
    assert {x["locator"] for x in mismatch["parties"]} == {"mixed/MODEL_CARD.md","mixed/LICENSE","mixed/weights.gguf"}
    assert {(e["kind"],e["target_ref"]) for e in report["lineage_edges"]} == {
        ("derived_from","org/base"),("trained_on","org/corpus")}
    assert all(e["target_asset_id"] and e["evidence_ids"] for e in report["lineage_edges"])
    assert by_name["meta-llama/Llama-3.1-8B"]["resolved_license"] == "UNKNOWN"
    assert by_name["meta-llama/Llama-3.1-8B"]["lineage_status"] == "undeclared"
    assert {"AI_LICENSE_CONFLICT","AI_LINEAGE_LICENSE_MISMATCH"} <= {f.rule_id for f in run.findings}


def test_scope_and_unresolved_base_require_explicit_identity(tmp_path):
    from app.ai_compliance import build_ai_compliance
    run = scanned(tmp_path, {
        "left/MODEL_CARD.md": b"---\nmodel_id: example/known\nlicense: MIT\nbase_model: org/missing\n---\n",
        "right/MODEL_CARD.md": b"---\nmodel_id: org/missing-other\nlicense: llama2\n---\n",
        "LICENSE": b"Apache-2.0\n",
    })
    report = build_ai_compliance(run)
    edge, = report["lineage_edges"]
    assert edge["target_asset_id"] is None and edge["target_ref"] == "org/missing"
    assert not report["lineage_mismatches"]
    assert all(claim["locator"] != "LICENSE" for row in report["assets"] for claim in row["license_claims"])


from test_task86_workbench_backend import ORIGIN, _register, _upload, gateway

CATALOG = "/api/v1/rules/ai-licenses"
RESOLVE = CATALOG + "/resolve"


def test_api_account_boundary_validates_sizes_filters_and_csrf(gateway):
    from fastapi.testclient import TestClient
    client, gateway_app = gateway
    assert client.get(CATALOG).status_code == 401
    _register(client, "task92-review-fixture")
    path = _upload(client, asset_repository(), usage={"commercial":True,"training":True})
    response = client.get(path + "/ai-compliance", params={"risk_level":"high","limit":2})
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    value = response.json()
    assert value["schema_version"] == "openguard-ai-compliance/1"
    assert value["filtered_total"] == 3 and len(value["assets"]) == 2
    assert value["summary"]["total_assets"] == 5
    assert client.get(path + "/ai-compliance?limit=101").status_code == 400
    assert client.get(path + "/ai-compliance?asset_type=api").status_code == 400
    assert client.get(path + "/ai-compliance?limit=1&limit=2").status_code == 400
    assert client.get(CATALOG).json()["total_rules"] == 20
    payload = {"license":"cc-by-nc-4.0","usage":{"commercial":True}}
    assert client.post(RESOLVE, json=payload, headers={"x-csrf-token":"bad"}).status_code == 403
    assert client.post(RESOLVE, json=payload, headers={"origin":"https://external.invalid"}).status_code == 403
    assert client.post(RESOLVE, json={"license":"mit","usage":{"training":"true"}}).status_code == 422
    assert client.post(RESOLVE, content=b'{"license":"mit","license":"cc-by-4.0"}',
                       headers={"content-type":"application/json"}).status_code == 422
    assert client.post(RESOLVE, json={"license":"x" * 9000}).status_code == 413
    assert client.post(RESOLVE,json=payload).json()["risk_level"] == "high"
    with TestClient(gateway_app, base_url=ORIGIN) as peer:
        _register(peer, "task92-peer-fixture")
        assert peer.get(path + "/ai-compliance").status_code == 404


def test_resolver_limits_per_account_without_persisting_results(gateway,monkeypatch):
    from app.api import ai_compliance as api
    from fastapi.testclient import TestClient
    monkeypatch.setattr(api, "AI_RESOLVE_LIMIT", 2)
    client, gateway_app = gateway
    _register(client, "task92-limit-fixture")
    responses = [client.post(RESOLVE, json={"license":"MIT"}) for _ in range(3)]
    assert [r.status_code for r in responses] == [200,200,429]
    assert responses[-1].json()["error"]["code"] == "ai_compliance_rate_limited"
    with TestClient(gateway_app, base_url=ORIGIN) as other:
        _register(other, "task92-other-fixture")
        assert other.post(RESOLVE, json={"license":"MIT"}).status_code == 200


def test_remote_profile_observations_are_labeled_and_offline_result_stays_unknown(gateway,monkeypatch):
    from app.p1.profile import ProfileService
    client, _ = gateway
    _register(client, "task92-observation-fixture")
    path = _upload(client, asset_repository())
    baseline = client.get(path+"/ai-compliance",params={"q":"Llama-3.1-8B"}).json()
    original = ProfileService.get
    def stored_profile(service, scan, asset):
        result = original(service, scan, asset)
        result["metadata_observations"] = [{"observation_id":"obs_example", "declared_license":"MIT"}]
        return result
    monkeypatch.setattr(ProfileService, "get", stored_profile)
    actual = client.get(path+"/ai-compliance",params={"q":"Llama-3.1-8B"}).json()
    before, = baseline["assets"]
    after, = actual["assets"]
    assert actual["summary"] == baseline["summary"]
    assert (after["risk_level"],after["resolved_license"]) == (before["risk_level"],"UNKNOWN")
    assert after["license_claims"] == before["license_claims"] == []
    observation, = after["remote_unverified_observations"]
    assert observation["label"] == "远端观测声明（待核验）"
    assert observation["observation"]["declared_license"] == "MIT"


@pytest.mark.parametrize("format",["cyclonedx","spdx"])
def test_ai_bom_schema_and_native_lossless_edges(tmp_path,format):
    from app.ai_bom import LICENSE, LINEAGE, TYPE
    from app.ai_compliance import build_ai_compliance
    from app.sbom_export import export_sbom
    from app.scanners.dependency_observations import parse_cyclonedx_json,parse_spdx_json
    run = scanned(tmp_path, asset_repository())
    raw = export_sbom(run,format,tool_version="3.3.0")
    assert raw == export_sbom(run,format,tool_version="3.3.0")
    data = json.loads(raw)
    parser = parse_cyclonedx_json if format=="cyclonedx" else parse_spdx_json
    result=parser(raw)
    ai={node.name:dict(node.metadata) for node in result.nodes if TYPE in dict(node.metadata)}
    assert ai["org/corpus"][TYPE]=="dataset" and ai["org/adapter"][TYPE]=="model"
    assert ai["org/base"][LICENSE]=="Llama-3.1-Community"
    assert LICENSE not in ai["org/mixed"]
    links=json.loads(ai["org/adapter"][LINEAGE])
    assert {row["kind"] for row in links}=={"derived_from","trained_on"}
    assert all(row["target_id"] for row in links)
    assert not {g.code for g in result.gaps} - {"component_locations_not_verified","version_missing","dependency_graph_not_provided"}
    if format=="spdx":
        assert all(row["primaryPackagePurpose"]=="OTHER" for row in data["packages"])
        custom=next(row for row in data["packages"] if row["name"]=="org/base")
        assert custom["licenseDeclared"]=="NOASSERTION"
        for wrong in ("MODEL","DATA"):
            custom["primaryPackagePurpose"]=wrong
            with pytest.raises(ValueError,match="invalid_spdx_package_purpose"):
                parser(json.dumps(data).encode())
    else:
        assert {"machine-learning-model","data"} <= {row["type"] for row in data["components"]}
    source = "demo.cdx.json" if format=="cyclonedx" else "demo.spdx.json"
    round_dir=tmp_path/"report"
    round_dir.mkdir()
    imported=scanned(round_dir,{source:raw})
    report=build_ai_compliance(imported)
    recovered={asset["name"]:asset for asset in report["assets"]}
    assert set(recovered)==set(ai)
    assert recovered["org/base"]["resolved_license"]=="UNKNOWN"
    assert any(e.get("observed_value")=="Llama-3.1-Community" for e in recovered["org/base"]["evidence"])
    assert not any(component.name=="org/base" for component in imported.components)


def policy_sample():
    return {
        "schema_version":"openguard-policy/1","policy_id":"workbench","name":"Workbench","version":"1",
        "rules":[],
        "ai_asset_rules":[
            {"rule_id":"non-commercial","risk_tags":["non_commercial"],"action":"deny","rationale":"核对商用与原文。"},
            {"rule_id":"broad-conflict-allow","risk_tags":["ai_license_conflict"],"action":"allow","rationale":"合成规则。"},
            {"rule_id":"permissive-weight","license_ids":["MIT"],"action":"allow","rationale":"登记审批范围。"},
        ],
    }


def test_task92_policy_and_cli_baseline_keep_software_contract(tmp_path):
    from app.baseline_diff import attach_baseline_diff, incremental_gate
    from app.baseline_input import load_baseline_report
    from app.headless_scan_report import build_report
    from app.headless_scan_sarif import render_sarif
    from app.policy.models import OrganizationPolicyDocument, load_policy_document, is_non_waivable_rule
    before=policy_sample()
    before.pop("ai_asset_rules")
    prior=OrganizationPolicyDocument.model_validate(before)
    assert "ai_asset_rules" not in prior.model_dump(mode="json")
    supplied=load_policy_document(json.dumps(policy_sample()).encode())
    assert is_non_waivable_rule("AI_LICENSE_CONFLICT")
    assert is_non_waivable_rule("ai_license_conflict")
    run=scanned(tmp_path,asset_repository(),{"commercial":True})
    options = {"input_kind":"zip","input_name":"fixture.zip","input_sha256":run.provenance.input_digest.value,
               "excluded_dirs":[],"usage":{"commercial":True},"license_files":{},"fail_on":("policy","conflict")}
    doc=build_report(run,organization_policy=supplied,**options)
    old=build_report(run,organization_policy=prior,**options)
    assert "ai_asset_decisions" not in old["policy_evaluation"]
    assert doc["policy_evaluation"]["overall_decision"]=="BLOCKED"
    by_name={row["name"]:row for row in doc["policy_evaluation"]["ai_asset_decisions"]}
    assert by_name["org/corpus"]["decision"]=="BLOCKED"
    assert by_name["org/mixed"]["block_codes"]==["AI_LICENSE_CONFLICT"]
    assert by_name["org/mixed"]["waivable"] is False
    assert doc["policy"]["triggered"]==["conflict","policy"]
    validated=load_baseline_report(json.dumps(doc,ensure_ascii=False).encode())
    assert validated==doc
    delta=attach_baseline_diff(doc,validated)["baseline_diff"]
    assert incremental_gate(validated,doc,delta)["triggered"]==[]
    sarif=json.loads(render_sarif(doc))
    found={row["ruleId"]:row for row in sarif["runs"][0]["results"]}
    assert {"AI_LICENSE_CONFLICT","AI_LICENSE_HIGH_RISK","AI_LINEAGE_LICENSE_MISMATCH","AI_LICENSE_UNDECLARED"} <= found.keys()
    loc=found["AI_LICENSE_CONFLICT"]["locations"]
    assert all(not row["physicalLocation"]["artifactLocation"]["uri"].startswith("/") for row in loc)
    assert any(row["physicalLocation"].get("region",{}).get("startLine")==3 for row in loc)


def test_frozen_software_bom_bytes_without_ai_assets(tmp_path):
    from zipfile import ZipInfo
    from app.headless_scan import scan_target
    from app.sbom_export import export_sbom
    path=tmp_path/"pure-software.zip"
    with ZipFile(path,"w") as z:
        z.writestr(ZipInfo("package.json",(2026,12,8,0,0,0)),
                   '{"name":"software-only","version":"1.0.0","license":"MIT","dependencies":{"example-dependency":"1.0.0"}}')
    run=scan_target(path,usage={},package_root=PROJECT).run
    run=run.model_copy(update={"created_at":NOW,"started_at":NOW,"finished_at":NOW})
    assert not run.ai_assets
    frozen={
        "cyclonedx":"618e49268bd451070dc072e16c6239e46062089f674da493482748adced4ddca",
        "spdx":"a2a9724c558c4c119078f1464a97a20c595569ad60be9ba35fa4089f2c2ee204",
    }
    for kind,anchor in frozen.items():
        observed=export_sbom(run,kind,tool_version="3.3.0",scan_mode="monorepo")
        assert sha256(observed).hexdigest()==anchor


def test_cli_ai_summary_and_incremental_output_formats(tmp_path):
    import subprocess
    import sys
    path=tmp_path/"task92-cli-fixture.zip"
    path.write_bytes(archive(asset_repository()).getvalue())
    def cli(*args):
        return subprocess.run([sys.executable,"-B",str(PROJECT/"openguard.py"),"scan",str(path),*args],
                              cwd=tmp_path,capture_output=True,timeout=60)
    first=cli("--format","json","--usage","commercial,training,redistributed_assets","--fail-on","conflict")
    assert first.returncode==1 and not first.stderr
    report=json.loads(first.stdout)
    assert report["ai_compliance"]["usage"]=={"commercial":True,"training":True,"redistributed_assets":True,"distributed":None}
    assert report["schema_version"]=="openguard-cli-scan/3" and report["policy"]["triggered"]==["conflict"]
    previous=tmp_path/"previous.json"
    previous.write_bytes(first.stdout)
    delta=cli("--format","sarif","--usage","commercial,training,redistributed_assets","--fail-on","conflict","--baseline",str(previous))
    assert delta.returncode==0 and not delta.stderr
    findings=json.loads(delta.stdout)["runs"][0]["results"]
    assert any(row["ruleId"]=="AI_LICENSE_CONFLICT" and row["baselineState"]=="unchanged" for row in findings)
    default=cli("--format","json")
    assert default.returncode==0 and json.loads(default.stdout)["ai_compliance"]["usage"]["commercial"] is None


def test_task92_live_asgi_capture(gateway):
    client,_=gateway
    _register(client,"task92-capture-fixture")
    policy=client.post("/api/v1/policies",json={"policy":policy_sample(),"created_by":"Fixture Operator","activate":True})
    assert policy.status_code==201
    path=_upload(client,asset_repository(),usage={"commercial":True,"training":True,"distributed":True})
    software=_upload(client,{"package.json":b'{"name":"software-only","version":"1.0.0","license":"MIT"}'},name="software-only.zip")
    responses={}
    def record(label,method,url,*,query=None,payload=None,code=200):
        kwargs={"params":query} if query else {}
        if payload is not None:
            kwargs["json"]=payload
        res=client.request(method,url,**kwargs)
        assert res.status_code==code, (label,res.status_code,res.text)
        data=res.json()
        responses[label]={"method":method,"path":url,"query":query or {},"status":res.status_code,
            "headers":{k:v for k,v in res.headers.items() if k in {"cache-control","content-type","content-digest","etag"}},
            "body":data}
        return data
    overview=record("local_ai_overview","GET",path+"/ai-compliance")
    assert overview["summary"]=={"total_assets":5,"assets_with_license":3,"license_conflicts":1,
            "undeclared_licenses":1,"lineage_mismatches":2,"high_risk_assets":3,"assets_with_coverage_gaps":0}
    record("dataset_page","GET",path+"/ai-compliance",query={"asset_type":"dataset","limit":1})
    record("high_risk_page","GET",path+"/ai-compliance",query={"risk_level":"high","offset":1,"limit":2})
    catalog=record("license_catalog","GET",CATALOG)
    assert catalog["total_rules"]==20
    record("resolve_llama2_use","POST",RESOLVE,payload={"license":"llama2","usage":{"training":True}})
    record("resolve_llama32_use","POST",RESOLVE,payload={"license":"llama3.2","usage":{"training":True,"distributed":True}})
    record("resolve_unsupported","POST",RESOLVE,payload={"license":"CC-BY-ND-4.0"})
    evaluation=record("organization_policy_evaluation","GET",path+"/policy-evaluation")
    assert evaluation["overall_decision"]=="BLOCKED"
    assert any("AI_LICENSE_CONFLICT" in row["block_codes"] for row in evaluation["ai_asset_decisions"])
    for format in ("cyclonedx","spdx"):
        record("ai_bom_"+format,"GET",path+"/sbom",query={"format":format})
        record("software_bom_"+format,"GET",software+"/sbom",query={"format":format})
    record("ai_sarif","GET",path+"/sarif")
    assert record("software_only_overview","GET",software+"/ai-compliance")["summary"]["total_assets"]==0
    assert "ai_asset_decisions" not in record("software_only_policy","GET",software+"/policy-evaluation")
    if destination := os.environ.get("OPENGUARD_TASK92_CAPTURE"):
        path=Path(destination)
        payload={"schema_version":"openguard-task92-asgi-capture/1","data_scope":"TEST_ONLY",
                 "transport":"LocalAccountGateway ASGI","responses":responses}
        with path.open("x",encoding="utf-8",newline="\n") as stream:
            json.dump(payload,stream,ensure_ascii=False,sort_keys=True,indent=2)
            stream.write("\n")
