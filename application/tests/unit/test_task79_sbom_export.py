"""Offline SBOM wire, provenance, CLI policy and account-bound download gates."""

from base64 import b64encode
from datetime import timedelta
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import subprocess
import sys
from uuid import NAMESPACE_URL, uuid5

import pytest

from app.domain.models import ComponentType, ScanRun
from app.sbom_export import LIMIT_ERROR, SbomExportError, export_sbom
from app.scanners.dependency_observations import (
    MAX_NODES, parse_cyclonedx_json, parse_spdx_json,
)
from test_a4_local_zip_pipeline import _queued
from test_a6_report_delivery import _persisted_terminal, _sample
from test_task45_dependency_evidence_real_zip import _checked, _open_zip_gateway
from test_task54_multi_ecosystem_chain import _CARGO_TOML, _POM, _sum_line
from test_task78_baseline_diff import _npm, _policy_file, _zip

PACKAGE = Path(__file__).resolve().parents[3]
SAMPLE = PACKAGE / "samples/is-number-7.0.0-derived.zip"
FORMATS = ("cyclonedx", "spdx")
CSP = "sandbox allow-downloads; default-src 'none'; base-uri 'none'; form-action 'none'"


def _scan(archive, format, *flags):
    return subprocess.run([sys.executable, "-B", str(PACKAGE / "openguard.py"), "scan",
                           str(archive), "--format", format, *map(str, flags)],
                          cwd=PACKAGE, capture_output=True, timeout=120)


def _document(result, exit_code=0):
    assert result.returncode == exit_code, result.stderr
    assert not result.stderr
    return json.loads(result.stdout)


def _props(part, format):
    if format == "cyclonedx":
        return {p["name"]: p["value"] for p in part["properties"]}
    return json.loads(part["comment"])


def _graph(document, format):
    if format == "cyclonedx":
        items = [document["metadata"]["component"], *document["components"]]
        nodes = {item["bom-ref"]: item for item in items}
        edges = {(record["ref"], child) for record in document["dependencies"] for child in record["dependsOn"]}
        assert len(edges) == sum(len(record["dependsOn"]) for record in document["dependencies"])
    else:
        items = document["packages"]
        nodes = {item["SPDXID"]: item for item in items}
        edges = {(r["spdxElementId"], r["relatedSpdxElement"]) for r in document["relationships"]
                 if r["relationshipType"] == "DEPENDS_ON"}
        described = {r["relatedSpdxElement"] for r in document["relationships"]
                     if r["relationshipType"] == "DESCRIBES" and r["spdxElementId"] == "SPDXRef-DOCUMENT"}
        assert described == set(document["documentDescribes"]) <= nodes.keys()
    assert len(nodes) == len(items)
    assert all(a != b and a in nodes and b in nodes for a, b in edges)
    return nodes, edges


def _roundtrip(raw, format):
    data = json.loads(raw)
    items, edges = _graph(data, format)
    if format == "cyclonedx":
        assert data["bomFormat"] == "CycloneDX" and data["specVersion"] == "1.5" and data["version"] == 1
        assert re.fullmatch(r"urn:uuid:[0-9a-f-]{36}", data["serialNumber"])
        assert data["metadata"]["tools"][0]["name"] == "OpenGuard"
        read = parse_cyclonedx_json(raw)
        identities = {key: (node["name"], node.get("version"), node.get("purl")) for key, node in items.items()}
    else:
        assert data["spdxVersion"] == "SPDX-2.3" and data["dataLicense"] == "CC0-1.0"
        assert re.fullmatch(r"https://openguard.local/spdx/[A-Za-z0-9.-]+-[0-9a-f]{16}", data["documentNamespace"])
        assert all(re.fullmatch(r"SPDXRef-[A-Za-z0-9.-]+", key) for key in items)
        assert all(node["licenseConcluded"] == "NOASSERTION" and node["filesAnalyzed"] is False for node in items.values())
        read = parse_spdx_json(raw)
        identities = {key: (node["name"], node.get("versionInfo"),
                            node["externalRefs"][0]["referenceLocator"] if "externalRefs" in node else None)
                      for key, node in items.items()}
    assert len(read.nodes) == len(items)
    assert {(e.parent, e.child) for e in read.edges} == edges
    assert {n.instance_id: (n.name, n.version, n.purl) for n in read.nodes} == identities
    assert {g.code for g in read.gaps} <= {"version_missing", "dependency_graph_not_provided", "component_locations_not_verified"}
    return data, items, edges


