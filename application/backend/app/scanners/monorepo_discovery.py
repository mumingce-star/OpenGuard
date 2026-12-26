"""Scope dependency reads without changing the sealed input inventory."""

from dataclasses import dataclass

from app.domain.models import ProducerRef
from app.ingestion.inventory import Inventory, InventoryEntry
from app.security.archive_path import normalize_member_path
from app.security.errors import IngestionSecurityError
from app.security.limits import ZipSafetyLimits
from .modern_dependency_sources import modern_format
from .ecosystem_coordinates import GRADLE_BUILD_FILES


NOISE_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "vendor", "target", "dist", "build",
    ".venv", "venv", "__pycache__", "site-packages", ".pytest_cache", "tests",
    "test", "fixtures", "samples", "examples", "__tests__",
})
ROOT_LICENSE_NAMES = frozenset({"license", "license.txt", "license.md", "copying", "copying.txt"})
MAX_DISCOVERY_DEPTH = 4
MAX_DISCOVERED_ROOTS = 16
DEPTH_LIMIT = "monorepo_depth_limit_exceeded"
ROOT_LIMIT = "monorepo_root_limit_exceeded"
DISCOVERY_GAPS = frozenset({DEPTH_LIMIT, ROOT_LIMIT})
PRODUCER = ProducerRef(type="parser", name="openguard.monorepo-discovery", version="1")
ROOT_INVENTORY_PRODUCER = ProducerRef(type="parser", name="openguard.monorepo-root-inventory", version="1")
MANIFEST_NAMES = {
    "npm": frozenset({"package.json"}),
    "pypi": frozenset({"pyproject.toml"}),
    "cargo": frozenset({"Cargo.toml"}),
    "maven": frozenset({"pom.xml"}),
    "composer": frozenset({"composer.json"}),
    "generic": frozenset({"vcpkg.json"}),
}
_OBSERVATION_NAMES = frozenset({
    "package-lock.json", "npm-shrinkwrap.json", "go.mod", "go.sum", "Cargo.lock",
    "gradle.lockfile", "uv.lock", "poetry.lock", "pdm.lock", "Pipfile.lock",
    "bom.json", "bom.xml",
}) | frozenset(name for names in MANIFEST_NAMES.values() for name in names)
_OBSERVATION_SUFFIXES = (".cdx.json", ".cdx.xml", ".spdx.json", ".spdx")
_PATH_LIMITS = ZipSafetyLimits()
PROJECT_MANIFESTS = GRADLE_BUILD_FILES | frozenset({"go.mod", *(name for names in MANIFEST_NAMES.values() for name in names)})


def is_noise_dir(name: str) -> bool:
    return name.casefold() in NOISE_DIRS


def is_discovery_path(path: str) -> bool:
    parts = path.split("/")
    return len(parts) - 1 <= MAX_DISCOVERY_DEPTH and not any(map(is_noise_dir, parts[:-1]))


def _candidate(name: str) -> bool:
    return (name in _OBSERVATION_NAMES or name.endswith(_OBSERVATION_SUFFIXES)
            or (name.startswith("requirements") and name.endswith(".txt")) or modern_format(name) is not None)


@dataclass(frozen=True)
class DiscoveryScope:
    directories: tuple[str, ...]
    omitted: tuple[tuple[str, tuple[InventoryEntry, ...]], ...]
    root_inventory: tuple[InventoryEntry, ...] = ()
    single_root: bool = False

    def contains(self, path: str) -> bool:
        return path.rpartition("/")[0] in self.directories


def discover(inventory: Inventory, *, single_root: bool = False) -> DiscoveryScope:
    by_directory: dict[str, list[InventoryEntry]] = {}
    too_deep = []
    for entry in inventory.entries:
        parts = entry.relative_path.split("/")
        if not _candidate(parts[-1]) or any(map(is_noise_dir, parts[:-1])):
            continue
        if len(parts) - 1 > MAX_DISCOVERY_DEPTH:
            too_deep.append(entry)
        else:
            by_directory.setdefault(entry.relative_path.rpartition("/")[0], []).append(entry)
    if single_root:
        return DiscoveryScope(("",), (), _root_inventory(by_directory.get("", [])), single_root=True)
    directories = sorted(by_directory, key=lambda path: path.encode("utf-8"))
    excess = [entry for path in directories[MAX_DISCOVERED_ROOTS:] for entry in by_directory[path]]
    omitted = tuple((code, tuple(entries)) for code, entries in (
        (DEPTH_LIMIT, too_deep), (ROOT_LIMIT, excess),
    ) if entries)
    selected = tuple(directories[:MAX_DISCOVERED_ROOTS])
    root_inventory = tuple(entry for directory in selected for entry in _root_inventory(by_directory[directory]))
    return DiscoveryScope(selected, omitted, root_inventory)


def _root_inventory(entries: list[InventoryEntry]) -> tuple[InventoryEntry, ...]:
    """Seal primary manifest identities, or one representative for an observation-only root."""
    ordered = sorted(entries, key=lambda entry: entry.relative_path.encode("utf-8"))
    manifests = tuple(entry for entry in ordered if entry.relative_path.rsplit("/", 1)[-1] in PROJECT_MANIFESTS)
    return manifests or tuple(ordered[:1])


def uses_scoped_projection(run) -> bool:
    return PRODUCER in run.provenance.tool_versions


def safe_manifest_path(path: str, ecosystem: str) -> bool:
    if path.rpartition("/")[2] not in MANIFEST_NAMES.get(ecosystem, ()) or not is_discovery_path(path):
        return False
    try:
        return normalize_member_path(path, is_directory=False, limits=_PATH_LIMITS).relative_path == path
    except IngestionSecurityError:
        return False


def application_manifest_paths(run) -> dict[str, str]:
    """Recover selected application paths from the saved, bound root fields."""
    from app.p2.material_claims import root_package_evidence_ids

    by_id = {entry.id: entry for entry in run.evidence}
    result = {}
    for component in run.components:
        ids = root_package_evidence_ids(component, by_id, allow_nested=uses_scoped_projection(run))
        if ids:
            result[component.id] = by_id[ids[0]].locator.partition(":")[0]
    return result



def safe_root_license_path(path: str, directories) -> bool:
    directory, _, name = path.rpartition("/")
    if directory not in directories or name.casefold() not in ROOT_LICENSE_NAMES or not is_discovery_path(path):
        return False
    try:
        return normalize_member_path(path, is_directory=False, limits=_PATH_LIMITS).relative_path == path
    except IngestionSecurityError:
        return False


def scoped_root_paths(run) -> dict[str, str] | None:
    return application_manifest_paths(run) if uses_scoped_projection(run) else None


def root_license_directories(paths) -> frozenset[str]:
    return frozenset({"", *(path.rpartition("/")[0] for path in (paths or {}).values())})
