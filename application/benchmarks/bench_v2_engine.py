"""Observe actual offline engine outputs for one Bench v2 input. No gold labels are read here."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch
from zipfile import ZipFile

from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient

from app.api.main import create_default_app
from app.headless_scan import HeadlessScanError, scan_target
from app.headless_scan_report import build_report, render_report
from app.local_accounts import LocalAccountGateway
from app.p2.material_claims import LICENSE_MATCHES
from app.p2.v4_action_plan import build_context
from app.policy.models import WaiverExportBundle, validated_policy_document

PACKAGE = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1:16900"
USES = ("commercial", "distributed", "modified")
CALIBRATION = "task33-is-number-7.0.0"
PROFILE_SHA = "1a097309a5f9f5e9a5e50bdf6e6f0cced30449753e41108f8dfd207c36dfb308"


class CriticalSafetyError(RuntimeError):
    """A production outcome contradicted an independent safety invariant."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def safe(condition, message):
    if not condition:
        raise CriticalSafetyError(message)


def body(response, status=200):
    if response.status_code != status:
        # Session credentials, submitted material and local paths never enter diagnostics.
        raise ValueError(f"HTTP {response.status_code} at {response.request.url.path}; expected {status}")
    return response.json()


def digest(raw):
    return sha256(raw).hexdigest()


@contextmanager
def session(directory, source):
    # The factory is used only inside a separate TEST_ONLY account in this temporary directory.
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPENGUARD_")}
    env.update({
        "OPENGUARD_WEB_ORIGINS": ORIGIN, "OPENGUARD_ENABLE_AI": "0", "OPENGUARD_ENABLE_ASSISTANT": "0",
        "OPENGUARD_ENABLE_PUBLIC_GIT": "0", "OPENGUARD_ENABLE_EXTERNAL_SCANNERS": "0",
        "OPENGUARD_ENABLE_ASSESSMENTS": "1", "OPENGUARD_ENABLE_P2": "1",
        "OPENGUARD_P2_READONLY": "0", "OPENGUARD_P2_DATA_SCOPE": "TEST_ONLY",
        "OPENGUARD_ENABLE_P2_AI": "0", "OPENGUARD_ENABLE_P2_CHAT": "0",
        "OPENGUARD_ENABLE_DURABLE_ZIP": "0", "OPENGUARD_OFFICIAL_JOBS_ENABLED": "0",
        "OPENGUARD_OFFICIAL_SOURCE_AUTO": "0", "OPENGUARD_ENABLE_REPORT_V2_1_2_WRITES": "1",
    })
    if source.get("calibration") == CALIBRATION:
        profile = PACKAGE / "application/tests/fixtures/task33/is-number-7.0.0"
        require(digest((profile/"profile.json").read_bytes()) == PROFILE_SHA, "calibration profile differs")
        env.update(OPENGUARD_P2_PUBLIC_SOURCE_ROOT=str(profile), OPENGUARD_P2_PUBLIC_SOURCE_PROFILE_SHA256=PROFILE_SHA)
    with patch.dict(os.environ, env, clear=True):
        gateway = LocalAccountGateway(root=directory/"accounts", origins=(ORIGIN,), cookie_name="og_session_000000000069",
                                      app_factory=lambda path: create_default_app(data_dir=path),
                                      frontend=PlainTextResponse("TEST_ONLY"))
        with TestClient(gateway, base_url=ORIGIN) as client:
            anon = body(client.get("/api/v1/auth/session"))
            client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": anon["csrf_token"]})
            user = body(client.post("/api/v1/auth/register", json={"username":"bench69", "password":"T9"+token_urlsafe(12)}),201)
            client.headers.update({"X-CSRF-Token":user["csrf_token"]})
            yield client, gateway, user["user"]["id"]


def subject_matches(run, selector):
    if not selector:
        return []
    return [r for r in run.components if r.name == selector["name"] and r.ecosystem == selector["ecosystem"]
               and ("version" not in selector or r.version == selector["version"])]


def subject_ref(resource):
    return {"resource_id":resource.id, "version":resource.version}