def _multi():
    files = _npm()
    for directory, package_name, dep_version in (("apps/web", "front-root", "1.0.0"), ("apps/admin", "admin-root", "2.0.0")):
        manifest = {"name": package_name, "version": "1.0.0", "license": "MIT", "dependencies": {"@scope/shared": dep_version}}
        lock = {"lockfileVersion": 3, "packages": {"": manifest, "node_modules/@scope/shared": {"version": dep_version, "license": "MIT"}}}
        files[directory + "/package.json"] = json.dumps(manifest).encode()
        files[directory + "/package-lock.json"] = json.dumps(lock).encode()
    for path in ("workers/python-a", "workers/python-b"):
        files[path + "/pyproject.toml"] = (
            f'[project]\nname="{path.rsplit("/", 1)[1]}"\nversion="1.0.0"\nlicense="MIT"\n'
            'dependencies=["Shared.Pkg==1.0.0"]\n'
        ).encode()
    return files | {
        "workers/go/go.mod": b"module example.invalid/root\n\nrequire example.invalid/GoDep v1.2.3\n",
        "workers/go/go.sum": _sum_line("example.invalid/GoDep", "v1.2.3"),
        "workers/cargo/Cargo.toml": _CARGO_TOML,
        "workers/maven/pom.xml": _POM,
    }


@pytest.mark.parametrize("format", FORMATS)
def test_sample_roundtrip_and_single_root_placement(format):
    raw = _scan(SAMPLE, format)
    _document(raw)
    data, nodes, edges = _roundtrip(raw.stdout, format)
    assert len(nodes) == 5 and len(edges) == 4
    if format == "cyclonedx":
        root = data["metadata"]["component"]
        assert root["name"] == "is-number" and root["type"] == "application"
        assert root["bom-ref"] not in {row["bom-ref"] for row in data["components"]}
    else:
        assert len(data["documentDescribes"]) == 1
        assert nodes[data["documentDescribes"][0]]["name"] == "is-number"


@pytest.mark.parametrize("format", FORMATS)
def test_five_ecosystems_monorepo_export_and_scope_edges(tmp_path, format):
    archive = _zip(tmp_path / "five-eco.zip", _multi())
    report = _document(_scan(archive, "json"))
    assert {row["ecosystem"] for row in report["components"]} == {"npm", "pypi", "golang", "cargo", "maven"}
    result = _scan(archive, format)
    _document(result)
    doc, nodes, edges = _roundtrip(result.stdout, format)
    assert len(nodes) == len(report["components"]) + (1 if format == "cyclonedx" else 0)
    part = lambda name: next(node for node in nodes.values() if node["name"] == name)
    for wire, url in (
        ("example.invalid/GoDep", "pkg:golang/example.invalid/GoDep@v1.2.3"),
        ("cargo-watch", "pkg:cargo/cargo-watch@1.2.3"),
        ("org.task54:watch", "pkg:maven/org.task54/watch@1.0.Final"),
    ):
        selected = part(wire)
        locator = selected["purl"] if format == "cyclonedx" else selected["externalRefs"][0]["referenceLocator"]
        assert locator == url
    python = part("shared-pkg")
    py_props = _props(python, format)
    assert json.loads(py_props["openguard:root_dirs"]) == ["workers/python-a", "workers/python-b"]
    assert "purl" not in python and "externalRefs" not in python
    python_owners = {nodes[parent]["name"] for parent, child in edges if nodes[child]["name"] == "shared-pkg"}
    assert python_owners == {"python-a", "python-b"}
    scoped_npm = [(nodes[root]["name"], _props(nodes[child], format)["openguard:root_dir"])
                  for root, child in edges if nodes[child]["name"] == "@scope/shared"]
    assert set(scoped_npm) == {("front-root", "apps/web"), ("admin-root", "apps/admin")}
    assert len(scoped_npm) == 2
    # Go contributes dependency facts in this baseline, without a saved
    # APPLICATION. Do not invent a root edge just to fill the graph.
    assert not any(nodes[child]["name"] == "example.invalid/GoDep" for _, child in edges)
    for parent, child in edges:
        a, b = (_props(nodes[x], format) for x in (parent, child))
        assert a["openguard:ecosystem"] == b["openguard:ecosystem"]
        assert a["openguard:root_dir"] in ([b["openguard:root_dir"]] if "openguard:root_dir" in b
                                           else json.loads(b["openguard:root_dirs"]))
    single = _scan(archive, format, "--single-root")
    _document(single)
    _, small, clean_edges = _roundtrip(single.stdout, format)
    assert {node["name"] for node in small.values()} == {"widget"}
    assert len(clean_edges) == 1


