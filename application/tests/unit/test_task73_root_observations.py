"""New scans bind checked roots and Go evidence without granting permission."""

from base64 import b64encode
from hashlib import sha256
import json

import pytest

from app.licenses.compatibility import build_root_license_checks, resolve_target_license
from test_task45_dependency_evidence_real_zip import _checked
from test_task54_multi_ecosystem_chain import _assessment, _headers, _license_text, _sum_line, gateway


def _go_mod(name, version):
    return f"module example.invalid/root\nrequire {name} {version} // indirect\n".encode()


def _bom(name, version, *, count=1):
    components = [
        {"type": "library", "bom-ref": f"lib-{n}", "name": name, "version": version,
         "purl": f"pkg:golang/{name}@{version}"}
        for n in range(count)
    ]
    return json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.5", "components": components}).encode()


def test_go_require_is_one_subject_across_scan_workbench_assessment_and_report(gateway):
    session = gateway.register("go_subject")
    name, version = "example.invalid/Alpha", "v1.2.3"
    files = {"go.mod": _go_mod(name, version), "go.sum": _sum_line(name, version), "bom.json": _bom(name, version)}
    path, stored = gateway.upload(session, files)
    (component,) = stored.run.components
    assert (component.name, component.version, component.purl) == (name, version, f"pkg:golang/{name}@{version}")
    assert component.license_expression_id is None
    page = gateway.project(path)
    (row,) = page["items"]
    assert row["resource_id"] == component.id and set(row["sources"]) == {"manifest", "lock", "sbom"}
    assert row["role_state"] == "observed" and not row["conflicts"]
    assert {r["evidence_id"] for r in row["evidence"]} == set(component.evidence_ids)
    assert {r["file_path"] for r in row["evidence"]} == set(files)
    for ref in row["evidence"]:
        assert ref["source_sha256"] == sha256(files[ref["file_path"]]).hexdigest()
        assert ref["verification_status"] == "pending"
    assessment_path, assessment = _assessment(gateway, session, path, page["scan_ref"])
    assert assessment["resource_ids"] == [component.id]
    snapshot = _checked(gateway.client.post(assessment_path + "/report-v2", headers=_headers(session), json={
        "idempotency_key": "go-subject-report", "schema_version": "1.1",
    }), 200).json()
    (artifact,) = [f for f in snapshot["artifacts"] if f["format"] == "json"]
    response = _checked(gateway.client.get(artifact["href"]), 200)
    assert sha256(response.content).hexdigest() == artifact["content_hash"]
    (section,) = [part for part in response.json()["sections"]
                  if part["schema_version"] == "openguard-report-v2-dependency-evidence/1"]
    assert section["content"]["items"] == [row]


def test_go_binding_preserves_workspaces_case_conflicts_and_ambiguous_instances(gateway):
    name, version, alt = "example.invalid/Pair", "v1.2.3", "v1.2.4"
    files = {}
    for workspace in ["a", "b", "conflict", "duplicate", "case", "unresolved"]:
        prefix = workspace + "/"
        files[prefix+"go.mod"] = _go_mod(name, version)
        files[prefix+"go.sum"] = _sum_line(
            name.lower() if workspace=="case" else name, alt if workspace=="conflict" else version
        )
    files["duplicate/bom.json"] = _bom(name, version, count=2)
    files["unresolved/go.mod"] += f"replace {name} => ../other\n".encode()
    session = gateway.register("go_scopes")
    path, _ = gateway.upload(session, files)
    rows = gateway.project(path)["items"]
    by_scope = {}
    for row in rows:
        (scope,) = {ref["file_path"].partition("/")[0] for ref in row["evidence"]}
        by_scope.setdefault(scope, []).append(row)
    for ws in ("a", "b"):
        (item,) = by_scope[ws]
        assert set(item["sources"]) == {"manifest", "lock"} and not item["conflicts"]
        assert item["name"] == name and item["version"] == version
    assert by_scope["a"][0]["resource_id"] != by_scope["b"][0]["resource_id"]
    assert len(by_scope["conflict"]) == 2
    for row in by_scope["conflict"]:
        (conflict,) = row["conflicts"]
        assert row["role_state"] == "unknown" and conflict["status"] == "confirmed"
        assert (conflict["declaration"]["version"], conflict["lock"]["version"]) == (version, alt)
    assert len(by_scope["duplicate"]) == 4
    assert len(by_scope["unresolved"]) == 2
    assert {row["name"] for row in by_scope["case"]} == {name.lower(), name}
    assert all(len(row["sources"]) == 1 for ws in ("duplicate", "unresolved", "case") for row in by_scope[ws])


