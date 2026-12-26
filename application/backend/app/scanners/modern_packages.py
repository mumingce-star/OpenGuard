"""Offline declarations from Composer, NuGet lock v1 and vcpkg manifests.

Coordinates, constraints and original-file locators are distinct observations.
No URI, build command, framework condition or upstream baseline is resolved.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
import json
import re

from app.licenses.spdx import parse_license_expression
from app.scan_report_safety import public_workbench_text
from .dependency_observations import (
    MAX_EDGES, MAX_NODES, Edge, Gap, Node, RootObservation, _load, _result,
)
from .ecosystem_coordinates import extension_name, extension_purl, extension_version


def pointer(value):
    return value.replace("~", "~0").replace("/", "~1")


def _license(value, locator, gaps):
    if value is None:
        return None
    choices = value if isinstance(value, list) else [value]
    if (not 1 <= len(choices) <= 32
            or any(not isinstance(term, str) or not term.strip() or len(term) > 1000
                   or not term.isprintable() for term in choices)):
        gaps.append(Gap("license_declaration_invalid", locator))
        return None
    parsed = [parse_license_expression(term) for term in choices]
    # Composer arrays are alternatives. An unrecognised branch invalidates
    # the complete assertion; picking the most permissive branch is unsafe.
    if all(item.supported for item in parsed):
        expression = (parsed[0].expression if len(parsed) == 1
                      else " OR ".join(f"({item.expression})" for item in parsed))
        combined = parse_license_expression(expression)
        if combined.supported:
            return combined.expression
    gaps.append(Gap("license_expression_unresolved", locator))
    return None


def _root(data, kind, path, gaps):
    name = data.get("name")
    if not extension_name(kind, name) or not public_workbench_text(name):
        if name is not None or data.get("license") is not None:
            gaps.append(Gap("root_name_invalid", path + ":/name"))
        return None
    version_keys = ("version",) if kind == "composer" else _VCPKG_VERSIONS
    fields = [("/name", name)]
    keys = [key for key in version_keys if key in data]
    version = None
    if len(keys) == 1 and extension_version(kind, data[keys[0]]) and public_workbench_text(data[keys[0]]):
        version = data[keys[0]]
        fields.append(("/" + keys[0], version))
    elif keys:
        gaps.append(Gap("root_version_invalid", path + ":/version"))
    text = _license(data.get("license"), path + ":/license", gaps)
    return RootObservation(name, version, extension_purl(kind, name, version), tuple(fields),
                           ("/license", text) if text else None)


def _composer_source(item, loc, gaps):
    meta = {}
    for key in ("source", "dist"):
        if key not in item:
            continue
        source = item[key]
        if not isinstance(source, dict):
            gaps.append(Gap("composer_source_invalid", loc + "/" + key))
            continue
        kind = source.get("type")
        meta[key] = kind if kind in ("git", "svn", "hg", "fossil", "zip", "tar", "path", "file") else "other"
        # Preserve a fingerprint of source information, never an auth URL.
        meta[key + "_sha256"] = sha256(json.dumps(source, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        revision = source.get("reference")
        if isinstance(revision, str) and re.fullmatch("[a-fA-F0-9]{7,64}", revision):
            meta[key + "_reference"] = revision
    return meta


def _requires(value, locator, gaps):
    if not isinstance(value, dict):
        gaps.append(Gap("composer_require_invalid", locator))
        return
    if len(value) > MAX_EDGES:
        raise ValueError("graph_limit_exceeded")
    for name, constraint in sorted(value.items()):
        if name in {"php", "php-64bit", "php-ipv6", "php-zts", "php-debug", "composer",
                    "composer-plugin-api", "composer-runtime-api"} or name.startswith(("ext-", "lib-")) and "/" not in name:
            continue
        position = locator + "/" + pointer(name)
        if not extension_name("composer", name) or not isinstance(constraint, str) or not constraint.strip():
            gaps.append(Gap("composer_require_invalid", locator))
            continue
        exact = re.sub(r"^={1,2}\s*", "", constraint.strip())
        yield name, exact if extension_version("composer", exact) else None, position


def parse_composer_json(raw, *, path="composer.json"):
    data, digest = _load(raw, path)
    nodes, gaps = [], []
    root = _root(data, "composer", path, gaps)
    for section in ("require", "require-dev"):
        for name, version, pos in _requires(data.get(section, {}), f"{path}:/{section}", gaps):
            if len(nodes) >= MAX_NODES:
                raise ValueError("graph_limit_exceeded")
            nodes.append(Node(pos, name, version, extension_purl("composer", name, version), pos,
                              "manifest", metadata=(("section", section), ("selector", "exact" if version else "range"))))
    return replace(_result("composer-json/1", path, digest, nodes, [], gaps), root=root)


def parse_composer_lock(raw, *, path="composer.lock"):
    data, digest = _load(raw, path)
    nodes, gaps, edges = [], [], []
    names = defaultdict(list)
    requires = []
    if not isinstance(data.get("packages"), list):
        raise ValueError("invalid_composer_packages")
    if isinstance(data.get("packages-dev"), list) and len(data["packages"]) + len(data["packages-dev"]) > MAX_NODES:
        raise ValueError("graph_limit_exceeded")
    for section in ("packages", "packages-dev"):
        packages = data.get(section, [])
        if not isinstance(packages, list) or len(packages) + len(nodes) > MAX_NODES:
            raise ValueError("invalid_composer_packages")
        for index, item in enumerate(packages):
            loc = f"{path}:/{section}/{index}"
            if not isinstance(item, dict) or not extension_name("composer", item.get("name")):
                gaps.append(Gap("package_name_invalid", loc))
                continue
            version = item.get("version")
            if not extension_version("composer", version):
                gaps.append(Gap("composer_version_not_pinned", loc + "/version"))
                version = None
            name = item["name"]
            license_text = _license(item.get("license"), loc + "/license", gaps)
            meta = {"section": section, **_composer_source(item, loc, gaps)}
            node = Node(loc, name, version, extension_purl("composer", name, version), loc, "lock",
                        metadata=tuple(sorted(meta.items())), declared_license=license_text)
            nodes.append(node)
            names[name].append(node)
            for child, expected, position in _requires(item.get("require", {}), loc + "/require", gaps):
                requires.append((loc, child, expected, position))
                if len(requires) > MAX_EDGES:
                    raise ValueError("graph_limit_exceeded")
    for parent, name, expected, pos in requires:
        targets = names.get(name, ())
        if len(targets) != 1 or targets[0].version is None or (expected is not None and
                expected.lstrip("vV") != targets[0].version.lstrip("vV")):
            gaps.append(Gap("dependency_ambiguous" if len(targets) > 1 else "dependency_unresolved", pos))
        else:
            edges.append(Edge(parent, targets[0].instance_id, pos))
    return _result("composer-lock/1", path, digest, nodes, edges, gaps)


def parse_nuget_lock(raw, *, path="packages.lock.json"):
    data, digest = _load(raw, path)
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("unsupported_nuget_version")
    frameworks = data.get("dependencies")
    if not isinstance(frameworks, dict) or len(frameworks) > MAX_NODES:
        raise ValueError("invalid_nuget_frameworks")
    records, gaps, links = defaultdict(list), [], {}
    count = 0
    occurrences = {}
    for framework, packages in sorted(frameworks.items()):
        if (not re.fullmatch(r"[A-Za-z0-9._+,-][A-Za-z0-9._+,=/ -]{0,199}", framework)
                or ".." in framework or not public_workbench_text(framework) or not isinstance(packages, dict)):
            gaps.append(Gap("nuget_framework_invalid", path + ":/dependencies"))
            continue
        count += len(packages)
        if count > MAX_NODES:
            raise ValueError("graph_limit_exceeded")
        prefix = f"{path}:/dependencies/{pointer(framework)}"
        for name, item in sorted(packages.items()):
            if not extension_name("nuget", name) or not isinstance(item, dict):
                gaps.append(Gap("nuget_package_invalid", prefix))
                continue
            loc = prefix + "/" + name
            dependency_type = item.get("type")
            if dependency_type == "Project":
                continue
            if dependency_type not in ("Direct", "Transitive", "CentralTransitive"):
                gaps.append(Gap("nuget_type_unrecognized", loc))
                continue
            version = item.get("resolved")
            if not extension_version("nuget", version):
                gaps.append(Gap("nuget_resolution_missing", loc + "/resolved"))
                continue
            key = (framework, name.casefold())
            if key in links:
                raise ValueError("duplicate_nuget_identity")
            coordinate = (name.casefold(), version)
            links[key] = coordinate
            occurrences[framework, coordinate] = name, loc
            meta = {"type": dependency_type, "framework": framework}
            content = item.get("contentHash")
            if isinstance(content, str) and re.fullmatch(r"[A-Za-z0-9+/=_-]{1,256}", content):
                meta["contentHash"] = content
            elif "contentHash" in item:
                gaps.append(Gap("nuget_hash_invalid", loc + "/contentHash"))
            records[coordinate].append((name, loc, tuple(sorted(meta.items()))))
    nodes, indices = [], {}
    for identity, values in sorted(records.items()):
        name, loc, meta = values[0]
        version = identity[1]
        if len({dict(row[2])["contentHash"] for row in values if "contentHash" in dict(row[2])}) > 1:
            gaps.append(Gap("nuget_hash_conflict", loc))
        indices[identity] = loc
        nodes.append(Node(loc, name, version, extension_purl("nuget", name, version), loc, "lock", metadata=meta,
                          occurrences=tuple((position, fields) for _, position, fields in values[1:])))
    edges = {}
    refs = 0
    for (framework, _), identity in sorted(links.items()):
        # Look up the exact occurrence without joining different frameworks.
        name, loc = occurrences[framework, identity]
        required = frameworks[framework][name].get("dependencies", {})
        if not isinstance(required, dict):
            gaps.append(Gap("dependency_invalid", loc + "/dependencies"))
            continue
        refs += len(required)
        if refs > MAX_EDGES:
            raise ValueError("graph_limit_exceeded")
        for child, selector in sorted(required.items()):
            target = links.get((framework, child.casefold()))
            if target is None or not isinstance(selector, str) or not selector.strip():
                gaps.append(Gap("dependency_unresolved", loc + "/dependencies"))
                continue
            edge = Edge(indices[identity], indices[target], loc + "/dependencies/" + pointer(child))
            edges.setdefault((edge.parent, edge.child), edge)
    return _result("nuget-lock/1", path, digest, nodes, list(edges.values()), gaps)


_VCPKG_VERSIONS = ("version", "version-string", "version-semver", "version-date")


def _override(item):
    keys = [key for key in _VCPKG_VERSIONS if key in item]
    if len(keys) != 1:
        return None
    version = item[keys[0]]
    if not extension_version("generic", version):
        return None
    if "port-version" in item:
        port = item["port-version"]
        if "#" in version or type(port) is not int or not 0 <= port <= 2147483647:
            return None
        version += f"#{port}"
    return version if extension_version("generic", version) else None


def parse_vcpkg(raw, *, path="vcpkg.json"):
    data, digest = _load(raw, path)
    overrides, dependencies = data.get("overrides", []), data.get("dependencies", [])
    if (not isinstance(overrides, list) or not isinstance(dependencies, list)
            or max(len(overrides), len(dependencies)) > MAX_NODES):
        raise ValueError("invalid_vcpkg_manifest")
    gaps, nodes, pins = [], [], {}
    root = _root(data, "generic", path, gaps)
    baseline = data.get("builtin-baseline")
    if "builtin-baseline" in data and (not isinstance(baseline, str) or not re.fullmatch("[0-9a-fA-F]{40}", baseline)):
        gaps.append(Gap("vcpkg_baseline_invalid", path + ":/builtin-baseline"))
        baseline = None
    for index, override in enumerate(overrides):
        loc = f"{path}:/overrides/{index}"
        if not isinstance(override, dict) or not extension_name("generic", override.get("name")):
            gaps.append(Gap("vcpkg_override_invalid", loc))
            continue
        name = override["name"]
        pin = None if name in pins else _override(override)
        if pin is None:
            gaps.append(Gap("vcpkg_override_invalid", loc))
        pins[name] = pin, loc
    for index, entry in enumerate(dependencies):
        loc = f"{path}:/dependencies/{index}"
        item = {"name": entry} if isinstance(entry, str) else entry
        if not isinstance(item, dict) or not extension_name("generic", item.get("name")):
            gaps.append(Gap("package_name_invalid", loc))
            continue
        name = item["name"]
        version, address = pins.get(name, (None, ""))
        attrs = {}
        if baseline:
            attrs["builtin-baseline"] = baseline
        if "version>=" in item:
            minimum = item["version>="]
            if extension_version("generic", minimum):
                attrs["minimum"] = minimum
            else:
                gaps.append(Gap("vcpkg_minimum_invalid", loc + "/version>="))
        if "platform" in item:
            gaps.append(Gap("vcpkg_platform_unevaluated", loc + "/platform"))
        features = item.get("features", [])
        if (isinstance(features, list) and all(extension_name("generic", f) for f in features)
                and len(",".join(features)) <= 300):
            if features:
                attrs["features"] = ",".join(sorted(set(features)))
        else:
            gaps.append(Gap("vcpkg_features_invalid", loc + "/features"))
        if version is None:
            gaps.append(Gap("vcpkg_version_not_locked", loc))
        occurrences = ((address, (("override", version),)),) if version else ()
        nodes.append(Node(loc, name, version, extension_purl("generic", name, version), loc, "manifest",
                          metadata=tuple(sorted(attrs.items())), occurrences=occurrences))
    if data.get("features"):
        gaps.append(Gap("vcpkg_optional_features_unselected", path + ":/features"))
    return replace(_result("vcpkg/1", path, digest, nodes, [], gaps), root=root)
