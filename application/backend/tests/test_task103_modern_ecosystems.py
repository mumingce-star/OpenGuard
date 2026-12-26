"""Six modern formats through real source reads, local Git, API and distribution."""

from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from time import perf_counter
import tracemalloc
from zipfile import ZipFile

import pytest
from starlette.testclient import TestClient

from app.bundle_verifier import verify_bundle
from app.scanners.dependency_observations import (
    MAX_BYTES, MAX_EDGES, MAX_NODES, parse_cyclonedx_json, parse_python_lock, parse_spdx_json, parse_uv_lock,
)
from app.scanners.modern_packages import parse_composer_json, parse_composer_lock, parse_nuget_lock, parse_vcpkg
from app.scanners.monorepo_discovery import NOISE_DIRS
from tests.unit.test_task98_bundle_and_portfolio import ORIGIN, _register, _upload_zip, gateway

PROJECT = Path(__file__).resolve().parents[3]
SCANS = "/api/v1/scans/"
NEW_FORMATS = {"composer-json", "composer-lock", "nuget-lock", "vcpkg", "uv", "poetry", "pipfile"}
INFO = {"version_missing", "component_locations_not_verified", "dependency_graph_not_provided"}


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def packed(files):
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        for name, value in sorted(files.items()):
            z.writestr(name, value)
    return stream.getvalue()


def cli(*options, code=0):
    result = subprocess.run([sys.executable, "-B", str(PROJECT / "openguard.py"), *options],
                            env={**os.environ, "GIT_ALLOW_PROTOCOL": "file"}, capture_output=True, timeout=120)
    assert result.returncode == code, (result.stderr[:600], result.stdout[:400])
    return result.stdout


def mixed_files(scale=0):
    """Distinct scopes, a virtual member, two real conflicts and one truncated lock."""
    packages = [
        {"name": "octave/renderer", "version": "v2.1.0", "license": ["GPL-3.0-only"],
         "source": {"type": "git", "reference": "b" * 40, "url": "https://example.invalid/mirror"},
         "dist": {"type": "zip"}, "require": {"octave/math": "^1.0", "ext-json": "*"}},
        {"name": "octave/math", "version": "1.2.0", "license": ["MIT", "Apache-2.0"]},
    ]
    packages += [{"name": f"studio/tool-{n:03}", "version": "1.0.0", "license": ["MIT"]} for n in range(scale)]
    digest = b64encode(b"f" * 64).decode("ascii")
    nuget = {
        "Drawing.Core": {"type": "Direct", "resolved": "4.2.0", "contentHash": digest,
                         "dependencies": {"Colour": "2.1.0"}},
        "Colour": {"type": "Transitive", "resolved": "2.1.0", "contentHash": digest},
        "Local.Project": {"type": "Project"},
    }
    nuget.update({f"Studio.Render{n:03}": {"type": "Direct", "resolved": "4.1.3", "contentHash": digest}
                  for n in range(scale)})
    project = {"name": "studio/portal", "license": "MIT", "require": {"octave/renderer": "1.0.0"}}
    pip = {"default": {"table_util": {"version": "==1.0.0", "hashes": ["sha256:" + "d" * 64]}},
           "develop": {"chart-tester": {"version": "==3.1.0"}}, "_meta": {"pipfile-spec": 6}}
    pip["default"].update({f"workbook-{n:03}": {"version": "==1.1.2"} for n in range(scale)})
    uv = ('version = 1\nrevision = 3\n[[package]]\nname = "virtual-project"\nversion = "1.0"\n'
          'source = {virtual = "."}\ndependencies = [{name = "plot.core"}]\n'
          '[[package]]\nname = "plot_core"\nversion = "2.0.0"\nsource = {registry = "https://example.invalid/simple"}\n'
          'dependencies = [{name = "py-axis"}]\n[[package]]\nname = "py-axis"\nversion = "1.0.0"\n'
          'source = {registry = "https://example.invalid/simple"}\n')
    uv += "".join(f'[[package]]\nname="chart-{n:03}"\nversion="1.2.0"\n'
                  'source={registry="https://example.invalid/simple"}\n' for n in range(scale))
    return {
        "python/uv.lock": uv,
        "python/pyproject.toml": '[project]\nname="chart-service"\nversion="1.0"\nlicense="MIT"\ndependencies=["plot-core==1.0.0"]\n',
        "notebooks/pyproject.toml": ('[tool.poetry]\nname="notebook"\nversion="1.2.3"\nlicense="MIT"\n'
                                     '[tool.poetry.dependencies]\npython="^3.12"\nbin-packer="1.2.0"\n'),
        "notebooks/poetry.lock": ('[metadata]\nlock-version="2.1"\n[[package]]\nname="bin-packer"\nversion="1.2.0"\n'
                                  'groups=["main"]\n[package.dependencies]\ncodec="^1.0"\n'
                                  '[[package]]\nname="codec"\nversion="1.1.0"\ngroups=["main", "dev"]\n'),
        "etl/Pipfile.lock": encode(pip),
        "store/composer.json": encode(project),
        "store/composer.lock": encode({"packages": packages, "packages-dev": [
            {"name": "octave/checks", "version": "1.4.2", "license": ["BSD-3-Clause"]}]}),
        "desktop/packages.lock.json": encode({"version": 1, "dependencies": {"net7.0": nuget, "net8.0": nuget}}),
        "native/vcpkg.json": encode({"name": "render-studio", "version-semver": "1.2.0", "license": "MIT",
                                     "builtin-baseline": "a" * 40,
                                     "dependencies": ["fmt", {"name": "zlib", "version>=": "1.3", "features": ["tools"]}],
                                     "overrides": [{"name": "fmt", "version": "10.2.1"}]}),
        "web-app/package.json": encode({"name": "web-client", "version": "1.0.0", "license": "MIT",
                                        "dependencies": {"react": "19.0.0"}}),
        "go/go.mod": "module example.invalid/view\n\nrequire example.invalid/panel v1.2.3\n",
        "rust/Cargo.toml": '[package]\nname="paint"\nversion="2.0.0"\nlicense="MIT"\n[dependencies]\nbrush="=1.2.3"\n',
        "jvm/pom.xml": ('<project><modelVersion>4.0.0</modelVersion><groupId>com.studio</groupId>'
                        '<artifactId>images</artifactId><version>1.0</version><dependencies><dependency>'
                        '<groupId>org.graphics</groupId><artifactId>brush</artifactId><version>2.3.4</version>'
                        '</dependency></dependencies></project>'),
        "damaged/composer.lock": b'{"packages":[',
    }


