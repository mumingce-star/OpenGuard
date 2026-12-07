"""Permanent offline coverage for modern lockfile scans and saved-run projections."""

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import perf_counter
import tracemalloc
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app.scanners.gradle_build import parse_gradle_build
from app.scanners.pnpm_lock import parse_pnpm_lock
from app.scanners.python_manifest import parse_requirements_observations
from app.scanners.yarn_lock import parse_yarn_lock
from app.persistence.zip_dispatch import ZipExecutionProfile
from app.api import create_app, create_default_app
from app.api.git_scan import GitScanRuntime
from app.ingestion import git_stream
from app.persistence import SQLiteScanRunRegistry
from test_a2_public_git_ingestion import _repository, git_api
from test_a3_durable_zip_dispatch import _wait_terminal
from test_task79_sbom_export import _roundtrip
from test_task86_workbench_backend import _assessment, _body, _register, gateway

REPO = Path(__file__).resolve().parents[3]
SCANS = "/api/v1/scans"
ACTUAL = (
    "LICENSE", "application/frontend/package.json", "application/frontend/pnpm-lock.yaml",
    "application/backend/pyproject.toml", "deployment/requirements.lock", "application/backend/java/pom.xml",
)
PNPM_V6 = b"""lockfileVersion: '6.1'
dependencies:
  '@scope/sample':
    specifier: 1.1.0
    version: 1.1.0(peer@2.0.0)
packages:
  /@scope/sample@1.1.0(peer@2.0.0):
    resolution: {integrity: sha512-fixture}
    dependencies:
      peer: 2.0.0
  /peer@2.0.0: {}
"""
YARN_CLASSIC = b"""# yarn lockfile v1
"@scope/piece@^1.0.0", "@scope/piece@~1.2.0":
  version "1.2.1"
  resolved "https://registry.yarnpkg.com/@scope/piece/-/piece-1.2.1.tgz#0123456789abcdef0123456789abcdef01234567"
  dependencies:
    word "^2.0.0"
word@^2.0.0:
  version "2.0.7"
"""
YARN_BERRY = b"""__metadata:
  version: 8
"left@npm:^1.0.0":
  version: 1.0.4
  resolution: "left@npm:1.0.4"
  optionalDependencies:
    right: "npm:^2.0.0"
"right@npm:^2.0.0":
  version: 2.0.2
  resolution: "right@npm:2.0.2"
"""


def _zip(files):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for path, content in sorted(files.items()):
            archive.writestr(path, content)
    return buffer.getvalue()


def _begin(client, files, *, mode=None, key=None, expected=202):
    data = {"source_type": "zip"}
    if mode is not None:
        data["single_root"] = mode
    if key is not None:
        data["idempotency_key"] = key
    response = client.post(SCANS, data=data, files={"file": ("task89-fixture.zip", _zip(files), "application/zip")})
    value = _body(response, expected)
    return SCANS + "/" + value["scan_id"] if expected == 202 else value


def _manifest(name, dependencies=None):
    return json.dumps({"name": name, "version": "1.0.0", "license": "MIT",
                       "dependencies": dependencies or {}}).encode()


def _status(client, path, mode, acceptable=("completed", "partial")):
    response = client.get(path)
    status = _body(response)
    assert status["scan_mode"] == mode and status["status"] in acceptable
    return response


def _wire_safe(data):
    serialized = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    assert all(b"/" + prefix not in serialized for prefix in (b"Users/", b"private/tmp/", b"home/runner/"))
    assert b"file:" + b"///" not in serialized


