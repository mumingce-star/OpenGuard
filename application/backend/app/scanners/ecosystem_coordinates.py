"""Strict coordinates for the three offline ecosystem adapters."""

import json
import re
from urllib.parse import quote, unquote

MULTI_ECOSYSTEMS = frozenset({"golang", "cargo", "maven"})
MANIFEST_PRODUCER = "openguard.dependency-observations.manifest"
LOCK_PRODUCER = "openguard.dependency-observations.lock"
MANIFEST_FILENAMES = {"golang": "go.mod", "cargo": "Cargo.toml", "maven": "pom.xml"}
LOCK_FILENAMES = {"golang": "go.sum", "cargo": "Cargo.lock", "maven": "gradle.lockfile"}
GRADLE_BUILD_FILES = frozenset({"build.gradle", "build.gradle.kts"})
MANIFEST_FORMATS = frozenset({"go-mod", "cargo-toml", "maven-pom", "constraints-txt", "gradle-build", "composer-json", "vcpkg"})
LOCK_FORMATS = frozenset({"go-sum", "cargo-lock", "gradle-lock", "requirements-lock", "composer-lock", "nuget-lock", "uv", "poetry", "pipfile"})

def valid_name(ecosystem, name):
    if ecosystem == "golang":
        from .go_dependencies import valid_go_module
        return valid_go_module(name)
    if ecosystem == "cargo":
        from .cargo_dependencies import valid_cargo_name
        return valid_cargo_name(name)
    if ecosystem == "maven" and isinstance(name, str):
        from .maven_dependencies import valid_maven_artifact, valid_maven_group
        group, separator, artifact = name.partition(":")
        return bool(separator and valid_maven_group(group) and valid_maven_artifact(artifact))
    return False


def valid_version(ecosystem, version):
    if ecosystem == "golang":
        from .go_dependencies import valid_go_version
        return valid_go_version(version)
    if ecosystem == "cargo":
        from .cargo_dependencies import valid_cargo_version
        return valid_cargo_version(version)
    if ecosystem == "maven":
        from .maven_dependencies import valid_maven_version
        return valid_maven_version(version)
    return False


def coordinate_key(ecosystem, name):
    separator = ":" if ecosystem == "maven" else "/"
    path = "/".join(quote(part, safe="") for part in name.split(separator))
    return f"pkg:{ecosystem}/{path}"


def exact_purl(value):
    """Return (type, logical name, version) for a validated new-type PURL."""
    if type(value) is not str or len(value) > 2048 or re.search(r"%(?![0-9A-Fa-f]{2})", value):
        return None
    match = re.fullmatch(r"pkg:(golang|cargo|maven)/([^@?#\s]+)@([^@/?#\s]+)", value, flags=re.ASCII)
    if match is None:
        return None
    ecosystem, path, raw_version = match.groups()
    try:
        parts = [unquote(part, errors="strict") for part in path.split("/")]
        version = unquote(raw_version, errors="strict")
    except UnicodeDecodeError:
        return None
    if any(part in {"", ".", ".."} or any(token in part for token in ("/", ":", "@", "?", "#", "%", "\\")) for part in parts):
        return None
    if (ecosystem == "cargo" and len(parts) != 1) or (ecosystem == "maven" and len(parts) != 2):
        return None
    name = (":" if ecosystem == "maven" else "/").join(parts)
    if valid_name(ecosystem, name) and valid_version(ecosystem, version):
        return ecosystem, name, version
    return None


def sbom_name(ecosystem, name, group):
    if group is not None and type(group) is not str:
        return None
    if not group:
        return name
    if ecosystem == "golang":
        return f"{group}/{name}"
    if ecosystem == "maven":
        if ":" in name:
            return name if name.partition(":")[0] == group else None
        return f"{group}:{name}"
    return None