def _component_fixture(tmp_path):
    from app.persistence import SQLiteScanRunRegistry

    with SQLiteScanRunRegistry(tmp_path / "facts.sqlite") as registry:
        partial = _persisted_terminal(registry, partial=True)
    assert partial.project.root_digest is None
    return partial


@pytest.mark.parametrize("format", FORMATS)
def test_same_run_determinism_missing_digest_and_optional_values(tmp_path, format):
    run = _component_fixture(tmp_path)
    component = run.components[0].model_copy(update={
        "name": "@fixture/example", "version": None, "purl": "pkg:npm/%40fixture/example@1.0.0",
        "ecosystem": "npm", "license_expression_id": None,
    })
    run = run.model_copy(update={"components": [component]})
    raw = export_sbom(run, format, tool_version="2.10.0")
    assert raw == export_sbom(run, format, tool_version="2.10.0")
    data, nodes, _ = _roundtrip(raw, format)
    target = next(node for node in nodes.values() if node["name"] == "@fixture/example")
    if format == "cyclonedx":
        assert {"version", "purl", "licenses"}.isdisjoint(target)
        meta = {item["name"]: item["value"] for item in data["metadata"]["properties"]}
        assert data["metadata"]["timestamp"] == run.finished_at.isoformat().replace("+00:00", "Z")
    else:
        assert {"versionInfo", "externalRefs"}.isdisjoint(target)
        assert target["licenseDeclared"] == "NOASSERTION"
        meta = json.loads(data["comment"])
        assert data["creationInfo"]["created"] == run.finished_at.isoformat(timespec="seconds").replace("+00:00", "Z")
    assert "openguard:root_digest" not in meta
    assert meta["openguard:root_digest_status"] == "unavailable"
    assert meta["openguard:input_sha256"] == run.provenance.input_digest.value


@pytest.mark.parametrize("format", FORMATS)
def test_license_output_never_expands_unknown_labels_or_leaks_private_fields(format):
    run = _sample()
    token = "gh" + "p_" + "TEST" * 8
    cases = ("NONE", "NOASSERTION", "MIT OR Apache-2.0", "AFL-3.0", "Internal redistribution terms", "LicenseRef-Without-Text")
    part = run.components[0]
    evidence = run.evidence[0].id
    from app.domain.models import LicenseExpression
    licenses = [LicenseExpression(id="lic_" + str(uuid5(NAMESPACE_URL, label)), expression=label,
                                  evidence_ids=[evidence], confidence=0) for label in cases]
    components = [part.model_copy(update={"id": "cmp_" + str(uuid5(NAMESPACE_URL, str(i))), "name": "label-" + str(i),
                                          "license_expression_id": lic.id, "version": "1.0.0", "purl": None})
                  for i, lic in enumerate(licenses)]
    components.append(part.model_copy(update={"id": "cmp_" + str(uuid5(NAMESPACE_URL, token)),
                                             "name": token, "version": "api_" + "key=synthetic",
                                             "component_type": ComponentType.RUNTIME, "purl": None, "license_expression_id": None}))
    project = run.project.model_copy(update={"name": "/Users/example/local-archive"})
    raw = export_sbom(run.model_copy(update={"project": project, "components": components, "licenses": licenses}),
                      format, tool_version="2.10.0")
    assert token.encode() not in raw and b"/Users/example" not in raw and b"key=synthetic" not in raw
    _, nodes, _ = _roundtrip(raw, format)
    rows = {node["name"]: node for node in nodes.values()}
    if format == "cyclonedx":
        assert "licenses" not in rows["label-0"] and "licenses" not in rows["label-1"]
        assert rows["label-2"]["licenses"] == [{"expression": "MIT OR Apache-2.0"}]
        assert rows["label-3"]["licenses"] == [{"expression": "AFL-3.0"}]
        assert rows["label-4"]["licenses"] == [{"license": {"name": cases[4]}}]
        assert rows["Redacted component"]["type"] == "platform"
        assert _props(rows["Redacted component"], format)["openguard:component_type"] == "runtime"
    else:
        assert [rows[f"label-{i}"]["licenseDeclared"] for i in range(6)] == [
            "NOASSERTION", "NOASSERTION", "MIT OR Apache-2.0", "AFL-3.0", "NOASSERTION", "NOASSERTION",
        ]
        assert _props(rows["label-4"], format)["openguard:source_license_label"] == cases[4]