def test_mixed_cli_and_roles(tmp_path):
    archive = tmp_path / "studio.zip"
    archive.write_bytes(packed(mixed_files()))
    report = json.loads(cli("scan", archive, "--format", "json", "--usage", "distributed", "--target-license", "MIT"))
    rows = report["components"]
    assert report["scan"]["status"] == "partial"
    assert {row["name"] for row in rows}.isdisjoint({"virtual-project", "Local.Project"})
    assert {row["name"] for row in report["conflicts"] if row["status"] == "confirmed"} == {"plot-core", "octave/renderer"}
    renderer = next(row for row in rows if row["purl"] == "pkg:composer/octave/renderer@v2.1.0")
    assert renderer["declared_license"] == "GPL-3.0-only"
    assert any(row["resource_id"] == renderer["id"] and row["status"] == "INCOMPATIBLE"
               for row in report["license_compatibility"]["target_assessments"])
    assert any(row["purl"] == "pkg:generic/zlib" and row["version"] is None for row in rows)
    assert any(row["purl"] == "pkg:nuget/Drawing.Core@4.2.0" and len(row["evidence"]) == 2 for row in rows)
    roots = {r.get("root_dir"): r for r in report["root_packages"]}
    assert roots["store"]["declared_license"] == roots["native"]["declared_license"] == "MIT"
    assert roots["store"]["version"] is None
    assert {r["ecosystem"] for r in rows} >= {"npm", "pypi", "golang", "cargo", "maven"}
    assert any("invalid_document" in item["message"] for item in report["diagnostics"])


    assert not any("lock_edge_location_unverified" in item["message"] for item in report["diagnostics"])
    previous = tmp_path / "baseline.json"
    previous.write_bytes(encode(report))
    against_self = json.loads(cli("scan", archive, "--format", "json", "--usage", "distributed", "--target-license", "MIT",
                                  "--baseline", previous, "--fail-on", "incompatible"))
    assert against_self["policy"]["exit_code"] == 0
    located = next(d for d in report["diagnostics"] if d.get("evidence"))
    located["evidence"][0]["evidence_id"] = "other-id"
    previous.write_bytes(encode(report))
    cli("scan", archive, "--format", "json", "--baseline", previous, code=2)


PARSERS = {
    "uv.lock": parse_uv_lock,
    "poetry.lock": lambda raw: parse_python_lock(raw, format="poetry", path="poetry.lock"),
    "Pipfile.lock": lambda raw: parse_python_lock(raw, format="pipfile", path="Pipfile.lock"),
    "composer.json": parse_composer_json, "composer.lock": parse_composer_lock,
    "packages.lock.json": parse_nuget_lock, "vcpkg.json": parse_vcpkg,
}