def observation_version(ecosystem, version, filename, source, excerpt):
    if not valid_version(ecosystem, version):
        return None
    if source == "lock":
        if filename != LOCK_FILENAMES[ecosystem]:
            return None
        # Cargo equality requirements compare the version without build metadata.
        return version.partition("+")[0] if ecosystem == "cargo" else version
    if source != "manifest" or (filename != MANIFEST_FILENAMES[ecosystem]
                                and not (ecosystem == "maven" and filename in GRADLE_BUILD_FILES)):
        return None
    if ecosystem == "cargo":
        from .cargo_dependencies import exact_cargo_dependency_version
        try:
            selector = json.loads(excerpt or "")
        except ValueError:
            return None
        if exact_cargo_dependency_version(selector) != version:
            return None
    return version


# P0 stores an explicitly closed ecosystem enum. Extra package types are bound
# to a validated coordinate; they never grant eligibility for a five-ecosystem
# AI plan or silently widen a stored ScanRun / Report schema.
EXTENDED_TYPES = frozenset({"composer", "nuget", "generic"})
_COMPOSER_PART = r"[a-z0-9]+(?:[._-]{1,2}[a-z0-9]+)*"
_EXTRA_NAMES = {
    "composer": re.compile(_COMPOSER_PART + "/" + _COMPOSER_PART),
    "nuget": re.compile(r"[A-Za-z0-9_]+(?:[.-][A-Za-z0-9_]+)*"),
    "generic": re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*"),
}
_NUMBER = r"[0-9]+(?:\.[0-9]+){0,3}(?:-?[A-Za-z][A-Za-z0-9.-]*|-[0-9][A-Za-z0-9.-]*)?(?:\+[A-Za-z0-9.-]+)?"
_EXTRA_VERSIONS = {
    "composer": re.compile("[vV]?" + _NUMBER),
    "nuget": re.compile(_NUMBER),
    "generic": re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*(?:#[0-9]+)?"),
}


def extension_name(kind, name):
    return (kind in EXTENDED_TYPES and isinstance(name, str) and len(name) <= 200
            and _EXTRA_NAMES[kind].fullmatch(name) is not None)


def extension_version(kind, value):
    return (kind in EXTENDED_TYPES and isinstance(value, str) and len(value) <= 200
            and _EXTRA_VERSIONS[kind].fullmatch(value) is not None
            and value.casefold() not in {"latest", "head", "master", "main", "next", "stable", "unstable"})


def extension_purl(kind, name, version=None):
    if not extension_name(kind, name) or version is not None and not extension_version(kind, version):
        return None
    if kind == "nuget" and version is None:
        return None
    version_suffix = "@" + quote(version, safe="") if version is not None else ""
    return coordinate_key(kind, name) + version_suffix


def extension_identity(value, name, version):
    """Validate the entire coordinate, including spelling and escaped bytes."""
    if not isinstance(value, str):
        return None
    kind = value.partition("/")[0].removeprefix("pkg:")
    return kind if kind in EXTENDED_TYPES and extension_purl(kind, name, version) == value else None


def component_family(component):
    if component.ecosystem == "unknown":
        return extension_identity(component.purl, component.name, component.version) or "unknown"
    return component.ecosystem


def report_family(row):
    original = row.get("ecosystem", "unknown")
    if original != "unknown":
        return original
    # The workbench may mask a versioned PURL as email-shaped text.
    # Keep the separately validated, closed-set label in the internal report.
    if row.get("purl") == "[redacted]" and row.get("package_type") in EXTENDED_TYPES:
        return row["package_type"]
    return extension_identity(row.get("purl"), row.get("name"), row.get("version")) or original


def composer_pin(component, filename, producer, selector):
    """Only explicit direct pins and the matching lock section can conflict."""
    if component_family(component) != "composer" or component.version is None:
        return None
    if filename == "composer.json" and producer == MANIFEST_PRODUCER:
        token = component.name.replace("/", "~1")
        if selector not in {f"/require/{token}", f"/require-dev/{token}"}:
            return None
    elif filename == "composer.lock" and producer == LOCK_PRODUCER:
        if not re.fullmatch(r"/packages(?:-dev)?/[0-9]+", selector):
            return None
    else:
        return None
    return component.version.lstrip("vV")
