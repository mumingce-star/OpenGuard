"""Private, bounded lock/SBOM observations; no installation or authorization claims.

Callers supply bytes from an authorized read session. This module never reads a
path, resolves a dependency, or changes the public Component/Evidence contract.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from urllib.parse import quote, unquote, urlsplit

from packaging.version import InvalidVersion, Version

from app.ai_bom import cdx_properties, spdx_properties, validate_lineage
from app.container_bom import cdx_container_properties, spdx_container_properties

from .ecosystem_coordinates import EXTENDED_TYPES, MULTI_ECOSYSTEMS, coordinate_key, exact_purl, extension_identity, sbom_name

MAX_BYTES = 2 * 1024 * 1024
MAX_NODES = 4096
MAX_EDGES = 16384
MAX_DEPTH = 48


@dataclass(frozen=True, order=True)
class Gap:
    code: str
    locator: str


@dataclass(frozen=True)
class Node:
    instance_id: str
    name: str
    version: str | None
    purl: str | None
    locator: str
    source_kind: str
    excerpt: str | None = None
    metadata: tuple[tuple[str, str], ...] = ()
    occurrences: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()
    declared_license: str | None = None


@dataclass(frozen=True, order=True)
class Edge:
    parent: str
    child: str
    locator: str


@dataclass(frozen=True)
class Importer:
    instance_id: str
    directory: str


@dataclass(frozen=True)
class RootObservation:
    name: str
    version: str | None
    purl: str
    fields: tuple[tuple[str, str | dict[str, str]], ...]
    license: tuple[str, str] | None = None


@dataclass(frozen=True)
class DependencyObservations:
    format: str
    source_path: str
    source_sha256: str
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    gaps: tuple[Gap, ...]
    semantics: str = "parsed_observation_not_installation_or_authorization"
    root: RootObservation | None = None
    importers: tuple[Importer, ...] = ()

    @property
    def status(self) -> str:
        return "partial" if self.gaps else "complete"


def relative_path(value: object) -> str:
    if (type(value) is not str or not value or len(value) > 1024
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or "\\" in value or ":" in value or value.startswith("/")
            or any(p in {"", ".", ".."} for p in value.split("/"))):
        raise ValueError("unsafe_source_path")
    return value


def _text(value: object) -> bool:
    return (type(value) is str and 0 < len(value) <= 2048
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _python_version(value: object) -> str | None:
    if not _text(value) or len(value) > 200 or value != value.strip():
        return None
    try:
        Version(value)
    except InvalidVersion:
        return None
    return value


def _bounded(value: object) -> None:
    stack = [(value, 0)]
    count = 0
    while stack:
        item, depth = stack.pop()
        count += 1
        if depth > MAX_DEPTH or count > 131072:
            raise ValueError("structure_limit_exceeded")
        if isinstance(item, dict):
            stack.extend((v, depth + 1) for v in item.values())
            if any(not _text(k) or any(0xD800 <= ord(c) <= 0xDFFF for c in k) for k in item):
                raise ValueError("invalid_key")
        elif isinstance(item, list):
            stack.extend((v, depth + 1) for v in item)
        elif isinstance(item, float) and not math.isfinite(item):
            raise ValueError("invalid_number")
        elif isinstance(item, str) and (len(item) > 8192 or any(0xD800 <= ord(c) <= 0xDFFF for c in item)):
            raise ValueError("invalid_string")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _load(raw: bytes, path: str, *, toml: bool = False) -> tuple[dict, str]:
    relative_path(path)
    if type(raw) is not bytes or len(raw) > MAX_BYTES:
        raise ValueError("input_limit_exceeded")
    try:
        text = raw.decode("utf-8")
        # Prevent quadratic work on extremely long dotted input before TOML
        # table expansion. Common lockfile records are far below these limits.
        if toml and any(len(line) > 262144 or line.partition("=")[0].count(".") > 128
                        for line in text.splitlines() if not line.lstrip().startswith("#")):
            raise ValueError("structure_limit_exceeded")
        data = tomllib.loads(text) if toml else json.loads(
            text, object_pairs_hook=_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid_json_number")),
        )
        if type(data) is not dict:
            raise ValueError("document_not_object")
        _bounded(data)
    except (UnicodeError, RecursionError, OverflowError, tomllib.TOMLDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid_document") from exc
    return data, hashlib.sha256(raw).hexdigest()


def _result(fmt, path, digest, nodes, edges, gaps):
    if len(nodes) > MAX_NODES or len(edges) > MAX_EDGES:
        raise ValueError("graph_limit_exceeded")
    unique = {}
    for edge in edges:
        key = (edge.parent, edge.child)
        if key in unique:
            gaps.append(Gap("duplicate_dependency_edge", edge.locator))
        else:
            unique[key] = edge
    return DependencyObservations(fmt, path, digest, tuple(nodes), tuple(sorted(unique.values())), tuple(sorted(set(gaps))))


def parse_uv_lock(raw: bytes, *, path: str = "uv.lock") -> DependencyObservations:
    """uv lock schema 1, revisions 1–3 (or legacy absent revision).

    Packages are separate instances by source and position. Conditional forks
    without a uniquely matching name/version/source remain unresolved.
    """
    data, digest = _load(raw, path, toml=True)
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("unsupported_uv_version")
    revision = data.get("revision", 1)
    if type(revision) is not int or revision not in (1, 2, 3):
        raise ValueError("unsupported_uv_revision")
    packages = data.get("package")
    if type(packages) is not list or len(packages) > MAX_NODES:
        raise ValueError("invalid_uv_packages")
    nodes, edges, gaps, entries = [], [], [], []
    names = {}
    for index, item in enumerate(packages):
        loc = f"{path}:/package/{index}"
        if not isinstance(item, dict) or not _text(item.get("name")):
            gaps.append(Gap("package_name_missing", loc)); continue
        name = item["name"]
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", name):
            gaps.append(Gap("package_name_invalid", loc)); continue
        name = re.sub(r"[-_.]+", "-", name).lower()
        version = _python_version(item.get("version"))
        if version is None:
            gaps.append(Gap("version_missing", loc + "/version"))
        source = item.get("source")
        if type(source) is not dict or len(source) != 1 or next(iter(source), None) not in {"registry", "git", "url", "editable", "virtual", "directory", "path"}:
            gaps.append(Gap("source_invalid", loc + "/source")); continue
        kind, value = next(iter(source.items()))
        if not _text(value):
            gaps.append(Gap("source_invalid", loc + "/source")); continue
        if kind in {"editable", "virtual", "directory", "path"}:
            try:
                if value != ".":
                    relative_path(value)
            except ValueError:
                gaps.append(Gap("workspace_path_unsafe", loc + "/source")); continue
        else:
            try:
                parsed = urlsplit(value)
                if (parsed.scheme not in ({"https", "http", "git+https"} if kind == "git" else {"https", "http"})
                        or not parsed.hostname or parsed.username or parsed.password or parsed.query and kind != "git"):
                    raise ValueError()
            except ValueError:
                gaps.append(Gap("source_url_unsupported", loc + "/source")); continue
        identity = f"uv:{index}"
        purl = f"pkg:pypi/{quote(name, safe='')}@{quote(version, safe='')}" if version else None
        if kind not in {"virtual", "registry"}:
            gaps.append(Gap("uv_non_registry_source", loc + "/source"))
        nodes.append(Node(identity, name, version, purl, loc, kind, metadata=(("source", kind), ("virtual_path", value))
                          if kind == "virtual" else (("source", kind),)))
        entries.append((identity, item, loc))
        # Index forks once so thousands of ambiguous references cannot
        # repeatedly walk every record with the same normalized name.
        for key_version in {None, version}:
            for key_source in (None, (kind, value)):
                names.setdefault((name, key_version, key_source), []).append(identity)
        if item.get("optional-dependencies") or item.get("dev-dependencies"):
            gaps.append(Gap("optional_or_dev_edges_not_extracted", loc))
    ref_count = 0
    for identity, item, loc in entries:
        dependencies = item.get("dependencies", [])
        if type(dependencies) is not list or len(dependencies) > MAX_EDGES:
            raise ValueError("invalid_uv_dependencies")
        for index, dep in enumerate(dependencies):
            ref_count += 1
            if ref_count > MAX_EDGES:
                raise ValueError("graph_limit_exceeded")
            position = f"{loc}/dependencies/{index}"
            if type(dep) is not dict or not _text(dep.get("name")):
                gaps.append(Gap("dependency_invalid", position)); continue
            name = re.sub(r"[-_.]+", "-", dep["name"]).lower()
            if ("version" in dep and _python_version(dep["version"]) is None) or (
                "source" in dep and (not isinstance(dep["source"], dict) or len(dep["source"]) != 1
                                     or not _text(next(iter(dep["source"].values()))))
            ):
                gaps.append(Gap("dependency_invalid", position))
                continue
            key_source = next(iter(dep["source"].items())) if "source" in dep else None
            choices = names.get((name, dep.get("version"), key_source), ())
            if len(choices) != 1:
                gaps.append(Gap("dependency_ambiguous" if choices else "dependency_unresolved", position))
            else:
                edges.append(Edge(identity, choices[0], position))
            if "marker" in dep:
                gaps.append(Gap("conditional_edge_not_evaluated", position))
            if len(edges) > MAX_EDGES:
                raise ValueError("graph_limit_exceeded")
    return _result(f"uv/1.revision-{revision}", path, digest, nodes, edges, gaps)


def parse_cyclonedx_json(raw: bytes, *, path: str = "bom.json") -> DependencyObservations:
    """CycloneDX JSON 1.5 flat components/dependencies; never license admission.

    Unsupported nesting, identity details and locations are explicit gaps. IDs
    are bom-ref, never package names; equal names do not collapse instances.
    """
    data, digest = _load(raw, path)
    return _cyclonedx(data, path, digest, "cyclonedx-json/1.5")


def _cyclonedx(data, path, digest, format):
    if data.get("bomFormat") != "CycloneDX" or data.get("specVersion") != "1.5":
        raise ValueError("unsupported_cyclonedx_version")
    components = data.get("components", [])
    dependencies = data.get("dependencies", [])
    if type(components) is not list or type(dependencies) is not list or len(components) > MAX_NODES or len(dependencies) > MAX_EDGES:
        raise ValueError("graph_limit_exceeded")
    nodes, edges, gaps = [], [], []
    known = set()
    root = data.get("metadata", {}).get("component") if isinstance(data.get("metadata", {}), dict) else None
    items = [(entry, f"{path}:/components/{i}") for i, entry in enumerate(components)]
    if root is not None:
        items.insert(0, (root, f"{path}:/metadata/component"))
    for item, loc in items:
        if type(item) is not dict or not _text(item.get("name")) or not _text(item.get("bom-ref")):
            gaps.append(Gap("component_identity_missing", loc)); continue
        ref = item["bom-ref"]
        if ref in known:
            raise ValueError("duplicate_bom_ref")
        known.add(ref)
        version = item.get("version")
        if not _text(version):
            version = None
            gaps.append(Gap("version_missing", loc + "/version"))
        name = item["name"]
        purl = item.get("purl")
        kind = purl.partition("/")[0].removeprefix("pkg:") if isinstance(purl, str) else None
        if kind in EXTENDED_TYPES:
            if item.get("group") and kind == "composer" and "/" not in name:
                name = f"{item['group']}/{name}"
            if (item.get("group") and (kind != "composer" or item["group"] != name.partition("/")[0])
                    or extension_identity(purl, name, version) != kind):
                gaps.append(Gap("purl_identity_conflict", loc + "/purl"))
                purl = None
        elif kind in MULTI_ECOSYSTEMS:
            coordinate = exact_purl(purl)
            if coordinate is None:
                gaps.append(Gap("purl_unsupported", loc + "/purl"))
                purl = None
            else:
                ecosystem, canonical_name, pversion = coordinate
                if sbom_name(ecosystem, name, item.get("group")) != canonical_name or pversion != version:
                    gaps.append(Gap("purl_identity_conflict", loc + "/purl"))
                    purl = None
                else:
                    name = canonical_name
                    purl = f"{coordinate_key(ecosystem, name)}@{quote(version, safe='')}"
        elif purl is not None:
            # Deliberately narrow identity validation; do not normalize unsupported
            # qualifiers, subpaths or percent-encoded delimiters into false matches.
            if not _text(purl) or not re.fullmatch(r"pkg:(npm|pypi)/[^?#\s]+@[^@/?#\s]+", purl):
                gaps.append(Gap("purl_unsupported", loc + "/purl")); purl = None
            else:
                package, _, pversion = purl.rpartition("@")
                pname = unquote(package.split("/", 1)[1])
                declared = (str(item.get("group")) + "/" if item.get("group") else "") + item["name"]
                if package.startswith("pkg:pypi/"):
                    pname, declared = [re.sub(r"[-_.]+", "-", x).lower() for x in (pname, declared)]
                if pname != declared or unquote(pversion) != version:
                    gaps.append(Gap("purl_identity_conflict", loc + "/purl")); purl = None
        if item.get("components"):
            gaps.append(Gap("nested_components_unsupported", loc + "/components"))
        if item.get("evidence") or item.get("properties"):
            gaps.append(Gap("component_locations_not_verified", loc))
        node_meta = ()
        if format == "cyclonedx-json/1.5":
            ai_meta = cdx_properties(item)
            cnt_meta = cdx_container_properties(item)
            if ai_meta and cnt_meta:
                raise ValueError("invalid_mixed_bom_properties")
            node_meta = ai_meta or cnt_meta
        nodes.append(Node(ref, name, version, purl, loc, "sbom", metadata=node_meta))
    seen = set()
    for i, item in enumerate(dependencies):
        loc = f"{path}:/dependencies/{i}"
        if type(item) is not dict or not _text(item.get("ref")) or type(item.get("dependsOn")) is not list:
            gaps.append(Gap("dependency_invalid", loc)); continue
        if item["ref"] in seen:
            gaps.append(Gap("duplicate_dependency_record", loc))
            continue
        seen.add(item["ref"])
        if item["ref"] not in known:
            gaps.append(Gap("dependency_parent_unresolved", loc)); continue
        if len(item["dependsOn"]) > MAX_EDGES:
            raise ValueError("graph_limit_exceeded")
        targets = set()
        for j, child in enumerate(item["dependsOn"]):
            position = f"{loc}/dependsOn/{j}"
            if not _text(child) or child not in known:
                gaps.append(Gap("dependency_unresolved", position)); continue
            if child in targets:
                gaps.append(Gap("duplicate_dependency_edge", position)); continue
            targets.add(child)
            edges.append(Edge(item["ref"], child, position))
            if len(edges) > MAX_EDGES:
                raise ValueError("graph_limit_exceeded")
    if not dependencies:
        gaps.append(Gap("dependency_graph_not_provided", path + ":/dependencies"))
    if format == "cyclonedx-json/1.5":
        validate_lineage(nodes, edges)
    return _result(format, path, digest, nodes, edges, gaps)


def parse_cyclonedx_xml(raw: bytes, *, path: str = "bom.xml") -> DependencyObservations:
    """CycloneDX XML 1.5 flat graph. Locators address the equivalent field projection."""
    relative_path(path)
    if type(raw) is not bytes or len(raw) > MAX_BYTES:
        raise ValueError("input_limit_exceeded")
    try:
        text = raw.decode("utf-8")
        # UTF-8 only, no DTD (internal or external), entities or XInclude.
        if "\0" in text or re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I):
            raise ValueError("xml_dtd_or_entity_forbidden")
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError, RecursionError) as exc:
        raise ValueError("invalid_xml_document") from exc
    ns = "{http://cyclonedx.org/schema/bom/1.5}"
    if root.tag != ns + "bom":
        raise ValueError("unsupported_cyclonedx_version")
    stack = [(root, 0)]
    count = 0
    while stack:
        element, depth = stack.pop()
        count += 1
        if depth > MAX_DEPTH or count > 131072:
            raise ValueError("structure_limit_exceeded")
        if element.tag == "{http://www.w3.org/2001/XInclude}include":
            raise ValueError("xml_xinclude_forbidden")
        stack.extend((child, depth + 1) for child in element)

    def exactly_one(element, tag):
        items = element.findall(ns + tag)
        if len(items) > 1:
            raise ValueError("duplicate_xml_field")
        return items[0] if items else None

    def component(element):
        item = {"bom-ref": element.get("bom-ref")}
        for field in ("name", "group", "version", "purl"):
            child = exactly_one(element, field)
            if child is not None:
                if len(child):
                    raise ValueError("invalid_xml_component_field")
                item[field] = child.text
        for field in ("components", "evidence", "properties"):
            if exactly_one(element, field) is not None:
                item[field] = True
        return item

    components = exactly_one(root, "components")
    metadata = exactly_one(root, "metadata")
    dependencies = exactly_one(root, "dependencies")
    project = exactly_one(metadata, "component") if metadata is not None else None
    projected = {
        "bomFormat": "CycloneDX", "specVersion": "1.5",
        "components": [component(item) for item in components.findall(ns + "component")] if components is not None else [],
        "dependencies": [{"ref": item.get("ref"), "dependsOn": [child.get("ref") for child in item.findall(ns + "dependency")]}
                         for item in dependencies.findall(ns + "dependency")] if dependencies is not None else [],
    }
    if project is not None:
        projected["metadata"] = {"component": component(project)}
    _bounded(projected)
    return _cyclonedx(projected, path, hashlib.sha256(raw).hexdigest(), "cyclonedx-xml/1.5")


def _hashes(item, loc, gaps):
    values = item.get("hashes", [])
    if not isinstance(values, list) or len(values) > MAX_NODES:
        raise ValueError("invalid_pipfile_hashes")
    if any(not isinstance(h, str) or not re.fullmatch(r"sha256:[A-Fa-f0-9]{64}|sha512:[A-Fa-f0-9]{128}", h) for h in values):
        gaps.append(Gap("pipfile_hash_invalid", loc + "/hashes"))
        return {}
    if not values:
        return {}
    values = sorted(values)
    # An excerpt has a fixed budget. Never drop the full-set digest or
    # present a partial list as if it were complete.
    return {"hashes_sha256": hashlib.sha256("\n".join(values).encode()).hexdigest(),
            "hash_count": str(len(values)), "first_hash": values[0]}


def _poetry_edges(entries, choices, gaps):
    edges, visited = [], 0
    for parent, loc, dependencies in entries:
        if not isinstance(dependencies, dict):
            gaps.append(Gap("dependency_invalid", loc + "/dependencies"))
            continue
        for token, selector in sorted(dependencies.items()):
            visited += 1
            if visited > MAX_EDGES:
                raise ValueError("graph_limit_exceeded")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", token):
                gaps.append(Gap("dependency_invalid", loc + "/dependencies"))
                continue
            position = loc + "/dependencies/" + token
            name = re.sub(r"[-_.]+", "-", token).lower()
            if isinstance(selector, dict):
                if set(selector) - {"version"}:
                    gaps.append(Gap("conditional_edge_not_evaluated", position))
                selector = selector.get("version")
            if not isinstance(selector, str) or not selector.strip():
                gaps.append(Gap("dependency_invalid", position))
                continue
            # Exact pins can choose between forks; never solve ranges, markers
            # or extras here. Other links require exactly one named target.
            expected = _python_version(selector.removeprefix("=="))
            matches = choices.get((name, expected), ())
            if len(matches) != 1 or not matches[0].version:
                gaps.append(Gap("dependency_ambiguous" if matches else "dependency_unresolved", position))
                continue
            edges.append(Edge(parent, matches[0].instance_id, position))
    return edges


def parse_python_lock(raw: bytes, *, format: str, path: str) -> DependencyObservations:
    """Observe native lock records; retain source and scope, do not run a resolver."""
    if format == "uv":
        return parse_uv_lock(raw, path=path)
    if format not in {"poetry", "pdm", "pipfile"}:
        raise ValueError("unsupported_format")
    data, digest = _load(raw, path, toml=format != "pipfile")
    nodes, gaps, entries = [], [], []
    if format == "pipfile":
        meta = data.get("_meta")
        if not isinstance(meta, dict) or type(meta.get("pipfile-spec")) is not int or meta["pipfile-spec"] != 6:
            raise ValueError("unsupported_pipfile_version")
        if not any(key in data for key in ("default", "develop")):
            raise ValueError("invalid_pipfile_group")
        for group in ("default", "develop"):
            values = data.get(group, {})
            if not isinstance(values, dict):
                raise ValueError("invalid_pipfile_group")
            if len(values) + len(entries) > MAX_NODES:
                raise ValueError("graph_limit_exceeded")
            for name, item in sorted(values.items()):
                if not isinstance(item, dict):
                    raise ValueError("invalid_pipfile_entry")
                entries.append(({**item, "name": name}, f"{path}:/{group}/{name}", group))
        fmt = "pipfile/6"
    else:
        metadata = data.get("metadata")
        key = "lock-version" if format == "poetry" else "lock_version"
        revision = metadata.get(key) if isinstance(metadata, dict) else None
        if not isinstance(revision, str) or not (
            format == "poetry" and re.fullmatch(r"[12]\.[0-9]{1,2}", revision)
            or format == "pdm" and revision == "4.5"
        ):
            raise ValueError(f"unsupported_{format}_version")
        packages = data.get("package")
        if not isinstance(packages, list) or len(packages) > MAX_NODES:
            raise ValueError("invalid_python_packages")
        entries = [(item, f"{path}:/package/{i}", "") for i, item in enumerate(packages)]
        fmt = f"{format}/{revision}"
    requests, choices = [], {}
    for index, (item, loc, group) in enumerate(entries):
        if not isinstance(item, dict) or not _text(item.get("name")) or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", item["name"]):
            gaps.append(Gap("package_name_invalid", path)); continue
        name = re.sub(r"[-_.]+", "-", item["name"]).lower()
        version = item.get("version")
        fields = {}
        if format == "pipfile":
            external = any(field in item for field in ("git", "path", "file", "url", "ref", "hg", "svn", "bzr")) or item.get("editable", False) is not False
            version = version[2:] if not external and isinstance(version, str) and version.startswith("==") else None
            fields = {"group": group, **_hashes(item, loc, gaps)}
            if external:
                gaps.append(Gap("pipfile_version_not_locked", loc))
        if format == "poetry":
            groups = item.get("groups", [item["category"]] if "category" in item else [])
            if (not isinstance(groups, list) or len(groups) > 32 or
                    any(not isinstance(g, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", g) for g in groups)):
                gaps.append(Gap("poetry_groups_invalid", loc))
            elif groups:
                fields["groups"] = ",".join(sorted(set(groups)))
        version = _python_version(version)
        if version is None:
            gaps.append(Gap("version_missing", loc + "/version"))
        purl = f"pkg:pypi/{quote(name, safe='')}@{quote(version, safe='')}" if version else None
        node = Node(f"{format}:{index}", name, version, purl, loc, "lock", metadata=tuple(sorted(fields.items())))
        nodes.append(node)
        for key_version in {None, version}:
            choices.setdefault((name, key_version), []).append(node)
        if format == "poetry" and "dependencies" in item:
            requests.append((node.instance_id, loc, item["dependencies"]))
        if any(field in item for field in ("source", "git", "path", "file", "url", "index")) or item.get("editable"):
            gaps.append(Gap("package_source_not_bound", loc))
        if item.get("markers") or item.get("marker"):
            gaps.append(Gap("package_condition_not_evaluated", loc))
    edges = _poetry_edges(requests, choices, gaps) if format == "poetry" else []
    if format == "pdm" or (format == "poetry" and not requests and any(len(v) > 1 for v in choices.values())):
        gaps.append(Gap("dependency_graph_not_extracted", path))
    return _result(fmt, path, digest, nodes, edges, gaps)


def parse_npm_lock_v1(raw: bytes, *, path: str = "package-lock.json") -> DependencyObservations:
    """npm lock/shrinkwrap v1: nested installed-layout observations, not installs.

    A requires edge resolves only to an exact nested/ancestor instance with a
    matching exact version. Ranges and aliases stay unknown without a resolver.
    """
    data, digest = _load(raw, path)
    if type(data.get("lockfileVersion")) is not int or data["lockfileVersion"] != 1:
        raise ValueError("unsupported_npm_lock_version")
    dependencies = data.get("dependencies")
    if type(dependencies) is not dict:
        raise ValueError("invalid_npm_dependencies")
    nodes, edges, gaps, entries, by_scope = [], [], [], [], {}
    stack = [(dependencies, (), path + ":/dependencies")]
    while stack:
        values, scope, prefix = stack.pop()
        if type(values) is not dict:
            raise ValueError("invalid_npm_dependencies")
        for name, item in sorted(values.items()):
            loc = prefix + "/" + name.replace("~", "~0").replace("/", "~1")
            if not re.fullmatch(r"(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]*", name) or type(item) is not dict:
                gaps.append(Gap("package_name_invalid", loc)); continue
            version = item.get("version")
            if not _text(version) or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.+-]+)?", version):
                version = None
                gaps.append(Gap("version_or_alias_unsupported", loc + "/version"))
            identity = "npm:" + "/node_modules/".join((*scope, name))
            purl = f"pkg:npm/{quote(name, safe='/')}@{quote(version, safe='')}" if version else None
            node = Node(identity, name, version, purl, loc, "lock")
            nodes.append(node)
            by_scope[(scope, name)] = node
            entries.append((node, scope, item))
            if len(nodes) > MAX_NODES:
                raise ValueError("graph_limit_exceeded")
            if "dependencies" in item:
                stack.append((item["dependencies"], (*scope, name), loc + "/dependencies"))
    for node, scope, item in entries:
        requires = item.get("requires", {})
        if not isinstance(requires, dict):
            gaps.append(Gap("dependency_invalid", node.locator + "/requires")); continue
        for name, constraint in requires.items():
            loc = node.locator + "/requires/" + name.replace("~", "~0").replace("/", "~1")
            parent_scope = (*scope, node.name)
            found = None
            while True:
                found = by_scope.get((parent_scope, name))
                if found is not None or not parent_scope:
                    break
                parent_scope = parent_scope[:-1]
            if found is None:
                gaps.append(Gap("dependency_unresolved", loc))
            elif found.version is None or constraint != found.version:
                gaps.append(Gap("dependency_constraint_unverified", loc))
            else:
                edges.append(Edge(node.instance_id, found.instance_id, loc))
            if len(edges) > MAX_EDGES:
                raise ValueError("graph_limit_exceeded")
    return _result("npm-lock/1", path, digest, nodes, edges, gaps)


def _spdx(data, path, digest, fmt, positions=None):
    if data.get("spdxVersion") != "SPDX-2.3":
        raise ValueError("unsupported_spdx_version")
    packages = data.get("packages", [])
    relationships = data.get("relationships", [])
    if type(packages) is not list or type(relationships) is not list or len(packages) > MAX_NODES or len(relationships) > MAX_EDGES:
        raise ValueError("graph_limit_exceeded")
    projected, dependencies, gaps = [], [], []
    node_locs, edge_locs = {}, []
    metadata = {}
    for idx, item in enumerate(packages):
        loc = positions[0][idx] if positions else f"{path}:/packages/{idx}"
        ident = item.get("SPDXID") if type(item) is dict else None
        if not _text(ident) or not re.fullmatch(r"SPDXRef-[A-Za-z0-9.-]+", ident):
            gaps.append(Gap("component_identity_missing", loc)); continue
        if ident in node_locs:
            raise ValueError("duplicate_spdx_id")
        node_locs[ident] = loc
        if fmt == "spdx-json/2.3":
            ai_meta = spdx_properties(item)
            cnt_meta = spdx_container_properties(item)
            if ai_meta and cnt_meta:
                raise ValueError("invalid_mixed_bom_properties")
            metadata[ident] = ai_meta or cnt_meta
        external = item.get("externalRefs", [])
        if type(external) is not list:
            raise ValueError("spdx_external_refs_invalid")
        purls = [ref.get("referenceLocator") for ref in external if type(ref) is dict
                 and ref.get("referenceCategory") == "PACKAGE-MANAGER" and ref.get("referenceType") == "purl"]
        entry = {"bom-ref": ident, "name": item.get("name"), "version": item.get("versionInfo")}
        if len(purls) == 1 and _text(purls[0]):
            entry["purl"] = purls[0]
        elif purls:
            gaps.append(Gap("purl_ambiguous_or_invalid", loc))
        projected.append(entry)
    by_parent = {}
    for idx, item in enumerate(relationships):
        loc = positions[1][idx] if positions else f"{path}:/relationships/{idx}"
        if type(item) is not dict or not all(_text(item.get(key)) for key in ("spdxElementId", "relationshipType", "relatedSpdxElement")):
            gaps.append(Gap("dependency_invalid", loc)); continue
        parent, kind, child = (item[key] for key in ("spdxElementId", "relationshipType", "relatedSpdxElement"))
        if kind == "DEPENDENCY_OF":
            parent, child = child, parent
        elif kind in {"DESCRIBES", "DESCRIBED_BY"}:
            continue
        elif kind != "DEPENDS_ON":
            gaps.append(Gap("relationship_not_extracted", loc)); continue
        by_parent.setdefault(parent, []).append((child, loc))
    for parent, refs in by_parent.items():
        dependencies.append({"ref": parent, "dependsOn": [child for child, _ in refs]})
        edge_locs.append([loc for _, loc in refs])
    result = _cyclonedx({"bomFormat": "CycloneDX", "specVersion": "1.5", "components": projected,
                         "dependencies": dependencies}, path, digest, fmt)
    def original(locator):
        field = locator.removeprefix(path + ":/").split("/")
        if field[0] == "components" and len(field) > 1:
            return node_locs[projected[int(field[1])]["bom-ref"]]
        if field[0] == "dependencies" and len(field) > 1:
            entries = edge_locs[int(field[1])]
            return entries[int(field[3])] if len(field) > 3 else entries[0]
        return path

    nodes = [replace(n, locator=node_locs[n.instance_id], metadata=metadata.get(n.instance_id, ())) for n in result.nodes]
    edges = [replace(e, locator=original(e.locator)) for e in result.edges]
    if fmt == "spdx-json/2.3":
        validate_lineage(nodes, edges)
    return _result(fmt, path, digest, nodes, edges, gaps + [Gap(g.code, original(g.locator)) for g in result.gaps])


def parse_spdx_json(raw: bytes, *, path: str = "sbom.spdx.json") -> DependencyObservations:
    data, digest = _load(raw, path)
    return _spdx(data, path, digest, "spdx-json/2.3")


def parse_spdx_tag_value(raw: bytes, *, path: str = "sbom.spdx") -> DependencyObservations:
    """SPDX 2.3 tag/value package sections and simple dependency relationships."""
    relative_path(path)
    if type(raw) is not bytes or len(raw) > MAX_BYTES:
        raise ValueError("input_limit_exceeded")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("invalid_document") from exc
    packages, relationships, package_locs, relationship_locs = [], [], [], []
    data = {"packages": packages, "relationships": relationships}
    current = None
    block = False
    for line_number, line in enumerate(text.split("\n"), 1):
        if len(line) > 8192 or line_number > 131072:
            raise ValueError("structure_limit_exceeded")
        line = line.rstrip("\r")
        if block:
            if line.endswith("</text>"):
                block = False
            continue
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition(": ")
        if not sep or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", key):
            raise ValueError("invalid_spdx_tag_value")
        if value.startswith("<text>"):
            if key in {"SPDXVersion", "PackageName", "SPDXID", "PackageVersion", "ExternalRef", "Relationship"}:
                raise ValueError("unexpected_multiline_spdx_field")
            block = not value.endswith("</text>")
            continue
        if key == "SPDXVersion":
            if "spdxVersion" in data:
                raise ValueError("duplicate_spdx_tag")
            data["spdxVersion"] = value
        elif key == "PackageName":
            current = {"name": value, "externalRefs": []}
            packages.append(current)
            package_locs.append(f"{path}#L{line_number}")
        elif key in {"FileName", "SnippetSPDXID", "LicenseID", "Annotator"}:
            current = None
        elif current is not None and key in {"SPDXID", "PackageVersion"}:
            field = "SPDXID" if key == "SPDXID" else "versionInfo"
            if field in current:
                raise ValueError("duplicate_spdx_tag")
            current[field] = value
        elif current is not None and key == "ExternalRef":
            parts = value.split(maxsplit=2)
            if len(parts) != 3:
                raise ValueError("spdx_external_refs_invalid")
            current["externalRefs"].append(dict(zip(("referenceCategory", "referenceType", "referenceLocator"), parts)))
        elif key == "Relationship":
            parts = value.split()
            if len(parts) != 3:
                raise ValueError("spdx_relationship_invalid")
            relationships.append(dict(zip(("spdxElementId", "relationshipType", "relatedSpdxElement"), parts)))
            relationship_locs.append(f"{path}#L{line_number}")
    if block:
        raise ValueError("unterminated_spdx_text")
    return _spdx(data, path, hashlib.sha256(raw).hexdigest(), "spdx-tag-value/2.3", (package_locs, relationship_locs))


def read_dependency_observations(session, path: str, *, format: str, allow_nested_root: bool = False) -> DependencyObservations:
    """Read exactly one whitelisted inventory entry through A2's capability."""
    relative_path(path)
    readers = {"uv": parse_uv_lock, "cyclonedx-json": parse_cyclonedx_json, "cyclonedx-xml": parse_cyclonedx_xml,
               "spdx-json": parse_spdx_json, "spdx-tag-value": parse_spdx_tag_value, "npm-v1": parse_npm_lock_v1}
    for kind in ("poetry", "pdm", "pipfile"):
        readers[kind] = lambda raw, path, kind=kind: parse_python_lock(raw, format=kind, path=path)
    if format in {"composer-lock", "composer-json", "nuget-lock", "vcpkg"}:
        from .modern_packages import parse_composer_lock, parse_composer_json, parse_nuget_lock, parse_vcpkg
        readers.update({"composer-lock": parse_composer_lock, "composer-json": parse_composer_json,
                        "nuget-lock": parse_nuget_lock, "vcpkg": parse_vcpkg})
    elif format == "pnpm":
        from .pnpm_lock import parse_pnpm_lock
        readers["pnpm"] = parse_pnpm_lock
    elif format == "yarn":
        from .yarn_lock import parse_yarn_lock
        readers["yarn"] = parse_yarn_lock
    elif format in {"requirements-lock", "constraints-txt"}:
        from .python_manifest import parse_requirements_observations
        readers[format] = parse_requirements_observations
    elif format == "gradle-build":
        from .gradle_build import parse_gradle_build
        readers["gradle-build"] = parse_gradle_build
    elif format in {"go-mod", "go-sum"}:
        from .go_dependencies import parse_go_mod, parse_go_sum
        readers.update({"go-mod": parse_go_mod, "go-sum": parse_go_sum})
    elif format in {"cargo-toml", "cargo-lock"}:
        from .cargo_dependencies import parse_cargo_lock, parse_cargo_toml
        readers.update({"cargo-toml": parse_cargo_toml, "cargo-lock": parse_cargo_lock})
    elif format in {"maven-pom", "gradle-lock"}:
        from .maven_dependencies import parse_gradle_lock, parse_pom
        readers.update({"maven-pom": parse_pom, "gradle-lock": parse_gradle_lock})
    if format not in readers:
        raise ValueError("unsupported_format")
    entries = [entry for entry in session.inventory.entries if entry.relative_path == path]
    if len(entries) != 1 or type(entries[0].size_bytes) is not int or not 0 <= entries[0].size_bytes <= MAX_BYTES:
        raise ValueError("inventory_entry_invalid")
    raw = session.read_bytes(path, max_bytes=MAX_BYTES)
    if len(raw) != entries[0].size_bytes or hashlib.sha256(raw).hexdigest() != entries[0].sha256:
        raise ValueError("inventory_bytes_mismatch")
    if format in {"cargo-toml", "maven-pom"}:
        return readers[format](raw, path=path, allow_nested_root=allow_nested_root)
    return readers[format](raw, path=path)