def payload(path, n):
    if path.endswith(("uv.lock", "poetry.lock")):
        header = 'version=1\n' if path == "uv.lock" else '[metadata]\nlock-version="1.1"\n'
        return (header + "[[package]]\n" * n).encode()
    records = {f"x{i}": {} for i in range(n)}
    return encode({"Pipfile.lock": {"_meta": {"pipfile-spec": 6}, "default": records},
                   "composer.json": {"require": {f"s/x{i}": "*" for i in range(n)}},
                   "composer.lock": {"packages": [{}] * n},
                   "packages.lock.json": {"version": 1, "dependencies": {"net8.0": records}},
                   "vcpkg.json": {"dependencies": ["lib"] * n}}[path])


@pytest.mark.parametrize("file", PARSERS)
@pytest.mark.parametrize("bad", ["broken", "depth", "size", "entries", "duplicate"])
def test_parser_has_hard_budgets(file, bad):
    toml = file in {"uv.lock", "poetry.lock"}
    if bad == "depth":
        raw = (b"x=" if toml else b'{"x":') + b"[" * 60 + b"]" * 60 + (b"" if toml else b"}")
    elif bad == "broken":
        raw = b"version = [" if toml else b'{"packages":['
    elif bad == "duplicate":
        raw = b"x=1\nx=2\n" if toml else b'{"x":1,"x":2}'
    elif bad == "entries":
        raw = payload(file, MAX_NODES + 1)
    else:
        raw = b"X" * (MAX_BYTES + 1)
    with pytest.raises(ValueError) as exc:
        PARSERS[file](raw)
    if bad == "depth":
        assert str(exc.value) == "structure_limit_exceeded"
    if bad == "size":
        assert str(exc.value) == "input_limit_exceeded"


@pytest.mark.parametrize("kind,source", [
    ("git", "https://example.invalid/checkout.git"), ("url", "https://example.invalid/archive.whl"),
    ("path", "relative/wheel.whl"), ("directory", "folder"), ("editable", "."),
])
def test_uv_origin_types_are_not_registry_claims(kind, source):
    raw = f'version=1\n[[package]]\nname="Mixed__Name"\nversion="1.1+cpu"\nsource={{{kind}="{source}"}}\n'.encode()
    result = parse_uv_lock(raw)
    node, = result.nodes
    assert node.purl == "pkg:pypi/mixed-name@1.1%2Bcpu"
    assert dict(node.metadata)["source"] == kind and source not in repr(node.metadata)
    assert "uv_non_registry_source" in {g.code for g in result.gaps}


@pytest.mark.parametrize("revision,group", [("1.0", 'category="main"'), ("1.1", 'category="main"'),
                                             ("2.0", 'groups=["main"]'), ("2.1", 'groups=["main"]')])
def test_poetry_generations_and_edges(revision, group):
    raw = (f'[metadata]\nlock-version="{revision}"\n[[package]]\nname="Foo.Bar"\nversion="1.0"\n{group}\n'
           '[package.dependencies]\nSubItem="*"\n[[package]]\nname="subitem"\nversion="1.2.3"\n').encode()
    result = PARSERS["poetry.lock"](raw)
    assert result == PARSERS["poetry.lock"](raw)
    assert len(result.edges) == 1 and result.edges[0].parent == result.nodes[0].instance_id
    assert result.edges[0].child == result.nodes[1].instance_id
    assert result.nodes[0].purl == "pkg:pypi/foo-bar@1.0" and dict(result.nodes[0].metadata)["groups"] == "main"
    extra = raw + b'[[package]]\nname="subitem"\nversion="2.0.0"\n'
    assert "dependency_ambiguous" in {g.code for g in PARSERS["poetry.lock"](extra).gaps}


@pytest.mark.parametrize("entry", [{"version": ">=2"}, {"version": "==1.*"},
                                   {"version": "==1.0", "editable": True},
                                   {"version": "==1.0", "git": "https://example.invalid/project.git"}])
def test_pipenv_selector_does_not_become_a_pin(entry):
    data = json.loads(mixed_files()["etl/Pipfile.lock"])
    data["develop"] = {"x": entry}
    result = PARSERS["Pipfile.lock"](encode(data))
    correct, missing = result.nodes
    assert dict(correct.metadata)["first_hash"] == "sha256:" + "d" * 64
    assert dict(missing.metadata)["group"] == "develop" and missing.version is missing.purl is None
    assert "version_missing" in {g.code for g in result.gaps}


def test_composer_unsupported_arm_cannot_become_a_permissive_claim():
    raw = encode({"packages": [
        {"name": "a/unsafe", "version": "dev-main", "license": ["MIT", "License-ZZ"],
         "source": {"type": "git", "url": "https://user:private@example.com/private"}},
        {"name": "a/ok", "license": ["MIT AND BSD-3-Clause", "Apache-2.0"], "version": "v1.0.3"},
        {"name": "b/unknown", "version": "^5.0", "license": ["MIT WITH NotAnException"]},
        {"name": "malformed", "version": "2.0"},
    ]})
    result = parse_composer_lock(raw)
    bad, ok, unsupported = result.nodes
    assert bad.version is bad.declared_license is unsupported.version is unsupported.declared_license is None
    assert "private" not in repr(bad) and dict(bad.metadata)["source"] == "git"
    assert "AND" in ok.declared_license and "OR" in ok.declared_license
    assert ok.purl == "pkg:composer/a/ok@v1.0.3"
    assert {g.code for g in result.gaps} >= {"composer_version_not_pinned", "license_expression_unresolved", "package_name_invalid"}