@pytest.mark.parametrize("format", FORMATS)
def test_cli_policy_baseline_and_atomic_destination_are_orthogonal(tmp_path, format):
    sample = _zip(tmp_path / "policy.zip", _npm(license="GPL-3.0-only"))
    policy = _policy_file(tmp_path)
    old = _document(_scan(sample, "json", "--policy", policy, "--fail-on", "policy"), 1)
    baseline = tmp_path / "known.json"
    baseline.write_text(json.dumps(old), encoding="utf-8")
    destination = tmp_path / (format + ".json")
    start = {p.name for p in tmp_path.iterdir()}
    gated = _scan(sample, format, "--policy", policy, "--fail-on", "policy", "--output", destination)
    assert gated.returncode == 1 and not gated.stderr and not gated.stdout
    assert {p.name for p in tmp_path.iterdir()} - start == {destination.name}
    doc, _, _ = _roundtrip(destination.read_bytes(), format)
    assert "baseline_diff" not in doc and "policy_evaluation" not in doc
    exists = _scan(sample, format, "--policy", policy, "--output", destination)
    assert exists.returncode == 2 and exists.stderr == b"ERROR: scan_output_exists\n"
    delta = _scan(sample, format, "--policy", policy, "--baseline", baseline, "--fail-on", "policy")
    assert delta.returncode == 0
    assert "baseline_diff" not in _roundtrip(delta.stdout, format)[0]
    invalid = _scan(sample, format, "--policy", policy, "--baseline", baseline, "--strict-baseline-context",
                    "--target-license", "Apache-2.0", "--output", tmp_path / "mismatch.json")
    assert invalid.returncode == 2 and invalid.stderr == b"ERROR: baseline_context_mismatch\n"
    assert not (tmp_path / "mismatch.json").exists()


