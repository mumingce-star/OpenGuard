"""Public CLI SARIF contract, stable risk identity and unchanged scan gates."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import pytest
from jsonschema import Draft7Validator

from app.headless_scan_sarif import _package_version, render_sarif
from app.policy.models import format_utc_iso, make_waiver_bundle, waiver_bundle_bytes

PACKAGE = Path(__file__).resolve().parents[3]
HEX = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
TEXT = {"type": "string", "minLength": 1}
LEVEL = {"enum": ["error", "warning", "note"]}


def obj(fields, optional=()):
    return {"type": "object", "properties": fields, "additionalProperties": False,
            "required": [key for key in fields if key not in optional]}


def array(item):
    return {"type": "array", "items": item}


# Closed structural profile for every SARIF object emitted by OpenGuard.
LOCATION = obj({"uri": TEXT, "uriBaseId": {"const": "%SRCROOT%"}})
ARTIFACT = obj({"location": LOCATION, "hashes": obj({"sha-256": HEX})}, optional=["hashes"])
RULE = obj({"id": TEXT, "name": TEXT, "shortDescription": obj({"text": TEXT}),
            "defaultConfiguration": obj({"level": LEVEL}), "properties": obj({"category": TEXT})})
SUPPRESSION = obj({"kind": {"const": "external"}, "status": {"const": "accepted"}, "justification": TEXT,
                   "properties": obj({"waiver_id": TEXT, "expires_at": TEXT, "policy_rule_id": TEXT})})
RESULT = obj({"ruleId": TEXT, "level": LEVEL, "message": obj({"text": TEXT}),
              "partialFingerprints": obj({"openguardFindingHash/v1": HEX}), "properties": {"type": "object"},
              "locations": array(obj({"physicalLocation": obj({"artifactLocation": LOCATION})})),
              "suppressions": array(SUPPRESSION)}, optional=["locations", "suppressions"])
INVOCATION = obj({"executionSuccessful": {"const": True}, "exitCode": {"enum": [0, 1]},
                  "properties": obj({"cli_schema_version": {"const": "openguard-cli-scan/3"}, "root_digest": HEX,
                  "input_sha256": HEX, "scan_status": {"enum": ["partial", "completed"]}, "usage": obj({
                      k: {"type": "boolean"} for k in ("commercial", "distributed", "modified", "network_service")}),
                  "target_license": {"type": ["string", "null"]}, "policy_mode": TEXT, "overall_decision": TEXT,
                  "fail_on": array(TEXT), "triggered": array(TEXT), "component_count": {"type": "integer", "minimum": 0},
                  "root_packages": array(obj({"name": TEXT, "ecosystem": TEXT, "version": {"type": ["string", "null"]}},
                                             optional=["version"]))})})
DRIVER = obj({"name": {"const": "OpenGuard"}, "informationUri": {"const": "https://github.com/mumingce-star/OpenGuard"},
              "semanticVersion": TEXT, "rules": array(RULE)})
PROFILE = obj({"$schema": {"const": "https://json.schemastore.org/sarif-2.1.0.json"}, "version": {"const": "2.1.0"},
               "runs": array(obj({"tool": obj({"driver": DRIVER}), "artifacts": array(ARTIFACT),
                                  "results": array(RESULT), "invocations": array(INVOCATION)}))})


def check_sarif(raw):
    decoded = json.loads(raw)
    Draft7Validator(PROFILE).validate(decoded)
    run, = decoded["runs"]
    rules = [rule["id"] for rule in run["tool"]["driver"]["rules"]]
    assert rules == sorted({r["ruleId"] for r in run["results"]})
    fps = [r["partialFingerprints"]["openguardFindingHash/v1"] for r in run["results"]]
    assert len(fps) == len(set(fps))
    for loc in [a["location"] for a in run["artifacts"]] + [
        l["physicalLocation"]["artifactLocation"] for r in run["results"] for l in r.get("locations", [])
    ]:
        path = unquote(loc["uri"])
        assert not path.startswith(("/", "~")) and "\\" not in path and ".." not in path.split("/")
        assert not re.match("^[A-Za-z][A-Za-z0-9+.-]*:", path)
    return run


def invoke(target, *extra, env=None):
    return subprocess.run([sys.executable, "-B", str(PACKAGE/"openguard.py"), "scan", str(target),
                           "--format", "sarif", *map(str, extra)], env=env, capture_output=True, timeout=60)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "arbitrary-host-directory"
    root.mkdir()
    pkg = {"name": "root-project", "version": "1.0.0", "license": "MIT", "dependencies": {"lib": "2.0.0"}}
    (root/"package.json").write_text(json.dumps(pkg))
    (root/"package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "name": pkg["name"],
        "packages": {"": pkg, "node_modules/lib": {"version": "2.0.0", "license": "GPL-3.0-only"}}}))
    return root


def test_clean_sample_and_rule_catalogue():
    path = PACKAGE/"samples/is-number-7.0.0-derived.zip"
    result = invoke(path)
    assert result.returncode == 0 and not result.stderr
    run = check_sarif(result.stdout)
    assert run["tool"]["driver"]["semanticVersion"] == json.loads((PACKAGE/"VERSION.json").read_bytes())["version"]
    assert run["results"] == []
    inv, = run["invocations"]
    assert inv["properties"]["input_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert inv["properties"]["component_count"] >= 1
    assert any(r["name"] == "is-number" for r in inv["properties"]["root_packages"])
    assert any(a["location"]["uri"] == "package.json" and "sha-256" in a["hashes"] for a in run["artifacts"])


def test_real_waiver_suppresses_only_organization_rule(tmp_path, project):
    doc = {"schema_version": "openguard-policy/1", "policy_id": "development", "version": "1", "name": "审核",
           "rules": [{"rule_id": "deny-gpl", "action": "deny", "licenses": ["GPL-3.0-only"], "rationale": "复核分发用途"}]}
    policy = tmp_path/"policy.json"
    policy.write_text(json.dumps(doc, ensure_ascii=False))
    args = ["--usage", "distributed", "--policy", policy, "--fail-on", "policy"]
    pre = invoke(project, *args)
    assert pre.returncode == 1 and not pre.stderr
    blocked = check_sarif(pre.stdout)
    assert any(r["ruleId"] == "OG-POLICY-BLOCKED" and r["level"] == "error" for r in blocked["results"])
    now = datetime.now(timezone.utc)
    reason = "法务 / 合规确认\n第二行"
    entry = {"waiver_id": "wav_326dcdd0-9334-4877-8a43-d7475dfc2baa", "scan_id": None,
             "requester": "申请人", "approver": "审批人", "reason": reason,
             "approved_at": format_utc_iso(now), "expires_at": format_utc_iso(now+timedelta(days=1)),
             "scope": {"name": "lib", "version": "2.0.0", "ecosystem": "npm", "rule_id": "deny-gpl",
                       "declared_license": "GPL-3.0-only", "usage": {"commercial": False, "distributed": True,
                                                                    "modified": False, "network_service": False}}}
    exported = tmp_path/"waivers.json"
    exported.write_bytes(waiver_bundle_bytes(make_waiver_bundle([entry],format_utc_iso(now))))
    after = invoke(project, *args, "--waivers", exported)
    assert after.returncode == 0 and not after.stderr
    report = check_sarif(after.stdout)
    waived, = [r for r in report["results"] if r["ruleId"] == "OG-POLICY-WAIVED"]
    assert waived["level"] == "note" and waived["suppressions"] == [
        {"kind": "external", "status": "accepted", "justification": "法务 / 合规确认 第二行",
         "properties": {"waiver_id": entry["waiver_id"], "expires_at": entry["expires_at"], "policy_rule_id": "deny-gpl"}}]
    compat, = [r for r in report["results"] if r["ruleId"] == "OG-COMPAT-INCOMPATIBLE"]
    assert compat["level"] == "error" and "suppressions" not in compat
    assert waived["locations"] and waived["properties"]["evidence_ids"]
    other = tmp_path/"totally-different-name"
    shutil.copytree(project,other)
    repeat = invoke(other, *args, "--waivers", exported)
    assert repeat.returncode == 0 and repeat.stdout == after.stdout
    assert str(project).encode() not in repeat.stdout and project.name.encode() not in repeat.stdout


def test_projection_all_risk_categories_and_scrubbing(project, tmp_path):
    report = subprocess.run([sys.executable,"-B",str(PACKAGE/"openguard.py"),"scan",str(project),"--format","json",
                             "--usage","distributed"],capture_output=True,check=True,timeout=60)
    d = json.loads(report.stdout)
    c = next(c for c in d["components"] if c["name"] == "lib")
    e = c["evidence"][0]
    dx = "unusable /tmp/host-secret token=private"
    d["diagnostics"] = [{"message": dx, "code": "unreadable", "stage": "scan", "evidence_ids": [e["evidence_id"]]}]
    d["scan"]["status"] = "partial"
    d["root_license_checks"][0:0] = [{"root_package_id": None, "file_path": "%252Ftmp%252Fhost-secret", "sha256": "a"*64,
                                      "text_license":"MIT","spdx_text_conflict":True}]
    d["conflicts"] = [{"ecosystem":"npm","name":"lib","status":"confirmed","declaration":None,"lock":None}]
    d["copyleft_findings"].append({"source":"root_license_text","severity":"weak","license_id":"MPL-2.0","file_path":"LICENSE"})
    pair={"license_a":"MIT","license_b":"GPL-2.0-only","rule_id":"pair","rationale":"检查",
          "components_a":[],"components_b":[]}
    d["license_compatibility"]["pairwise_conflicts"]=[dict(pair,status="INCOMPATIBLE")]
    d["policy_evaluation"]["mode"]="policy_only"
    d["policy_evaluation"]["pairwise_decisions"]=[dict(pair,baseline_status="INCOMPATIBLE")]
    d["policy_evaluation"]["non_waivable_blocks"]=[{"code":"SPDX_TEXT_CONFLICT","rationale":dx,"file_path":"file:///tmp/host-secret"}]
    d["license_compatibility"]["target_assessments"][0]["status"]="REVIEW_REQUIRED"
    d["policy_evaluation"]["component_decisions"][0]["decision"]="REVIEW_REQUIRED"
    raw=render_sarif(d)
    assert "host-secret" not in raw and "token=private" not in raw
    run=check_sarif(raw)
    found={r["ruleId"]: r["level"] for r in run["results"]}
    assert found.items() >= {"OG-COMPAT-PAIRWISE-CONFLICT":"error","OG-POLICY-PAIRWISE":"error",
        "OG-POLICY-NON-WAIVABLE":"error","OG-ROOT-SPDX-CONFLICT":"error","OG-VERSION-CONFLICT":"error",
        "OG-SCAN-DIAGNOSTIC":"warning","OG-COPYLEFT-WEAK":"warning","OG-COPYLEFT-STRONG":"error",
        "OG-COMPAT-REVIEW":"warning","OG-POLICY-REVIEW":"warning"}.items()


def test_sarif_guard_and_exclusive_file(project,tmp_path):
    site = tmp_path/"site";site.mkdir()
    marker = tmp_path/"unexpected-event"
    (site/"sitecustomize.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "def guard(event,args):\n"
        " if event in ('socket.getaddrinfo','socket.connect','socket.bind','subprocess.Popen','os.exec','os.posix_spawn','os.system'):\n"
        f"  Path({str(marker)!r}).write_text(event); raise PermissionError('unexpected scan operation')\n"
        "sys.addaudithook(guard)\n")
    env={**os.environ,"PYTHONPATH":str(site),"PYTHONDONTWRITEBYTECODE":"1"}
    out=tmp_path/"findings.sarif"
    first=invoke(project,"--output",out,env=env)
    assert first.returncode==0 and not first.stdout and not first.stderr
    raw=out.read_bytes();check_sarif(raw)
    second=invoke(project,"--output",out,env=env)
    assert second.returncode==2 and not second.stdout and out.read_bytes()==raw
    assert not marker.exists() and not (PACKAGE/"runtime").exists()


@pytest.mark.parametrize("value", [None, "01.0.0","1.0","1.2.3-01","not a version"])
def test_semver_fallback(tmp_path,value):
    if value is not None:
        (tmp_path/"VERSION.json").write_text(json.dumps({"version":value}))
    assert _package_version(tmp_path)=="0.0.0"
    (tmp_path/"VERSION.json").write_text('{"version":"1.2.3-rc.1+local.4"}')
    assert _package_version(tmp_path)=="1.2.3-rc.1+local.4"