def test_framework_union_preserves_hashes_and_distinct_versions():
    data = json.loads(mixed_files()["desktop/packages.lock.json"])
    data["dependencies"]["net8.0"]["Drawing.Core"]["contentHash"] = "AAAA"
    data["dependencies"]["net8.0"]["Colour"]["resolved"] = "3.0.0"
    result = parse_nuget_lock(encode(data))
    assert len(result.nodes) == 3 and len(result.edges) == 2
    assert {g.code for g in result.gaps} == {"nuget_hash_conflict"}
    center = next(node for node in result.nodes if node.name == "Drawing.Core")
    assert dict(center.metadata)["type"] == "Direct"
    assert center.occurrences[0][0].endswith("/net8.0/Drawing.Core")
    assert dict(center.occurrences[0][1])["contentHash"] == "AAAA"
    with pytest.raises(ValueError, match="unsupported_nuget"):
        parse_nuget_lock(encode({"version": True, "dependencies": {}}))


def test_vcpkg_baseline_does_not_imply_a_resolution():
    data = json.loads(mixed_files()["native/vcpkg.json"])
    data["overrides"][0]["port-version"] = 3
    result = parse_vcpkg(encode(data))
    assert result.root.purl == "pkg:generic/render-studio@1.2.0"
    fmt, zlib = result.nodes
    assert fmt.purl == "pkg:generic/fmt@10.2.1%233"
    assert zlib.version is None and zlib.purl == "pkg:generic/zlib"
    assert dict(zlib.metadata) == {"builtin-baseline": "a" * 40, "minimum": "1.3", "features": "tools"}
    data["overrides"].append({"name": "fmt", "version-string": "other"})
    unpinned = parse_vcpkg(encode(data))
    assert unpinned.nodes[0].version is None and "vcpkg_override_invalid" in {g.code for g in unpinned.gaps}


def roundtrip(blob, kind):
    obj = json.loads(blob)
    if kind == "cyclonedx":
        assert obj["specVersion"] == "1.5"
        nodes = [obj["metadata"]["component"], *obj["components"]]
        expected = {x["bom-ref"]: (x["name"], x.get("version"), x.get("purl")) for x in nodes}
        links = {(d["ref"], to) for d in obj["dependencies"] for to in d["dependsOn"]}
        observed = parse_cyclonedx_json(blob)
    else:
        assert obj["spdxVersion"] == "SPDX-2.3"
        nodes = obj["packages"]
        expected = {x["SPDXID"]: (x["name"], x.get("versionInfo"), next((
            r["referenceLocator"] for r in x.get("externalRefs", []) if r["referenceType"] == "purl"), None)) for x in nodes}
        links = {(r["spdxElementId"], r["relatedSpdxElement"]) for r in obj["relationships"]
                 if r["relationshipType"] == "DEPENDS_ON"}
        observed = parse_spdx_json(blob)
    assert len(observed.nodes) == len(nodes) == len(expected)
    assert {n.instance_id: (n.name, n.version, n.purl) for n in observed.nodes} == expected
    assert {g.code for g in observed.gaps} <= INFO
    assert {(e.parent, e.child) for e in observed.edges} == links
    names = {(expected[a][0], expected[b][0]) for a, b in links}
    assert {("octave/renderer", "octave/math"), ("Drawing.Core", "Colour"), ("plot-core", "py-axis"),
            ("bin-packer", "codec"), ("chart-service", "plot-core"), ("render-studio", "fmt")} <= names
    assert ("studio/portal", "octave/math") not in names
    coordinates = [n.purl for n in observed.nodes if n.purl]
    assert set(coordinates) >= {"pkg:composer/octave/renderer@v2.1.0", "pkg:generic/fmt@10.2.1", "pkg:generic/zlib",
                                "pkg:nuget/Drawing.Core@4.2.0", "pkg:pypi/plot-core@2.0.0",
                                "pkg:pypi/bin-packer@1.2.0", "pkg:pypi/table-util@1.0.0"}
    assert coordinates.count("pkg:nuget/Drawing.Core@4.2.0") == 1
    return {"bytes": len(blob), "sha256": sha256(blob).hexdigest(), "nodes": len(nodes), "edges": len(links),
            "purls": len(coordinates), "forbidden_gaps": [], "identity_mismatches": 0,
            "informational": sorted({g.code for g in observed.gaps})}