@pytest.mark.parametrize("expression", ["Apache-2.0 OR MIT", "MIT OR Apache-2.0"])
def test_cargo_root_choice_preserves_declaration_and_keeps_material_observational(gateway, expression):
    session = gateway.register("cargo_choice")
    manifest = f'[package]\nname="choice-root"\nversion="1.0.0"\nlicense="{expression}"\n'.encode()
    text = _license_text("MIT")
    path, stored = gateway.upload(session, {"Cargo.toml": manifest, "LICENSE": text})
    run = stored.run
    (root,) = run.components
    licenses = {license.id: license for license in run.licenses}
    declaration = licenses[root.license_expression_id]
    assert declaration.expression == expression and declaration.normalized_ids == ["Apache-2.0", "MIT"]
    (reference,) = [e for e in run.evidence if e.id in declaration.evidence_ids]
    assert reference.id in root.evidence_ids and json.loads(reference.excerpt) == expression
    assert reference.content_hash.value == sha256(manifest).hexdigest()
    assert reference.verification_status.value == declaration.verification_status.value == "pending"
    checks, _ = build_root_license_checks({"LICENSE": text}, [root], licenses)
    assert len(checks) == 1 and checks[0]["support_state"] == "UNKNOWN" and not checks[0]["spdx_text_conflict"]
    target = resolve_target_license(run, root_license_checks=checks)
    assert target["status"] == "UNKNOWN" and target["gaps"] == ["target_license_complex_or_unsupported"]
    assessment, _ = _assessment(gateway, session, path, gateway.project(path)["scan_ref"])
    api = assessment + "/p2"
    binding = _checked(gateway.client.get(api + "/binding"), 200).json()
    initial = _checked(gateway.client.post(api + "/results", headers=_headers(session), json={
        "binding": binding, "expected_revision": 0, "parent_result_id": None, "idempotency_key": "choice-root-init",
    }), 201).json()["result"]
    (subject,) = initial["resources"]
    result = _checked(gateway.client.post(api + "/materials", headers=_headers(session), json={
        "binding": binding, "expected_revision": initial["revision"], "parent_result_id": initial["result_id"],
        "idempotency_key": "choice-root-material", "subject": subject["subject"], "evidence_ids": subject["evidence_ids"],
        "filename": "LICENSE", "content_base64": b64encode(text).decode("ascii"),
        "source_sha256": sha256(text).hexdigest(), "source_description": "TEST_ONLY license member",
        "completeness": "FULL_TEXT_CLAIMED",
    }), 201).json()["result"]
    view = _checked(gateway.client.get(api + f'/results/{result["result_id"]}/material-claims',
                                      params={"assessment_version": binding["assessment_version"]}), 200).json()
    (decl,) = view["declaration_observations"]
    assert decl["expression"] == expression and decl["declaration_evidence_ids"] == [reference.id]
    assert view["materials"][0]["text_license"] == "MIT" and view["materials"][0]["role"] == "root_package"
    assert all(item["state"] == "UNKNOWN" for item in view["advice"])
    assert all(c["code"] != "SPDX_TEXT_CONFLICT" for claim in view["claims"] for c in claim["counter_evidence"])


@pytest.mark.parametrize("raw,expected", [
    ("MIT OR Not-A-License", None),
    ("MIT WITH Unlisted-exception", None),
    ("MIT OR " * 80 + "ISC", "MIT OR " * 80 + "ISC"),
    ("MIT".ljust(994) + "OR ISC", "MIT OR ISC"),
])
def test_root_declaration_is_complete_or_unbound(gateway, raw, expected):
    contents = json.dumps({"name": "bounded-root", "version": "1.0.0", "license": raw}).encode()
    session = gateway.register("bounded_root")
    _, stored = gateway.upload(session, {"package.json": contents})
    (root,) = stored.run.components
    if expected is None:
        assert root.license_expression_id is None
        return
    (expression,) = [item for item in stored.run.licenses if item.id == root.license_expression_id]
    assert expression.expression == expected and expression.verification_status.value == "pending"
    (evidence,) = [item for item in stored.run.evidence if item.id in expression.evidence_ids]
    assert evidence.content_hash.value == sha256(contents).hexdigest() and evidence.locator == "package.json:/license"
    if len(json.dumps(raw)) > 1000:
        assert evidence.excerpt is None
    else:
        assert json.loads(evidence.excerpt) == raw