@pytest.fixture(scope="session")
def capture89():
    responses = {}
    measurements = {}

    def record(label, response, method, path, *, summary=None):
        assert label not in responses
        if summary is None:
            summary = response.json()
        _wire_safe(summary)
        headers = {k: v for k, v in response.headers.items() if k in {"cache-control", "content-type", "content-digest", "etag", "content-disposition"}}
        responses[label] = dict(method=method, path=path, status=response.status_code, headers=headers,
                                bytes=len(response.content), sha256=sha256(response.content).hexdigest(), body=summary)

    yield record, measurements
    if target := os.environ.get("OPENGUARD_TASK89_CAPTURE"):
        Path(target).write_text(json.dumps({
            "schema_version": "openguard-task89-asgi-capture/1",
            "transport": "in-process FastAPI/LocalAccountGateway ASGI",
            "data_scope": "TEST_ONLY", "responses": responses, "measurements": measurements,
        }, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def test_pnpm_v6_peer_locators_and_importer_edges():
    result = parse_pnpm_lock(PNPM_V6)
    assert result.status == "complete" and result.source_sha256 == sha256(PNPM_V6).hexdigest()
    assert [root.directory for root in result.importers] == [""]
    scoped = next(n for n in result.nodes if n.name == "@scope/sample")
    assert scoped.version == "1.1.0" and scoped.purl == "pkg:npm/%40scope/sample@1.1.0"
    assert {edge.parent for edge in result.edges} == {result.importers[0].instance_id, scoped.instance_id}


@pytest.mark.parametrize("version", ["5.4", "8.0", "latest", "10.0"])
def test_pnpm_rejects_unsupported_lockfile_version(version):
    with pytest.raises(ValueError, match="pnpm_lockfile_version_unsupported"):
        parse_pnpm_lock(f"lockfileVersion: '{version}'\n".encode())


@pytest.mark.parametrize("source", ["workspace:*", "link:../other", "file:local.tgz", "git+https://example.invalid/x",
                                    "https://example.invalid/a.tgz"])
def test_pnpm_nonregistry_direct_reference_keeps_unknown(source):
    data = f"""lockfileVersion: '9.0'
importers:
  .:
    dependencies:
      off:
        specifier: '{source}'
        version: 1.0.0
packages:
  off@1.0.0: {{}}
snapshots:
  off@1.0.0: {{}}
""".encode()
    result = parse_pnpm_lock(data)
    nodes = {node.instance_id: node for node in result.nodes}
    (direct,) = result.edges
    assert nodes[direct.child].version is None and nodes[direct.child].purl is None
    assert {gap.code for gap in result.gaps} == {"pnpm_dependency_target_unverified"}


@pytest.mark.parametrize("raw,reason", [
    (b"lockfileVersion: '9.0'\n" + b"#\n"*65_536, "line_limit_exceeded"),
    (b"x"*2_097_153, "input_limit_exceeded"),
    (b"lockfileVersion: '9.0'\npackages:\n  x@1.0.0: {}\n  x@1.0.0: {}\n", "lock_mapping_invalid"),
    (b"lockfileVersion: '9.0'\npackages:\n"+b"".join(f"  p{i}@1.0.0: {{}}\n".encode() for i in range(4097)),
     "graph_limit_exceeded"),
])
def test_pnpm_hard_parser_budgets_and_duplicate_keys(raw, reason):
    with pytest.raises(ValueError, match=reason):
        parse_pnpm_lock(raw)


@pytest.mark.parametrize("payload,dialect", [(YARN_CLASSIC, "yarn/classic-1"), (YARN_BERRY, "yarn/berry-8"),
    (YARN_BERRY.replace(b"version: 8", b"version: 4"), "yarn/berry-4"),
    (YARN_BERRY.replace(b"version: 8", b"version: 6"), "yarn/berry-6")])
def test_yarn_resolves_unique_descriptor_edges(payload, dialect):
    document = parse_yarn_lock(payload)
    assert (document.format, len(document.nodes), len(document.edges), document.gaps) == (dialect, 2, 1, ())
    assert all(node.purl for node in document.nodes)
    assert document.nodes[0].metadata


def test_yarn_local_and_patch_descriptors_are_unknown():
    document = parse_yarn_lock(b"""
__metadata:
  version: 8
"private@workspace:.":
  version: 1.0.0
  resolution: "private@workspace:."
"patched@patch:example":
  version: 1.2.0
  resolution: "patched@patch:example"
""")
    assert len(document.nodes) == len(document.gaps) == 2
    assert all(node.purl is None and node.version is None for node in document.nodes)


def test_python_lock_hash_lines_and_constraints():
    actual = (REPO / "deployment/requirements.lock").read_bytes()
    lock = parse_requirements_observations(actual, path="deployment/requirements.lock")
    assert lock.source_sha256 == sha256(actual).hexdigest() and len(lock.nodes) == 27 and not lock.gaps
    assert next(node for node in lock.nodes if node.name == "pytest").locator.endswith("#L22")
    multiline = b"module==1.1.0 \\\n --hash=sha256:" + b"a"*64 + b"\n-r unnested.txt\n"
    pin = parse_requirements_observations(multiline, path="requirements-dev.lock")
    assert pin.nodes[0].locator == "requirements-dev.lock#L1-L2" and pin.nodes[0].version == "1.1.0"
    assert pin.gaps[0].locator == "requirements-dev.lock#L3"
    constraints = parse_requirements_observations(b"module==1.1.0\nnot-installed>=3\n", path="constraints-prod.txt")
    assert len(constraints.nodes) == 2 and all(n.purl is None and n.version is None for n in constraints.nodes)


def test_gradle_comments_both_literal_forms_and_dynamic_bypaths():
    document = parse_gradle_build(b"""
/* dependencies { implementation("dev:commented:1") } */
dependencies {
  api("org.example:known:2.0.0")
  // api("dev:ignored:9")
  implementation group: "org.example", name: "groovy", version: '1.0'
  testImplementation(group = "org.example", name = "kotlin", version = "2.2")
  implementation("org.example:dynamic:$version")
  implementation(libs.reference)
  implementation(platform("org.example:bom:1"))
  implementation(enforcedPlatform("org.example:bom:3"))
  implementation(project(":child"))
  implementation("org.example:unversioned")
  if (useOther) { implementation("dev:conditional:9") }
}
""", path="project/build.gradle.kts")
    exact = {node.name: node.purl for node in document.nodes if node.purl}
    assert exact == {"org.example:known": "pkg:maven/org.example/known@2.0.0",
                     "org.example:groovy": "pkg:maven/org.example/groovy@1.0",
                     "org.example:kotlin": "pkg:maven/org.example/kotlin@2.2"}
    assert len(document.gaps) == 7 and all(g.code == "gradle_dynamic_dependency_unverified" for g in document.gaps)
    assert all(node.version is None for node in document.nodes if node.purl is None)


def _modern_project(count=88):
    packages = [f"wpack-{i:03}" for i in range(count)]
    data = ["lockfileVersion: '9.0'", "importers:", "  .:", "    dependencies:",
            f"      {packages[0]}:", "        specifier: 1.0.0", "        version: 1.0.0",
            "  apps/client:", "    dependencies:", f"      {packages[-1]}:", "        specifier: 2.0.0", "        version: 2.0.0"]
    data.extend(["packages:", *(f"  {name}@1.0.0: {{}}" for name in packages[:-1]),
                 f"  {packages[-1]}@2.0.0: {{}}", "snapshots:"])
    for name, successor in zip(packages[:-2], packages[1:-1]):
        data.extend([f"  {name}@1.0.0:", "    dependencies:", f"      {successor}: 1.0.0"])
    data.extend([f"  {packages[-2]}@1.0.0: {{}}", f"  {packages[-1]}@2.0.0: {{}}"])
    return {
        "LICENSE": (REPO / "LICENSE").read_bytes(), "package.json": _manifest("workspace-root", {packages[0]: "1.0.0"}),
        "apps/client/package.json": _manifest("workspace-client", {packages[-1]: "2.0.0"}),
        "pnpm-lock.yaml": ("\n".join(data) + "\n").encode(),
        "classic/package.json": _manifest("legacy-client"),
        "classic/yarn.lock": YARN_CLASSIC + b"\n" + b"".join(
            f"ycl-{i:03}@^1.0.0:\n  version \"1.0.1\"\n".encode() for i in range(60)),
        "berry/package.json": _manifest("berry-client"),
        "berry/yarn.lock": YARN_BERRY + b"\n" + b"".join(
            f'"ybe-{i:03}@npm:^1.0.0":\n  version: 1.0.1\n  resolution: "ybe-{i:03}@npm:1.0.1"\n'.encode() for i in range(59)),
        "python/requirements.lock": b"".join(f"pyl-{i:03}==1.2.0\n".encode() for i in range(78)),
        "python/constraints.txt": b"constraint-only>=5\n",
        "gradle/build.gradle":
            b"dependencies {\n" + b"".join(f'  implementation "org.test:g-{i:03}:1.2.0"\n'.encode() for i in range(20))
            + b"  implementation(libs.catalog)\n}\n",
        "gradle/gradle.lockfile": b"org.test:g-000:2.0.0=compileClasspath\n",
        "gradle/client/build.gradle.kts":
            b"dependencies {\n" + b"".join(f'  api("org.test:client-{i:03}:1.0")\n'.encode() for i in range(20)) + b"}\n",
    }


def _walk(client, path, **query):
    result = []
    cursor = None
    while True:
        page = _body(client.get(path, params=dict(query, **({"cursor": cursor} if cursor else {}))))
        result.extend(page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            assert len(result) == page["total"] == len({item["resource_id"] for item in result})
            return result


def _reports(client, path, record, versions, prefix="large"):
    create_path = f"{path}/assessments/{_assessment(client,path)}/report-v2"
    for version in versions:
        request = {"schema_version": version, "idempotency_key": f"task89-report-{version}"}
        created = client.post(create_path, json=request)
        payload = _body(created)
        assert payload["schema_version"] == version
        record(prefix + "_report_create_" + version, created, "POST", create_path)
        repeated = client.post(create_path, json=request)
        assert repeated.content == created.content
        for file in payload["artifacts"]:
            endpoint = file["href"]
            first, second = client.get(endpoint), client.get(endpoint)
            assert first.status_code == second.status_code == 200 and first.content == second.content
            _wire_safe(first.content)
            if file["format"] == "json" and version in {"1.1", "1.2"}:
                if prefix == "large":
                    assert b'"maven"' in first.content and b"build.gradle" in first.content
                else:
                    assert b"build.gradle" not in first.content
            record(f"{prefix}_report_{version}_{file['format']}", first, "GET", endpoint,
                   summary={"schema_version": version, "format": file["format"],
                            "byte_exact_reread": True, "raw_sha256": sha256(first.content).hexdigest()})


def test_large_project_all_api_projections_and_report_archives(gateway, capture89):
    client, _ = gateway
    _register(client, "task89-stress")
    record, metrics = capture89
    files = _modern_project()
    tracemalloc.start()
    started = perf_counter()
    try:
        path = _begin(client, files)
        elapsed = perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert elapsed < 120 and peak < 192 * 1024**2
    endpoint = path + "/dependency-evidence"
    response = client.get(endpoint, params={"limit": 5})
    legacy = _body(response)
    assert len(legacy)==10 and {"format", "q"}.isdisjoint(legacy) and legacy["total"] >= 300
    assert all(len(row)==14 and "source_format" not in row for row in legacy["items"])
    assert all(len(ref)==10 for item in legacy["items"] for ref in item["evidence"])
    record("large_dependency_legacy", response, "GET", endpoint + "?limit=5")
    response = client.get(endpoint, params={"format": "all", "limit": 5})
    enhanced = _body(response)
    assert enhanced["format"] == "all" and enhanced["total"] == legacy["total"]
    record("large_dependency_modern", response, "GET", endpoint + "?format=all&limit=5")
    for arguments in ({"format": "all", "cursor": legacy["next_cursor"]},
                      {"cursor": enhanced["next_cursor"]}, {"format": "pnpm", "cursor": enhanced["next_cursor"]}):
        _body(client.get(endpoint, params={"limit": 5, **arguments}), 400, "dependency_evidence_cursor_invalid")
    _body(client.get(endpoint, params={"format": "unsupported"}), 400)
    old = _walk(client, endpoint, limit=100)
    new = _walk(client, endpoint, limit=100, format="all")
    assert {row["resource_id"] for row in old} == {row["resource_id"] for row in new}
    formats = {f for row in new for f in row["source_formats"]}
    assert {"pnpm", "yarn", "requirements-lock", "constraints-txt", "gradle-build", "gradle-lock"} <= formats
    response = client.get(endpoint, params={"q": "G-000", "format": "gradle-build"})
    filtered = _body(response)
    row, = filtered["items"]
    assert (row["ecosystem"], row["name"], row["conflicts"][0]["status"]) == ("maven", "org.test:g-000", "confirmed")
    record("gradle_conflict_evidence", response, "GET", endpoint+"?q=G-000&format=gradle-build")
    resources = path + "/resources"
    first = client.get(resources, params={"q": "WPACK", "limit": 3, "offset": 0})
    second = client.get(resources, params={"q": "WPACK", "limit": 3, "offset": 3})
    a, b = _body(first), _body(second)
    assert a["total"] == b["total"] == 3 and a["total_count"] == b["total_count"] >= 88
    assert set(a["resource_source_formats"]).isdisjoint(b["resource_source_formats"])
    record("large_resources_page_1", first, "GET", resources+"?q=WPACK&limit=3&offset=0")
    record("large_resources_page_2", second, "GET", resources+"?q=WPACK&limit=3&offset=3")
    nested = client.get(resources, params={"root_path": "apps/client", "q": "wpack", "limit": 10})
    roots = _body(nested)
    assert {x["resource"]["name"] for x in roots["items"]} == {"wpack-087"}
    record("large_resources_root_filter", nested, "GET", resources+"?root_path=apps/client&q=wpack&limit=10")
    _body(client.get(resources, params={"root_path":"../outside"}), 400)
    _body(client.get(resources, params={"limit":101}), 422)
    for suffix in ("/license-compatibility", "/policy-evaluation", "/sarif"):
        reply = client.get(path+suffix)
        value = _body(reply)
        record("large_"+suffix[1:], reply, "GET", path+suffix)
        if suffix == "/sarif":
            artifacts = value["runs"][0]["artifacts"]
            assert any(a["location"]["uri"] == "gradle/build.gradle" for a in artifacts)
    for format in ("cyclonedx", "spdx"):
        reply = client.get(path+"/sbom", params={"format": format})
        assert reply.status_code == 200
        _, nodes, edges = _roundtrip(reply.content, format)
        named = {(nodes[a]["name"],nodes[b]["name"]) for a,b in edges}
        assert {("workspace-root","wpack-000"),("wpack-000","wpack-001"),("workspace-client","wpack-087")} <= named
        assert ("workspace-root","wpack-087") not in named and len(nodes) >= 300
        record("large_"+format, reply, "GET", path+"/sbom?format="+format,
               summary={"nodes":len(nodes),"edges":len(edges),"native_roundtrip":True})
    _reports(client, path, record, ("1.0", "1.1", "1.2"))
    metrics["large_project"] = {"universe":legacy["total"], "upload_pipeline_seconds":elapsed, "python_peak_bytes":peak}


def test_self_scan_actual_files_cli_and_asgi(tmp_path, gateway, capture89):
    actual = {path: (REPO / path).read_bytes() for path in ACTUAL}
    snapshot = tmp_path/"open-guard-original-layout.zip"
    snapshot.write_bytes(_zip(actual))
    cli = {}
    for format in ("json","sarif","cyclonedx","spdx"):
        result = subprocess.run([sys.executable,"-B",str(REPO/"openguard.py"),"scan",str(snapshot),"--format",format],
                                cwd=tmp_path, timeout=90, capture_output=True)
        assert result.returncode == 0 and not result.stderr, result.stderr
        _wire_safe(result.stdout)
        cli[format] = json.loads(result.stdout)
        if format in ("cyclonedx","spdx"):
            _, items, edges = _roundtrip(result.stdout, format)
            assert len(items) > 110 and edges
    paths = {ev["file_path"]: ev["source_sha256"] for row in cli["json"]["components"] for ev in row["evidence"]}
    assert all(paths[name] == sha256(actual[name]).hexdigest() for name in ("application/frontend/pnpm-lock.yaml", "deployment/requirements.lock"))
    assert sum(row["version"] is not None and any(ev["file_path"]=="deployment/requirements.lock" for ev in row["evidence"])
               for row in cli["json"]["components"]) == 27
    client, _ = gateway
    _register(client, "task89-dogfood")
    record, metrics = capture89
    path = _begin(client, actual, key="dogfood-modern")
    record("self_monorepo_status", _status(client,path,"monorepo"), "GET", path)
    response = client.get(path+"/resources", params={"limit":2})
    result = _body(response)
    assert {"application/backend","application/backend/java","application/frontend","deployment"} <= {
        row["root_path"] for row in result["project_roots"]}
    record("self_monorepo_resources", response, "GET", path+"/resources?limit=2")
    for format in ("pnpm","requirements-lock"):
        response = client.get(path+"/dependency-evidence", params={"format":format, "limit":100})
        page = _body(response)
        assert page["total"] == (86 if format == "pnpm" else 27)
        assert all(row["source_format"] == format for row in page["items"])
        record("self_"+format, response, "GET", path+"/dependency-evidence?format="+format+"&limit=100")
    single = _begin(client, actual, mode="true", key="dogfood-single")
    only_root = _status(client,single,"single-root",("failed",))
    assert any(e["code"]=="dependency_manifest_not_found" for e in only_root.json()["errors"])
    record("self_single_no_top_manifest", only_root, "GET", single)
    _begin(client, actual, mode="true", key="dogfood-modern", expected=409)
    _begin(client, actual, mode="yes", expected=422)
    metrics["self_input_sha256"] = {name:sha256(data).hexdigest() for name,data in actual.items()}


def test_single_root_workspace_does_not_adopt_excluded_importer(gateway,capture89):
    client, _ = gateway
    _register(client,"task89-single")
    record,_=capture89
    files=_modern_project(4)
    path=_begin(client,files,mode="true")
    record("single_root_status",_status(client,path,"single-root"),"GET",path)
    detail=client.get(path+"/dependency-evidence",params={"format":"pnpm"})
    items=_body(detail)["items"]
    assert {row["name"] for row in items}=={"wpack-000","wpack-001","wpack-002"}
    record("single_root_pnpm",detail,"GET",path+"/dependency-evidence?format=pnpm")
    for format in ("cyclonedx","spdx"):
        result=client.get(path+"/sbom",params={"format":format})
        report,_,edges=_roundtrip(result.content,format)
        assert edges and b"single-root" in result.content and b"wpack-003" not in result.content
    _reports(client,path,record,("1.2",),prefix="single")


def test_web_git_strict_bool_and_saved_scope(git_api, capture89):
    client,_,calls=git_api
    request={"source_type":"git","source":"https://github.com/example/isolated-git-fixture.git","idempotency_key":"task89-git"}
    rejected=client.post(SCANS,json=dict(request,single_root="true"))
    _body(rejected,422)
    accepted=_body(client.post(SCANS,json=dict(request,single_root=True)),202)
    path=SCANS+"/"+accepted["scan_id"]
    response=_status(client,path,"single-root")
    record,_=capture89
    record("git_single_root_status",response,"GET",path)
    _body(client.post(SCANS,json=request),409)
    assert calls==[request["source"]]


def test_durable_zip_execution_profile_preserves_legacy_wire():
    legacy=ZipExecutionProfile.from_provider(ai_requested=False,provider=None,ai_timeout_seconds=10)
    assert "single_root" not in legacy.as_payload()
    assert ZipExecutionProfile.from_payload(legacy.as_payload())==legacy
    new=ZipExecutionProfile.from_provider(ai_requested=False,provider=None,ai_timeout_seconds=10,single_root=True)
    assert new.as_payload()["single_root"] is True and ZipExecutionProfile.from_payload(new.as_payload())==new


def test_pnpm_importer_conflicts_are_bound_to_the_declaring_workspace(gateway):
    client, _ = gateway
    _register(client, "task89-workspace-conflict")
    lock = b"""lockfileVersion: '9.0'
importers:
  .:
    dependencies:
      reused:
        specifier: 1.0.0
        version: 1.0.0
  child:
    dependencies:
      reused:
        specifier: 2.0.0
        version: 2.0.0
packages:
  reused@1.0.0: {}
  reused@2.0.0: {}
snapshots:
  reused@1.0.0: {}
  reused@2.0.0: {}
"""
    files = {"package.json": _manifest("left", {"reused": "1.0.0"}),
             "child/package.json": _manifest("right", {"reused": "2.0.0"}), "pnpm-lock.yaml": lock}
    healthy = _begin(client, files)
    assert not any(e["code"] == "lock_version_conflict" for e in _body(client.get(healthy))["errors"])
    conflict = _begin(client, dict(files, **{"child/package.json": _manifest("right", {"reused": "3.0.0"})}))
    page = _body(client.get(conflict+"/dependency-evidence", params={"format":"pnpm"}))
    changed, = [row for row in page["items"] if row["conflicts"]]
    proof, = changed["conflicts"]
    assert proof["status"] == "confirmed"
    assert proof["declaration"]["evidence"][0]["file_path"] == "child/package.json"
    assert (proof["declaration"]["version"], proof["lock"]["version"]) == ("3.0.0", "2.0.0")


def test_single_root_skips_a_lock_with_only_a_nested_importer(gateway):
    client, _ = gateway
    _register(client, "task89-only-nested")
    files = {
        "package.json": _manifest("top-level"),
        "child/package.json": _manifest("child-level", {"onlychild": "2.0.0"}),
        "pnpm-lock.yaml": b"""lockfileVersion: '9.0'
importers:
  child:
    dependencies:
      onlychild:
        specifier: 2.0.0
        version: 2.0.0
packages:
  onlychild@2.0.0: {}
snapshots:
  onlychild@2.0.0: {}
""",
    }
    path = _begin(client, files, mode="true")
    assert _body(client.get(path+"/dependency-evidence", params={"format":"pnpm"}))["items"] == []


def test_pnpm_edge_hard_limit():
    packages = [f"unit-{i:04}" for i in range(3300)]
    rows = ["lockfileVersion: '6.0'", "importers:"]
    for i in range(5):
        rows.extend([f"  project-{i}:", "    dependencies:"])
        rows.extend(f"      {name}: 1.0.0" for name in packages)
    rows.append("packages:")
    rows.extend(f"  /{name}@1.0.0: {{}}" for name in packages)
    with pytest.raises(ValueError, match="graph_limit_exceeded"):
        parse_pnpm_lock(("\n".join(rows)+"\n").encode())


def test_single_root_durable_zip_worker(tmp_path, monkeypatch):
    os.chmod(tmp_path, 0o700)
    monkeypatch.setenv("OPENGUARD_ENABLE_DURABLE_ZIP", "1")
    monkeypatch.setenv("OPENGUARD_ENABLE_AI", "0")
    monkeypatch.setenv("OPENGUARD_ENABLE_PUBLIC_GIT", "0")
    app = create_default_app(data_dir=tmp_path)
    files = {"requirements.lock": b"top-lock==1.2.3\n", "nested/requirements.lock": b"ignored-lock==2.0\n"}
    with TestClient(app) as client:
        path = _begin(client, files, mode="true")
        registry = app.state.scan_api_service._registry
        result = _wait_terminal(registry,path.rsplit("/",1)[-1])
        assert {component.name for component in result.run.components} == {"top-lock"}
        _status(client,path,"single-root")


def test_real_local_git_objects_supply_modern_manifests_in_web_pipeline(tmp_path, monkeypatch):
    os.chmod(tmp_path, 0o700)
    source = _repository(tmp_path/"fixture-repo", {
        "package.json": _manifest("git-root").decode(), "yarn.lock": YARN_CLASSIC.decode(),
        "jvm/build.gradle.kts": 'dependencies { api("offline.fixture:static-lib:3.2") }\n',
        "python/requirements.lock": "git-pin==4.5.6\n",
    })

    class OfflineTransport:
        proxy_url = "http://127.0.0.1:1"
        evidence = (object(),)
        failure_reason = None

        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(git_stream, "TrustedEgressProxy", OfflineTransport)
    monkeypatch.setattr(git_stream.GitProcessRunner, "clone_no_checkout",
                        lambda runner, url, destination, **kwargs: shutil.copytree(source,destination))
    workspace = tmp_path/"git-work"
    workspace.mkdir(mode=0o700)
    registry = SQLiteScanRunRegistry(tmp_path/"scans.db")
    runtime = GitScanRuntime(registry, workspace_root=workspace)
    try:
        with TestClient(create_app(registry, git_runtime=runtime)) as client:
            request = {"source_type":"git","source":"https://github.com/example/task89-local-objects.git"}
            a = _body(client.post(SCANS,json=request),202)
            b = _body(client.post(SCANS,json=dict(request,single_root=True)),202)
            _status(client,SCANS+"/"+a["scan_id"],"monorepo")
            _status(client,SCANS+"/"+b["scan_id"],"single-root")
            multi = {(item.name,item.version) for item in registry.get(a["scan_id"]).run.components}
            single = {(item.name,item.version) for item in registry.get(b["scan_id"]).run.components}
            assert {("offline.fixture:static-lib","3.2"),("git-pin","4.5.6"),("@scope/piece","1.2.1")} <= multi
            assert single < multi and {("@scope/piece","1.2.1"),("word","2.0.7")} <= single
            assert {("offline.fixture:static-lib","3.2"),("git-pin","4.5.6")}.isdisjoint(single)
    finally:
        registry.close()