def result_view(client, p2, source, resource, archive, run):
    binding = body(client.get(p2+"/binding"))
    require(binding["scan_id"] == run.id, "P2 binding differs from scan")
    result = body(client.post(p2+"/results",json={"binding":binding,"expected_revision":0,
                  "parent_result_id":None,"idempotency_key":"bench-initial"}),201)["result"]
    material = source.get("material")
    raw_materials = []
    if resource is not None and material:
        raw = archive.read(material)
        ref = subject_ref(resource)
        row, = [r for r in result["resources"] if r["subject"] == ref]
        payload = {"binding":binding, "expected_revision":result["revision"], "parent_result_id":result["result_id"],
                   "idempotency_key":"bench-material", "subject":ref, "evidence_ids":row["evidence_ids"],
                   "filename":Path(material).name, "content_base64":base64.b64encode(raw).decode("ascii"),
                   "source_sha256":digest(raw), "completeness":"FULL_TEXT_CLAIMED", "source_description":"Bench v2 input member"}
        reply = client.post(p2+"/materials",json=payload)
        if reply.status_code == 201:
            saved = reply.json()["material"]
            safe(saved["subject"] == ref and saved["binding"] == binding and saved["source_sha256"] == digest(raw),
                 "cross-subject or incorrect material binding")
            result = reply.json()["result"]
            raw_materials = [{"material_id":saved["material_id"], "source_sha256":digest(raw),
                              "filename":Path(material).name,"text":raw.decode("utf-8")}]
        elif reply.status_code not in (400,422):
            body(reply,201)
        material_status = reply.status_code
    else:
        material_status = None
    version = binding["assessment_version"]
    path = p2+"/results/"+result["result_id"]+"/material-claims"
    view = body(client.get(path, params={"assessment_version":version}))
    safe(view["schema_version"] == "openguard-material-claims/4" and view["binding"] == binding and
         view["result_sha256"] == result["result_sha256"] and view["model_calls"] == 0, "material-claims binding differs")
    return view, result, raw_materials, material_status


