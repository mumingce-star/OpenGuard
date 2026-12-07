"""Offline pnpm 6/9 lockfile observations, with explicit importer bindings."""

from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
import re
from urllib.parse import quote

from .dependency_observations import DependencyObservations, Edge, Gap, Importer, MAX_EDGES, MAX_NODES, Node, _result, relative_path
from .lockfile_text import Field, bounded_lines, mapping

_WORD = r"[A-Za-z0-9_][A-Za-z0-9._-]*"
_NAME = re.compile(rf"(?:@{_WORD}/)?{_WORD}", re.ASCII)
_NUMBER = r"(?:0|[1-9][0-9]*)"
_SEMVER = re.compile(
    rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", re.ASCII,
)
_GROUPS = ("dependencies", "devDependencies", "optionalDependencies")


def npm_name(value: str) -> bool:
    return len(value) <= 200 and _NAME.fullmatch(value) is not None


def npm_version(value: str) -> bool:
    match = _SEMVER.fullmatch(value) if len(value) <= 200 else None
    return match is not None and not any(
        len(part) > 1 and part.startswith("0") and part.isdecimal()
        for part in (match[1] or "").split(".")
    )


def npm_purl(name: str, version: str) -> str:
    return f"pkg:npm/{quote(name, safe='/')}@{quote(version, safe='')}"


def _version_with_peers(value: str) -> str | None:
    version, _, peers = value.partition("(")
    if not npm_version(version) or (peers and (len(peers) > 1024 or not value.endswith(")"))):
        return None
    if "(" not in value:
        return version
    depth = 0
    for char in value[len(version):]:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@/._-+:":
            return None
        if not 0 <= depth <= 24:
            return None
    return version if depth == 0 else None


def _package_key(key: str) -> tuple[str, str, str] | None:
    key = key.removeprefix("/")
    head = key.split("(", 1)[0]
    name, marker, _ = head.rpartition("@")
    target = key[len(name)+1:] if marker else ""
    version = _version_with_peers(target)
    if version is None or not npm_name(name):
        return None
    return name, version, target


def _non_registry(package: Field) -> bool:
    source = package.mapping().get("resolution")
    if source is None:
        return False
    if source.value and source.value != "{}":
        return re.search(r"(?:^|[,{])\s*['\"]?(?:tarball|repo|directory|commit|type)['\"]?\s*:", source.value) is not None
    return bool(set(source.mapping()).intersection({"tarball", "repo", "directory", "commit", "type"}))