def verify_download(raw):
    result = verify_bundle(raw)
    assert result["ok"] and not result["failures"] and result["members_checked"] == 9
    with ZipFile(BytesIO(raw)) as z:
        assert len(z.namelist()) == 9
        for kind in ("cyclonedx", "spdx"):
            roundtrip(z.read(f"sbom.{kind}.json"), kind)
    assert not verify_bundle(raw, strict=True)["ok"]
    return {"bytes": len(raw), "sha256": result["bundle_sha256"], "members_checked": 9, "checks": len(result["checks"]),
            "integrity": True, "strict": False, "governance_status": result["governance_status"]}


def _get(client, path):
    response = client.get(path)
    assert response.status_code == 200, (path, response.status_code, response.text[:200])
    return response


def test_task103_live_capture(gateway):
    client, gw = gateway
    token = _register(client, "graphics-lab")
    prior = _upload_zip(client, token, {"store/composer.json": encode({"name": "studio/portal", "license": "MIT"})},
                        name="studio.zip")
    files = mixed_files()
    sid = _upload_zip(client, token, files, name="studio.zip")
    path = SCANS + sid
    responses = {}

    def record(label, route):
        response = _get(client, route)
        responses[label] = {"path": route, "http_status": 200, "body": response.json(),
                            "size": len(response.content), "sha256": sha256(response.content).hexdigest()}
        return response.json()

    status = record("status", path)
    assert status["status"] == "partial" and status["scan_mode"] == "monorepo"
    resources = record("resources", path + "/resources?limit=100")
    assert resources["total"] == resources["total_count"] == 27
    evidence = record("dependencies", path + "/dependency-evidence?format=all&limit=100")
    assert {kind for row in evidence["items"] for kind in row["source_formats"]} >= NEW_FORMATS
    for name in sorted(NEW_FORMATS):
        filtered = record(name, path + "/resources?source_format=" + name + "&limit=100")
        assert filtered["total"] and all(name in i["source_formats"] for i in filtered["items"])
        observed = _get(client, path + "/dependency-evidence?format=" + name).json()
        assert observed["items"] and all(i["source_format"] == name for i in observed["items"])
    assert client.get(path + "/resources?source_format=constructor").status_code == 400
    assert client.get(path + "/resources?source_format=uv&source_format=nuget-lock").status_code == 400
    for family in ("nuget", "composer", "generic"):
        items = _get(client, path + "/resources?ecosystem=" + family + "&limit=100").json()["items"]
        assert items and all(r["resource"]["purl"].startswith(f"pkg:{family}/") for r in items)
    nuget = next(item for item in evidence["items"] if item["name"] == "Drawing.Core")
    assert len(nuget["evidence"]) == 2 and nuget["role_state"] == "inferred"
    for ref in nuget["evidence"]:
        assert ref["source_sha256"] == sha256(files[ref["file_path"]]).hexdigest()
        assert ref["source_format"] == "nuget-lock" and ref["verification_status"] == "pending"
    field = record("field", path + "/evidence/" + nuget["evidence"][0]["evidence_id"])
    assert json.loads(field["excerpt"])["type"] == "Direct"
    assert {i["name"] for i in evidence["items"] if i["conflicts"]} == {"plot-core", "octave/renderer"}
    compat = record("compatibility", path + "/license-compatibility?target_license=MIT")
    assert any(row["name"] == "octave/renderer" and row["status"] == "INCOMPATIBLE" for row in compat["target_assessments"])
    for label in ("overview", "trends", "remediation-tasks"):
        record(label, "/api/v1/portfolio/" + label)
    series = next(p for p in responses["trends"]["body"]["projects"] if any(r["scan_id"] == sid for r in p["points"]))
    assert {r["scan_id"] for r in series["points"]} == {prior, sid}
    tasks = responses["remediation-tasks"]["body"]["items"]
    assert any(r["scan_id"] == sid and r["target"] == "composer:octave/renderer" and r["priority"] == "P0_BLOCKED" for r in tasks)
    assert all(r["scan_id"] != prior for r in tasks)
    downloads = {kind: roundtrip(_get(client, path + "/sbom?format=" + kind).content, kind) for kind in ("cyclonedx", "spdx")}
    downloads["bundle"] = verify_download(_get(client, path + "/distribution-bundle").content)
    with TestClient(gw, base_url=ORIGIN) as other:
        _register(other, "separate-lab")
        for suffix in ("/resources?source_format=nuget-lock", "/dependency-evidence?format=uv", "/distribution-bundle"):
            assert other.get(path + suffix).status_code == 404
        assert not _get(other, "/api/v1/portfolio/trends").json()["projects"]
        assert not _get(other, "/api/v1/portfolio/remediation-tasks").json()["items"]
    if target := os.environ.get("OPENGUARD_TASK103_CAPTURE"):
        Path(target).write_text(json.dumps({"schema": "task103-asgi/1", "scan_id": sid, "responses": responses,
                                          "downloads": downloads}, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def test_large_mixed_repository(gateway):
    client, _ = gateway
    token = _register(client, "studio-scale")
    files = mixed_files(scale=80)
    tick = perf_counter()
    tracemalloc.start()
    try:
        sid = _upload_zip(client, token, files, name="studio-scale.zip")
        elapsed = perf_counter() - tick
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    path = SCANS + sid
    full = []
    for offset in range(0, 500, 100):
        page = _get(client, path + f"/resources?limit=100&offset={offset}").json()
        full.extend(page["items"])
        if len(full) >= page["total_count"]:
            break
    assert len(full) == page["total_count"] == len({r["resource"]["id"] for r in full})
    libraries = [r for r in full if r["resource"]["component_type"] == "library"]
    formats = sorted({k for r in libraries for k in r["source_formats"]})
    assert len(libraries) >= 300 and len(formats) >= 11
    assert NEW_FORMATS | {"package-json", "go-mod", "cargo-toml", "maven-pom", "pyproject"} <= set(formats)
    assert all(r["resource"]["name"] != "Local.Project" for r in full)
    checks = _get(client, path + "/license-compatibility?target_license=MIT").json()
    assert checks["summary"]["incompatible_count"] >= 1
    sarif = _get(client, path + "/sarif?target_license=MIT").json()
    codes = sorted({r["ruleId"] for r in sarif["runs"][0]["results"]})
    assert {"OG-COMPAT-INCOMPATIBLE", "OG-COPYLEFT-STRONG", "OG-VERSION-CONFLICT", "OG-SCAN-DIAGNOSTIC"} <= set(codes)
    assert any(r["properties"].get("package_type") == "composer" for r in sarif["runs"][0]["results"])
    partial = _get(client, path).json()
    assert sum(g["code"] == "lock_version_conflict" for g in partial["errors"]) == 2
    assert any("invalid_document" in g["message"] for g in partial["errors"])
    metrics = {"scan_seconds": round(elapsed, 6), "scan_tracemalloc_peak_bytes": peak, "components": len(full),
               "input_members": len(files), "dependencies": len(libraries), "formats": formats, "status": partial["status"],
               "version_conflicts": 2, "sarif_rules": codes, "target": "MIT", "incompatible": checks["summary"]["incompatible_count"]}
    for kind in ("cyclonedx", "spdx"):
        body = _get(client, path + "/sbom?format=" + kind).content
        metrics[kind] = roundtrip(body, kind)
        assert metrics[kind]["nodes"] == len(full) + int(kind == "cyclonedx")
        assert metrics[kind]["purls"] >= 300
    metrics["bundle"] = verify_download(_get(client, path + "/distribution-bundle?target_license=MIT").content)
    metrics["scan_through_bundle_seconds"] = round(perf_counter() - tick, 6)
    if target := os.environ.get("OPENGUARD_TASK103_METRICS"):
        Path(target).write_text(json.dumps(metrics, indent=2, sort_keys=True) + "\n")


def test_invalid_files_stay_partial_and_keep_a_file_digest(gateway):
    client, _ = gateway
    token = _register(client, "format-limits")
    files = {f"bad-{n}/{name}": b'{"truncated":[' for n, name in enumerate(PARSERS)}
    files["outside/vcpkg.json"] = b"\x20" * (MAX_BYTES + 1)
    files["large/uv.lock"] = b"version=1\nx=" + b"[" * 7000 + b"]" * 7000
    files["nested/poetry.lock"] = b"[[package]]\n" * (MAX_NODES + 1)
    files["mixed/composer.lock"] = b'{"packages":[{"name":"bad/field","version":"v2.0","source":{"type":[]}}]}'
    sid = _upload_zip(client, token, files, name="malformed.zip")
    status = _get(client, SCANS + sid).json()
    assert status["status"] == "partial"
    errors = [e for e in status["errors"] if e["code"] == "multi_ecosystem_scan_partial"]
    assert any("input_limit_exceeded" in err["message"] for err in errors)
    ids = {eid for err in errors for eid in err["evidence_ids"]}
    assert len(ids) >= len(PARSERS) + 3
    for identifier in ids:
        entry = _get(client, SCANS + sid + "/evidence/" + identifier).json()
        assert entry["content_hash"]["value"] == sha256(files[entry["locator"]]).hexdigest()


def test_scope_noise_limits_and_same_directory_pairing(tmp_path):
    data = mixed_files()
    archive = tmp_path / "workspace.zip"
    files = {
        "cli/vcpkg.json": data["native/vcpkg.json"],
        "x/y/z/lib/composer.json": data["store/composer.json"],
        "x/y/z/lib/composer.lock": data["store/composer.lock"],
        "x/y/z/lib/nested/composer.lock": data["store/composer.lock"],
        "composer.json": encode({"name": "test/root", "version": "0.1", "license": "MIT"}),
        "different/composer.json": data["store/composer.json"],
        "another/composer.lock": data["store/composer.lock"],
    }
    for folder in NOISE_DIRS:
        files[f"cli/{folder}/vcpkg.json"] = encode({"name": "ignored", "dependencies": ["ignored"]})
    archive.write_bytes(packed(files))
    report = json.loads(cli("scan", archive, "--format", "json"))
    assert not any(row["name"] == "ignored" for row in report["components"])
    assert len(report["conflicts"]) == 1 and report["conflicts"][0]["status"] == "confirmed"
    assert any(item["code"] == "monorepo_depth_limit_exceeded" for item in report["diagnostics"])
    only = json.loads(cli("scan", archive, "--format", "json", "--single-root"))
    assert [row["name"] for row in only["components"]] == ["test/root"]
    many = tmp_path / "many.zip"
    many.write_bytes(packed({f"r{i:02}/vcpkg.json": data["native/vcpkg.json"] for i in range(17)}))
    limited = json.loads(cli("scan", many, "--format", "json"))
    assert len(limited["root_packages"]) == 16
    assert any(d["code"] == "monorepo_root_limit_exceeded" for d in limited["diagnostics"])


def test_diff_gate_real_git_pair_and_independent_paths(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", root, "-c", "user.name=Offline QA", "-c", "user.email=qa@example.com",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args], env=env, timeout=30,
        ).decode().strip()

    def commit(files, title):
        for name, data in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data if isinstance(data, bytes) else data.encode())
        git("add", "--all")
        git("commit", "--quiet", "-m", title)
        return git("rev-parse", "HEAD")

    git("init", "--quiet")
    source = mixed_files()
    base = commit({"store/composer.json": source["store/composer.json"], "native/vcpkg.json": source["native/vcpkg.json"]}, "Base")
    head = commit({"store/composer.lock": source["store/composer.lock"],
                   "desktop/packages.lock.json": source["desktop/packages.lock.json"]}, "Add lockfiles")
    docs = commit({"manual.txt": "Text only\n"}, "Manual")
    common = ("diff-gate", root, "--format", "json", "--usage", "distributed", "--target-license", "MIT")
    comment = tmp_path / "comment.md"
    result = json.loads(cli(*common, "--base", base, "--head", head, "--pr-comment", comment, code=1))
    assert result["decision"] == "BLOCKED" and "octave/renderer" in comment.read_text()
    assert {"DEPENDENCY_VERSION_CONFLICT", "LICENSE_INCOMPATIBLE"} <= {r["issue_code"] for r in result["new_findings"]}
    assert {row["ecosystem"] for row in result["introduced_dependencies"]} == {"composer", "nuget"}
    assert all("native/" not in path for row in result["new_findings"] for path in row["paths"])
    unchanged = json.loads(cli(*common, "--base", head, "--head", docs))
    assert unchanged["decision"] == "PASS" and unchanged["introduced_dependencies"] == []
    for path, expected in (("store/composer.lock", 1), ("manual.txt", 0)):
        listing = tmp_path / "changed.txt"
        listing.write_text(path + "\n")
        changes = json.loads(cli(*common, "--changed-files", listing, code=expected))
        assert bool(changes["new_findings"]) == bool(expected)
    assert git("status", "--porcelain") == ""


@pytest.mark.parametrize("purl", ["pkg:composer/foo/wrong@v1.0.0", "pkg:composer/foo/bar@v1.0.1",
                                  "pkg:composer/foo%2Fbar@v1.0.0", "pkg:composer/foo/bar@v1.0.0?download=1",
                                  "pkg:generic/foo/bar@v1.0.0", "pkg:nuget/foo/bar@v1.0.0"])
def test_import_rejects_substituted_coordinates(purl):
    obj = {"bomFormat": "CycloneDX", "specVersion": "1.5", "components": [
        {"name": "foo/bar", "version": "v1.0.0", "purl": purl, "bom-ref": "A"},
    ]}
    result = parse_cyclonedx_json(encode(obj))
    assert result.nodes[0].purl is None and "purl_identity_conflict" in {g.code for g in result.gaps}


def test_sibling_scopes_keep_independent_poetry_pins(tmp_path):
    files = {}
    for directory, declared, locked in [("a", "1.0", "1.0"), ("b", "2.0", "3.0")]:
        files[directory + "/pyproject.toml"] = (
            f'[tool.poetry]\nname="app-{directory}"\nversion="1.0"\n'
            f'[tool.poetry.dependencies]\nshared="{declared}"\n')
        files[directory + "/poetry.lock"] = (
            f'[metadata]\nlock-version="1.1"\n[[package]]\nname="shared"\nversion="{locked}"\ncategory="main"\n')
    path = tmp_path / "poetry.zip"
    path.write_bytes(packed(files))
    report = json.loads(cli("scan", path, "--format", "json"))
    conflict, = report["conflicts"]
    assert conflict["status"] == "confirmed" and conflict["declaration"]["version"] == "2.0"
    assert [ref["file_path"] for ref in conflict["declaration"]["evidence"]] == ["b/pyproject.toml"]
    assert [ref["file_path"] for ref in conflict["lock"]["evidence"]] == ["b/poetry.lock"]
    assert not any(e["code"] == "dependency_declaration_conflict" for e in report["diagnostics"])


def test_document_edge_bound_and_empty_internal_scope(tmp_path):
    raw = b'version=1\n[[package]]\nname="a"\nversion="1.0"\nsource={virtual="."}\ndependencies=[\n'
    with pytest.raises(ValueError, match="invalid_uv_dependencies|graph_limit_exceeded|structure_limit_exceeded"):
        parse_uv_lock(raw + b'{name="b"},\n' * (MAX_EDGES + 1) + b"]\n")
    archive = tmp_path / "internal.zip"
    archive.write_bytes(packed({
        "uv.lock": raw + b"]\n",
        "desktop/packages.lock.json": encode({"version": 1, "dependencies": {"net8.0": {"Self": {"type": "Project"}}}}),
    }))
    report = json.loads(cli("scan", archive, "--format", "json"))
    assert not report["components"] and report["scan"]["status"] == "partial"
    assert any("no_external_dependency_recorded" in d["message"] for d in report["diagnostics"])


def test_uri_and_token_data_never_become_output(tmp_path):
    secret = "gh" + "p_" + "q" * 36
    files = {"store/composer.lock": encode({"packages": [
        {"name": "p/tool", "version": "v1", "source": {"type": "git", "url": "https://example.invalid/?q=" + secret}},
    ]}), "etl/Pipfile.lock": encode({"_meta": {"pipfile-spec": 6}, "default": {secret: {"version": "==1.0"}}})}
    source = tmp_path / "drop.zip"
    source.write_bytes(packed(files))
    for mode in ("json", "cyclonedx", "spdx", "sarif"):
        body = cli("scan", source, "--format", mode)
        assert secret.encode() not in body and b"example.invalid/" not in body


def test_poetry_alternate_groups_and_unresolved_sources(tmp_path):
    archive = tmp_path / "dev.zip"
    archive.write_bytes(packed({
        "pyproject.toml": ("[tool.poetry]\nname='service'\nversion='1.0'\n[tool.poetry.group.quality.dependencies]\n"
                           "linter='2.0'\n[tool.poetry.dev-dependencies]\nformatter='^3.0'\n"),
        "poetry.lock": ("[metadata]\nlock-version='2.0'\n[[package]]\nname='linter'\nversion='1.0'\n"
                        "[[package]]\nname='formatter'\nversion='3.9'\n"),
    }))
    report = json.loads(cli("scan", archive, "--format", "json"))
    assert [conflict["name"] for conflict in report["conflicts"]] == ["linter"]
    assert report["conflicts"][0]["status"] == "confirmed"
    assert any(c["version"] is None and c["name"] == "formatter" for c in report["components"])


@pytest.mark.parametrize("first,second", [("A", "a"), ("Caf\u00e9", "Cafe\u0301")])
def test_implicit_directory_alias_cannot_join_different_roots(tmp_path, first, second):
    from app.ingestion.git_materializer import _parse_tree
    from app.ingestion.zip_preflight import preflight_zip
    from app.security.errors import IngestionSecurityError
    from app.security.limits import GitSafetyLimits, ZipSafetyLimits

    source = mixed_files()
    files = {f"apps/{first}/composer.json": source["store/composer.json"],
             f"apps/{second}/composer.lock": source["store/composer.lock"]}
    for i, items in enumerate((files, dict(reversed(files.items())))):
        archive = tmp_path / f"confusable-{i}.zip"
        archive.write_bytes(packed(items))
        with ZipFile(archive) as z, pytest.raises(IngestionSecurityError) as err:
            preflight_zip(z, ZipSafetyLimits())
        assert err.value.reason == "archive_duplicate_path"
        assert not cli("scan", archive, "--format", "json", code=2)
        listing = b"".join(b"100644 blob " + b"a" * 40 + b" 25\t" + p.encode() + b"\x00" for p in items)
        with pytest.raises(IngestionSecurityError) as err:
            _parse_tree(listing, GitSafetyLimits())
        assert err.value.reason == "git_entry_unsafe"