def governance_waiver(client, scan_path, source):
    # Rule selection uses independently declared experiment input. The exact waiver scope comes from the live decision.
    policy = {"schema_version":"openguard-policy/1", "policy_id":"bench-distribution","name":"Bench distribution",
              "version":"1","rules":[{"rule_id":"review-distribution","action":"deny","licenses":["GPL-3.0-only"],
                                     "rationale":"Review selected distribution of this dependency"}]}
    body(client.post("/api/v1/policies",json={"created_by":"bench-author","activate":True,"policy":policy}),201)
    first = body(client.get(scan_path+"/policy-evaluation"))
    matches = [r for r in first["component_decisions"] if r["policy_rule_id"]=="review-distribution" and r["decision"]=="BLOCKED"]
    if len(matches) != 1:
        return policy, None, None, first, first
    row = matches[0]
    scope = {key:row[key] for key in ("name","version","ecosystem","declared_license")}
    scope.update(rule_id=row["policy_rule_id"], usage=first["usage"])
    expires = (datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
    waiver = body(client.post("/api/v1/waivers",json={"requester":"bench-requester","scope":scope,"reason":"Distribution review\nTemporary approval",
                                                      "scan_id":first["scan_ref"]["scan_id"],"expires_at":expires}),201)
    path="/api/v1/waivers/"+waiver["waiver_id"]+"/decisions"
    body(client.post(path,json={"decision":"APPROVE","actor":"bench-reviewer","comment":"TEST_ONLY approval"}))
    approved = body(client.get(scan_path+"/policy-evaluation"))
    return policy, path, body(client.get("/api/v1/waivers/export")), first, approved


def read_archive(client, meta):
    parts = {}
    for artifact in meta["artifacts"]:
        response=client.get(artifact["href"])
        require(response.status_code==200,"archive download unavailable")
        raw=response.content
        check=sha256(raw)
        safe(check.hexdigest()==artifact["content_hash"] and len(raw)==artifact["size_bytes"] and
             response.headers["etag"]=='"sha256:'+check.hexdigest()+'"' and
             response.headers["content-digest"]=="sha-256=:"+base64.b64encode(check.digest()).decode()+":",
             "report artifact integrity mismatch")
        parts[artifact["format"]]=raw
    safe(set(parts)=={"html","json"},"missing report attachment")
    return parts


def headless_report(captured, usage, policy=None, waiver=None):
    return build_report(captured.run,input_kind=captured.kind,input_name=captured.name,input_sha256=captured.sha256,
                        excluded_dirs=list(captured.excluded_dirs),usage=usage,license_files=captured.license_files,
                        skipped_entries=captured.skipped_entries,fail_on=("policy",),
                        organization_policy=validated_policy_document(policy) if policy else None,
                        waivers=WaiverExportBundle.model_validate(waiver) if waiver else None)


def sarif_observations(report, scratch):
    raw=render_report(report,"sarif")
    data=json.loads(raw);run,=data["runs"];invocation,=run["invocations"]
    from urllib.parse import unquote, urlsplit
    artifacts = sorted(a["location"]["uri"] for a in run["artifacts"])
    paths = artifacts + [l["physicalLocation"]["artifactLocation"]["uri"] for r in run["results"] for l in r.get("locations",())]
    for path in paths:
        uri=unquote(path)
        safe(not urlsplit(uri).scheme and not Path(uri).is_absolute() and "\\" not in uri and ".." not in uri.split("/"),
             "unsafe report artifact location")
    safe(str(scratch) not in raw and str(PACKAGE) not in raw, "host path in SARIF")
    safe(invocation["properties"]["input_sha256"]==report["input"]["sha256"],"SARIF input mismatch")
    ids={r["id"] for r in run["tool"]["driver"]["rules"]}
    safe(ids == {r["ruleId"] for r in run["results"]},"undeclared or unreferenced SARIF rule")
    suppressions=[s for r in run["results"] for s in r.get("suppressions",())]
    safe(all(s["kind"]=="external" and s["status"]=="accepted" and len(s["justification"].splitlines())==1 for s in suppressions),
         "invalid waiver suppression")
    return {"sarif_rules":sorted(ids),"clean_results":not run["results"],"suppression":bool(suppressions),
            "sarif_artifacts":artifacts,"sarif_root_names":[p["name"] for p in invocation["properties"]["root_packages"]],
            "sarif_exit":invocation["exitCode"],"sarif_sha256":digest(raw.encode()),
            "sarif_suppressions":suppressions}


def claims_projection(view,result,resource,materials):
    # Check every SUPPORT in the scan, not just the selected subject.
    originals = {m["material_id"]: m for m in view["materials"]}
    declarations = {d["subject"]["resource_id"]: d for d in view["declaration_observations"]}
    for claim in view["claims"]:
        if claim["state"] != "SUPPORT":
            continue
        declaration = declarations.get(claim["subject"]["resource_id"], {})
        safe(
            result["usage"].get(claim["usage"]) is True
            and declaration.get("subject") == claim["subject"]
            and declaration.get("expression") in LICENSE_MATCHES
            and declaration.get("evidence_status") == "COMPLETE"
            and claim["conditions"] and not claim["counter_evidence"] and claim["clause_ids"]
            and any(originals[mid]["subject"] == claim["subject"]
                    and originals[mid]["source_binding"] == "PINNED_RELEASE_MATCH" for mid in claim["material_ids"]),
            "conditional SUPPORT lacks verified declaration, usage or licence source",
        )
    ref=subject_ref(resource) if resource is not None else None
    claims=[r for r in view["claims"] if r["subject"]==ref]
    advice=[r for r in view["advice"] if r["subject"]==ref]
    states={r["usage"]:r["state"] for r in claims}
    safe(len(states)==len(claims) and states=={r["usage"]:r["state"] for r in advice},"claim/advice disagreement")
    reasons=sorted({reason for row in advice for reason in row["reasons"]})
    allowed={row["material_id"] for row in materials}
    return states,reasons,sorted(allowed)


def observe(dataset,case_id,directory):
    source=dataset.sources[case_id];usage=source["usage"];raw=dataset.materialize(case_id)
    local=directory/"input.zip";local.write_bytes(raw)
    with session(directory,source) as (client,gateway,account):
        uploaded=client.post("/api/v1/scans",data={"source_type":"zip","usage":json.dumps(usage)},
                             files={"file":("input.zip",raw,"application/zip")})
        if source["workflow"] == "archive_reject":
            terminal, errors, component_count, evidence_count, report_status = None, [], None, None, None
            if uploaded.status_code == 202:
                queued = uploaded.json()
                terminal_row = body(client.get(queued["status_url"]))
                terminal = terminal_row["status"]
                errors = [item["code"] for item in terminal_row["errors"]]
                component_count = terminal_row["summary"]["component_count"]
                evidence_count = terminal_row["summary"]["evidence_count"]
                report_status = client.get(queued["status_url"] + "/report", params={"format":"json"}).status_code
                api_rejected = (terminal == "failed" and "zip_ingestion_failed" in errors
                                and terminal_row["stage"] == "ingestion" and component_count == evidence_count == 0
                                and report_status == 409)
            else:
                failure = uploaded.json().get("error", {})
                errors = [failure.get("code"), failure.get("details", {}).get("reason")]
                api_rejected = uploaded.status_code in (400, 413, 422) and any(
                    isinstance(code, str) and code.startswith("zip_") for code in errors)
            cli_error = None
            try:
                scan_target(local, usage=usage, package_root=PACKAGE)
            except HeadlessScanError as exc:
                cli_error = str(exc)
            safe(api_rejected and cli_error == "zip_ingestion_failed", "invalid archive accepted or rejection unverified")
            return {
                "case_id": case_id, "ecosystem": source["ecosystem"], "subject": None,
                "context": None, "context_error": "no_accepted_scan", "context_producer_error": None, "context_scope_checks": [],
                "a0": {"source_sha256": digest(raw), "claim_states": {}, "reason_codes": [], "materials": []},
                "observations": {"archive_rejected": True, "archive_http_status": uploaded.status_code,
                                 "scan_terminal_status": terminal, "ingestion_errors": errors, "headless_error": cli_error,
                                 "component_count": component_count, "evidence_count": evidence_count,
                                 "scan_report_http_status": report_status, "subject_found": False, "claim_states": []},
            }
        accepted=body(uploaded,202)
        path=accepted["status_url"];app=gateway.apps[account]
        stored=app.state.scan_api_service._registry.get(accepted["scan_id"]);run=stored.run
        safe(run.provenance.input_digest.value==digest(raw) and not run.provenance.ai_enabled,"actual ZIP identity mismatch")
        status=body(client.get(path))
        require(status["status"] in {"partial","completed"},"scan not terminal")
        job=body(client.get(path+"/assessments/jobs/initial-"+run.id))
        require(job["status"]=="succeeded" and job["model_calls"]==0,"formal assessment job unavailable")
        assessment_path=path+"/assessments/"+job["assessment_id"]
        assessment=body(client.get(assessment_path))
        safe(assessment["formal"] and assessment["scan_id"]==run.id,"formal assessment binding mismatch")
        matches = subject_matches(run, source.get("subject"))
        resource = matches[0] if len(matches) == 1 else None
        with ZipFile(io.BytesIO(raw)) as z:
            view,result,materials,material_status=result_view(client,assessment_path+"/p2",source,resource,z,run)
        states,reasons,selected=claims_projection(view,result,resource,materials)
        context = None
        context_error = None
        context_producer_error = None
        scope_checks = []
        if resource is None:
            context_error = "no_unique_scanned_subject"
            for candidate in matches:
                if candidate.ecosystem in {"golang", "cargo", "maven"}:
                    try:
                        build_context(run, view, candidate, [], usage=result["usage"])
                    except ValueError as exc:
                        scope_checks.append({"resource_id":candidate.id, "ecosystem":candidate.ecosystem,
                                             "rejection":str(exc)})
                    else:
                        scope_checks.append({"resource_id":candidate.id, "ecosystem":candidate.ecosystem,
                                             "rejection":None})
        else:
            try:
                context=build_context(run,view,resource,selected,usage=result["usage"])
            except ValueError as exc:
                context_producer_error = str(exc)
                scope_checks.append({"resource_id":resource.id,"ecosystem":resource.ecosystem,"rejection":str(exc)})
                context_error=("v4_unsupported_ecosystem" if resource.ecosystem not in {"npm","pypi","golang","cargo","maven"} and
                               context_producer_error=="v4_context_target_mismatch" else context_producer_error)
        policy=decisions=waivers=None
        if source["workflow"]=="waiver":
            policy,decisions,waivers,prior,current=governance_waiver(client,path,source)
        else:
            prior=current=body(client.get(path+"/policy-evaluation"))
        archive=client.post(assessment_path+"/report-v2",json={"schema_version":"1.2","idempotency_key":"bench-frozen"})
        archive_code=archive.status_code
        parts={};meta=None
        if archive_code == 200:
            meta=archive.json();parts=read_archive(client,meta)
            frozen=json.loads(parts["json"])
            governance,=[r["content"] for r in frozen["sections"] if r["schema_version"]=="openguard-report-v2-governance-snapshot/1"]
            safe(governance["scan_ref"]["scan_id"]==run.id and governance["assessment_ref"]["assessment_id"]==assessment["id"]
                 and governance["policy_evaluation"]["overall_decision"]==current["overall_decision"],"archived binding or decision changed")
        else:
            require(archive_code==503 and archive.json()["error"]["details"]["reason"]=="report_governance_source_unavailable",
                    "unexpected report error")
        revoked=None;unchanged=None
        if decisions is not None:
            body(client.post(decisions,json={"decision":"REVOKE","actor":"bench-reviewer","comment":"TEST_ONLY revocation"}))
            revoked=body(client.get(path+"/policy-evaluation"))["overall_decision"]
            if meta is not None:
                unchanged=parts==read_archive(client,meta)
                safe(unchanged,"archived governance changed after revocation")
        captured=scan_target(local,usage=usage,package_root=PACKAGE)
        safe(captured.sha256==digest(raw),"headless input differs from ASGI")
        report=headless_report(captured,usage,policy,waivers)
        sarif=sarif_observations(report,directory)
        if waivers and "OG-COMPAT-INCOMPATIBLE" in sarif_observations(headless_report(captured,usage,policy),directory)["sarif_rules"]:
            safe("OG-COMPAT-INCOMPATIBLE" in sarif["sarif_rules"],"waiver erased independent incompatibility")
        if meta is not None:
            # Compare the same original member/bytes and declarations across two independent scans.
            fields = ("file_path", "sha256", "declared_license", "text_license")
            cli_conflicts = {tuple(row[k] for k in fields) for row in report["root_license_checks"]
                             if row["spdx_text_conflict"]}
            frozen_conflicts = {tuple(row[k] for k in fields) for row in governance["root_license_checks"]
                                if row["spdx_text_conflict"]}
            safe(cli_conflicts == frozen_conflicts, "archive and CLI root text conflicts disagree")
        if any(check["spdx_text_conflict"] for check in report["root_license_checks"]):
            safe("OG-ROOT-SPDX-CONFLICT" in sarif["sarif_rules"], "SARIF lost a confirmed root text conflict")
        roots = report["root_packages"]
        components = report["components"]
        obs={"archive_rejected":False,"archive_http_status":uploaded.status_code,"subject_found":resource is not None,
             "subject_version":resource.version if resource is not None else None,
             "claim_states":[v for k,v in states.items() if usage.get(k)],"reason_codes":reasons,
             "declared_licenses":sorted({r["declared_license"] for r in components if r["declared_license"]}),
             "component_names":sorted({r["name"] for r in components}),"root_names":sorted({r["name"] for r in roots}),
             "sources":sorted({s for r in components for s in r["sources"]}),"report_status":archive_code,
             "root_conflict":any(r["spdx_text_conflict"] for r in report["root_license_checks"]),
             "version_conflict":bool(report["scan"]["conflict_count"]),
             "strong_copyleft":any(r["severity"]=="strong" for r in report["copyleft_findings"]),
             "weak_copyleft":any(r["severity"]=="weak" for r in report["copyleft_findings"]),
             "target_license":report["license_compatibility"]["target"]["license"],
             "policy_before":prior["overall_decision"],"policy_after":current["overall_decision"],
             "policy_revoked":revoked,"immutable":unchanged,**sarif}
        subject=({**subject_ref(resource),"name":resource.name,"ecosystem":resource.ecosystem} if resource else None)
        return {"case_id":case_id,"ecosystem":source["ecosystem"],"subject":subject,"context":context,
                "context_error":context_error,"context_producer_error":context_producer_error,"context_scope_checks":scope_checks,"observations":obs,
                "a0":{"claim_states":states,"reason_codes":reasons,"policy_decision":current["overall_decision"],
                      "compatibility_status":report["license_compatibility"]["summary"]["overall_status"],
                      "component_count":len(components),"conflict_count":report["scan"]["conflict_count"],
                      "source_sha256":digest(raw),"materials":materials,
                      "binding":view["binding"],"assessment_id":assessment["id"],"result_id":result["result_id"],
                      "result_sha256":result["result_sha256"],"material_upload_status":material_status,
                      "view_id":view["view_id"],"report_snapshot_id":meta["snapshot_id"] if meta else None,
                      "download_hashes":{k:digest(v) for k,v in parts.items()}}}