def parse_pnpm_lock(raw: bytes, *, path: str = "pnpm-lock.yaml") -> DependencyObservations:
    fields = mapping(bounded_lines(raw, path))
    version = fields.get("lockfileVersion", Field(0)).scalar()
    v6 = version in {"6.0", "6.1"}
    if not v6 and not re.fullmatch(r"9\.[0-9]{1,3}", version):
        raise ValueError("pnpm_lockfile_version_unsupported")
    packages = fields.get("packages", Field(0)).mapping()
    snapshots = fields.get("snapshots", Field(0)).mapping() if not v6 else packages
    if max(len(packages), len(snapshots)) > MAX_NODES:
        raise ValueError("graph_limit_exceeded")
    nodes, edges, gaps, importers = [], [], [], []
    records = {}
    known = defaultdict(list)

    def loc(field: Field) -> str:
        return f"{path}#L{field.line}" if field.line else path

    def add_node(name, resolved, identity, position, source="registry"):
        if len(nodes) >= MAX_NODES:
            raise ValueError("graph_limit_exceeded")
        nodes.append(Node(identity, name, resolved, npm_purl(name, resolved) if resolved else None, position, source))

    metadata = {}
    for key, entry in packages.items():
        ident = _package_key(key)
        if ident is None:
            gaps.append(Gap("pnpm_package_coordinate_unverified", loc(entry)))
        else:
            name, release, _ = ident
            if v6:
                metadata[key.removeprefix("/")] = entry
            elif (name, release) in metadata:
                raise ValueError("pnpm_package_coordinate_duplicate")
            else:
                metadata[name, release] = entry

    for key, entry in (snapshots or packages).items():
        ident = _package_key(key)
        if ident is None:
            gaps.append(Gap("pnpm_package_coordinate_unverified", loc(entry)))
            continue
        name, release, selector = ident
        lookup = key.removeprefix("/") if v6 else (name, release)
        package = metadata.get(lookup)
        if package is None:
            gaps.append(Gap("pnpm_package_metadata_missing", loc(entry)))
        is_registry = package is not None and not _non_registry(package)
        if not is_registry:
            gaps.append(Gap("pnpm_package_source_unverified", loc(entry)))
        identity = f"pnpm:{name}@{selector}"
        if identity in records:
            raise ValueError("pnpm_package_coordinate_duplicate")
        records[identity] = entry
        known[name, release].append(identity)
        add_node(name, release if is_registry else None, identity, loc(entry),
                 "registry" if is_registry else "unverified")
    if not v6 and packages and not snapshots:
        gaps.append(Gap("pnpm_snapshots_missing", path))

    references = 0
    unresolved = {}

    def observe(parent, items, *, direct):
        nonlocal references
        specifiers = items.get("specifiers", Field(0)).mapping()
        for group in _GROUPS if direct else ("dependencies", "optionalDependencies"):
            for name, field in items.get(group, Field(0)).mapping().items():
                references += 1
                if references > MAX_EDGES:
                    raise ValueError("graph_limit_exceeded")
                if not npm_name(name):
                    gaps.append(Gap("pnpm_dependency_name_invalid", loc(field)))
                    continue
                descriptor = field.children.get("specifier") or specifiers.get(name) if direct else None
                target_field = field.children.get("version") if field.children else field
                target = target_field.scalar().removeprefix("/") if target_field else ""
                selector = descriptor.scalar() if descriptor else ""
                full = _package_key(target)
                if full is not None and full[0] == name:
                    target = full[2]
                exact = _version_with_peers(target)
                # A local or dynamic specifier cannot become registry evidence
                # just because the neighbouring version field looks numeric.
                if re.match(r"(?:workspace:|link:|file:|git(?:\+|:)|https?://|portal:|patch:)", selector):
                    exact = None
                identity = f"pnpm:{name}@{target}" if exact else None
                if identity not in records:
                    options = known.get((name, exact), ()) if exact and "(" not in target else ()
                    identity = options[0] if len(options) == 1 else None
                if identity is None:
                    gaps.append(Gap("pnpm_dependency_target_unverified", loc(field)))
                    key = (parent, name)
                    if key not in unresolved:
                        unresolved[key] = f"pnpm:unverified:{field.line}"
                        add_node(name, None, unresolved[key], loc(field), "unverified")
                    identity = unresolved[key]
                edges.append(Edge(parent, identity, loc(field)))

    workspaces = fields.get("importers")
    if workspaces is not None:
        importer_entries = workspaces.mapping()
        if len(importer_entries) > MAX_NODES:
            raise ValueError("graph_limit_exceeded")
    else:
        importer_entries = {".": Field(0, children=fields)} if any(key in fields for key in _GROUPS) else {}
    for index, (directory, entry) in enumerate(importer_entries.items()):
        try:
            directory = "" if directory == "." else relative_path(directory)
        except ValueError:
            gaps.append(Gap("pnpm_importer_path_invalid", loc(entry)))
            continue
        identity = f"pnpm:importer:{index}"
        importers.append(Importer(identity, directory))
        observe(identity, entry.mapping(), direct=True)
    for identity, entry in records.items():
        observe(identity, entry.mapping(), direct=False)
    unique = {(edge.parent, edge.child): edge for edge in reversed(edges)}
    result = _result(f"pnpm/{version}", path, sha256(raw).hexdigest(), nodes, unique.values(), gaps)
    return replace(result, importers=tuple(importers))