def test_cli_oversize_aggregate_writes_nothing(tmp_path):
    def cargo(prefix):
        deps = "".join(f"{prefix}{idx} = \"=1.0.0\"\n" for idx in range(MAX_NODES // 2 + 1))
        return f'[package]\nname="{prefix}"\nversion="1.0.0"\n[dependencies]\n{deps}'.encode()
    archive = _zip(tmp_path / "over-limit.zip", {"one/Cargo.toml": cargo("first"), "two/Cargo.toml": cargo("second")})
    out = tmp_path / "oversize.json"
    result = _scan(archive, "spdx", "--output", out)
    assert result.returncode == 2 and not result.stdout and not out.exists()
    assert result.stderr == b"ERROR: sbom_export_limit_exceeded\n"


@pytest.mark.parametrize("format", FORMATS)
def test_byte_budget_does_not_truncate_valid_under_cap_components(format):
    run = _sample()
    prototype = run.components[0]
    components = [prototype.model_copy(update={
        "id": "cmp_" + str(uuid5(NAMESPACE_URL, str(i))), "component_type": ComponentType.LIBRARY,
        "name": f"{i}" + "样" * 190, "version": "版" * 200, "purl": None,
    }) for i in range(2000)]
    with pytest.raises(SbomExportError, match=LIMIT_ERROR):
        export_sbom(run.model_copy(update={"components": components}), format, tool_version="2.10.0")


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    yield from _open_zip_gateway(tmp_path, monkeypatch)


def _endpoint(id):
    return f"/api/v1/scans/{id}/sbom"


def _headers(response, format, scan_id):
    tag, mime = ("cdx", "application/vnd.cyclonedx+json") if format == "cyclonedx" else ("spdx", "application/spdx+json")
    digest = sha256(response.content).digest()
    assert response.headers["content-type"] == mime + "; charset=utf-8"
    assert response.headers["content-disposition"] == f'attachment; filename="openguard-{scan_id}.{tag}.json"'
    assert response.headers["content-digest"] == "sha-256=:" + b64encode(digest).decode() + ":"
    assert response.headers["etag"] == f'"sha256:{digest.hex()}"'
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff" and response.headers["content-security-policy"] == CSP


def test_sbom_gateway_and_capture(gateway, tmp_path):
    client = gateway.client
    unauthenticated = _checked(client.get(_endpoint("unknown") + "?format=spdx"), 401)
    assert unauthenticated.json()["error"]["code"] == "auth_login_required"
    assert unauthenticated.headers["cache-control"] == "private, no-store"
    account = gateway.register("task79_owner")
    _, stored = gateway.upload(account, _multi())
    target = stored.run.id
    route = _endpoint(target)
    for query in ("", "?format=sarif", "?format=spdx&format=cyclonedx", "?format=cyclonedx&download=true"):
        bad = _checked(client.get(route + query), 400)
        assert bad.json()["error"]["code"] == "invalid_argument" and bad.headers["cache-control"] == "private, no-store"
    _checked(client.get(_endpoint("scn_123e4567-e89b-12d3-a456-999999999999"), params={"format": "spdx"}), 404)
    captured = {}
    for format in FORMATS:
        response = _checked(client.get(route, params={"format": format}), 200)
        _headers(response, format, target)
        captured[format] = _roundtrip(response.content, format)[0]
        repeated = _checked(client.get(route, params={"format": format}), 200)
        assert repeated.content == response.content and repeated.headers["etag"] == response.headers["etag"]
        assert repeated.headers["content-digest"] == response.headers["content-digest"]
    if capture := os.environ.get("OPENGUARD_TASK79_CAPTURE"):
        Path(capture).write_text(json.dumps(captured, ensure_ascii=False), encoding="utf-8")
    assert _checked(client.get(f"/api/v1/scans/{target}/report?format=json"), 200).json()["format"] == "json"
    _checked(client.get(f"/api/v1/scans/{target}/report?format=spdx"), 422)
    registry = gateway.gateway.apps[account["user"]["id"]].state.scan_api_service._registry
    upload = _zip(tmp_path / "queued.zip", _npm())
    queued = _queued(upload, index=7901)
    registry.create(queued)
    assert _checked(client.get(_endpoint(queued.id) + "?format=spdx"), 409).json()["error"]["code"] == "not_ready"
    data = queued.model_dump(mode="python")
    data.update(status="running", stage="ingestion", progress=5, started_at=queued.created_at)
    registry.replace(ScanRun.model_validate(data), expected_revision=1)
    assert _checked(client.get(_endpoint(queued.id) + "?format=spdx"), 409).json()["error"]["code"] == "not_ready"
    data.update(status="cancelled", finished_at=queued.created_at)
    registry.replace(ScanRun.model_validate(data), expected_revision=2)
    assert _checked(client.get(_endpoint(queued.id) + "?format=spdx"), 409).json()["error"]["code"] == "not_comparable"
    gateway.logout(account)
    gateway.register("task79_peer")
    _checked(client.get(route, params={"format": "spdx"}), 404)


def test_gateway_missing_root_digest_and_limit(gateway):
    owner = gateway.register("task79_legacy_owner")
    _checked(gateway.client.get("/api/v1/scans?limit=1"), 200)
    registry = gateway.gateway.apps[owner["user"]["id"]].state.scan_api_service._registry
    partial = _persisted_terminal(registry, partial=True)
    missing = _checked(gateway.client.get(_endpoint(partial.id) + "?format=cyclonedx"), 200)
    assert {x["name"]: x["value"] for x in missing.json()["metadata"]["properties"]}["openguard:root_digest_status"] == "unavailable"
    payload = partial.model_dump(mode="python")
    payload["id"] = "scn_123e4567-e89b-12d3-a456-000000007900"
    queued = {**payload, "status": "queued", "stage": "queued", "progress": 0, "started_at": None, "finished_at": None}
    registry.create(ScanRun.model_validate(queued))
    registry.replace(ScanRun.model_validate({**queued, "status": "running", "stage": "ingestion",
                                            "progress": 5, "started_at": partial.started_at}), expected_revision=1)
    prototype = partial.components[0]
    payload.update(components=[prototype.model_copy(update={
        "id": "cmp_" + str(uuid5(NAMESPACE_URL, str(i))), "name": f"package-{i}",
    }) for i in range(MAX_NODES + 1)])
    payload["summary"]["component_count"] = MAX_NODES + 1
    registry.replace(ScanRun.model_validate(payload), expected_revision=2)
    response = _checked(gateway.client.get(_endpoint(payload["id"]) + "?format=spdx"), 413)
    assert response.json()["error"]["code"] == LIMIT_ERROR and "content-disposition" not in response.headers
