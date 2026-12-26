export const sourceFormatLabels = {
  pnpm: "pnpm-lock.yaml",
  yarn: "yarn.lock",
  "requirements-lock": "requirements.lock",
  "constraints-txt": "constraints.txt",
  "gradle-build": "build.gradle(.kts)",
  "gradle-lock": "gradle.lockfile",
  "requirements-txt": "requirements*.txt",
  "package-json": "package.json",
  "npm-lock": "npm 锁文件",
  pyproject: "pyproject.toml",
  uv: "uv.lock",
  poetry: "poetry.lock",
  pdm: "pdm.lock",
  pipfile: "Pipfile.lock",
  "composer-json": "composer.json",
  "composer-lock": "composer.lock",
  "nuget-lock": "packages.lock.json",
  vcpkg: "vcpkg.json",
  "go-mod": "go.mod",
  "go-sum": "go.sum",
  "cargo-toml": "Cargo.toml",
  "cargo-lock": "Cargo.lock",
  "maven-pom": "pom.xml",
  "cyclonedx-json": "CycloneDX JSON",
  "cyclonedx-xml": "CycloneDX XML",
  "spdx-json": "SPDX JSON",
  "spdx-tag-value": "SPDX Tag/Value",
} as const;

export type SourceFormat = keyof typeof sourceFormatLabels;
export type SourceFormatFilter = SourceFormat | "all";

export function isSourceFormat(value: unknown): value is SourceFormat {
  return typeof value === "string" && Object.hasOwn(sourceFormatLabels, value);
}

export function isSourceFormatList(value: unknown): value is SourceFormat[] {
  return Array.isArray(value) && value.every(isSourceFormat) && new Set(value).size === value.length;
}

const exact: Record<string, SourceFormat> = {
  "pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn",
  "build.gradle": "gradle-build", "build.gradle.kts": "gradle-build", "gradle.lockfile": "gradle-lock",
  "package.json": "package-json", "package-lock.json": "npm-lock", "npm-shrinkwrap.json": "npm-lock",
  "pyproject.toml": "pyproject", "uv.lock": "uv", "poetry.lock": "poetry", "pdm.lock": "pdm",
  "composer.json": "composer-json", "composer.lock": "composer-lock",
  "packages.lock.json": "nuget-lock", "vcpkg.json": "vcpkg",
  "Pipfile.lock": "pipfile", "go.mod": "go-mod", "go.sum": "go-sum", "Cargo.toml": "cargo-toml",
  "Cargo.lock": "cargo-lock", "pom.xml": "maven-pom", "bom.json": "cyclonedx-json", "bom.xml": "cyclonedx-xml",
};
const patterns: readonly [RegExp, SourceFormat][] = [
  [/^requirements.*\.lock$/, "requirements-lock"], [/^constraints.*\.txt$/, "constraints-txt"],
  [/^requirements.*\.txt$/, "requirements-txt"], [/\.cdx\.json$/, "cyclonedx-json"], [/\.cdx\.xml$/, "cyclonedx-xml"],
  [/\.spdx\.json$/, "spdx-json"], [/\.spdx$/, "spdx-tag-value"],
];

// Path-based labels are a read-only aid. They do not attest that the backend parsed the file.
export function sourceFormatFromPath(locator: string | null | undefined): SourceFormat | null {
  if (!locator || /[\\\p{Cc}\p{Cf}\p{Cs}]/u.test(locator)) return null;
  const path = locator.split(/[:#]/, 1)[0];
  if (!path || path.split("/").some(part => !part || part === "." || part === "..") || /^[A-Za-z]:/.test(locator) ||
    /^[a-z][a-z0-9+.-]*:\/\//i.test(locator)) return null;
  const filename = path.split("/").at(-1)!;
  if (Object.hasOwn(exact, filename)) return exact[filename];
  return patterns.find(([pattern]) => pattern.test(filename))?.[1] ?? null;
}

export const sourceGapLabels: Record<string, string> = {
  uv_non_registry_source: "uv 记录了非仓库来源，请比对提交或本地文件。",
  uv_workspace_scope_unbound: "uv 工作区成员缺少可对应的项目根。",
  poetry_groups_invalid: "Poetry 依赖组格式异常，请核对 category 或 groups。",
  pipfile_version_not_locked: "Pipenv 引用了外部位置或可编辑项目，请确认实际版本。",
  pipfile_hash_invalid: "Pipfile.lock 中有待核对的哈希值。",
  package_source_not_bound: "请核对非默认源、路径或提交记录。",
  version_missing: "部分依赖缺少精确版本，请核对锁文件。",
  nuget_hash_conflict: "同一 NuGet 包的内容哈希不同，请逐个核对目标框架。",
  nuget_resolution_missing: "NuGet 锁文件缺少确切解析版本。",
  nuget_type_unrecognized: "NuGet 依赖类型待确认，请检查目标框架。",
  vcpkg_version_not_locked: "vcpkg 仅提供版本下限或基线，请核对解析结果或固定覆盖版本。",
  vcpkg_override_invalid: "请检查 vcpkg 覆盖版本是否重复或未固定。",
  vcpkg_baseline_invalid: "请检查 vcpkg 的基线提交标识。",
  vcpkg_platform_unevaluated: "请按目标平台核实 vcpkg 条件依赖。",
  composer_version_not_pinned: "Composer 未锁定确切版本，请检查分支或版本约束。",
  license_expression_unresolved: "请核对许可表达式中的每个选项，并补齐许可原文。",
  license_declaration_invalid: "请修复清单中的许可字段。",
  dependency_ambiguous: "同名依赖存在多个候选，请检查版本和来源。",
  dependency_unresolved: "依赖关系缺少匹配的锁文件记录。",
  invalid_document: "清单或锁文件无法完整解析，请检查截断和格式错误。",
  duplicate_json_key: "文件含重复键，请先确认要保留的声明。",
  input_limit_exceeded: "部分文件超出单件读取预算，请拆分后复扫。",
  graph_limit_exceeded: "依赖图超出处理预算，请缩小扫描范围。",
  read_budget_exhausted: "读取预算已用完，可按项目根分开扫描。",
  structure_limit_exceeded: "文件嵌套过深或条目过多，请精简后复扫。",
  no_external_dependency_recorded: "文件中没有可登记的外部依赖。",
  coordinate_withheld: "坐标中含敏感字段，请先清理原文件。",
  gradle_dynamic_dependency_unverified: "Gradle 动态依赖无法静态核验",
  python_constraint_unverified: "Python 约束声明缺少可核验的版本",
  python_lock_pin_unverified: "Python 锁定版本缺少可核验证据",
};

export const gradleScopeNote = "动态表达式、Version Catalog、平台与本地项目引用作为覆盖缺口保留，版本与许可结论仍待核验。";
export const constraintScopeNote = "constraints.txt 仅声明约束，实际解析版本与 PURL 缺少证据，许可适用性仍待核验。";


const nativeFamilies = {
  "composer-lock": "composer", "composer-json": "composer", "nuget-lock": "nuget", vcpkg: "generic",
} as const;
export type PackageFamily = typeof nativeFamilies[keyof typeof nativeFamilies];
const familyLabels = {
  npm: "npm", pypi: "Python · PyPI", golang: "Go", cargo: "Rust · Cargo", maven: "JVM · Maven",
  composer: "PHP · Composer", nuget: ".NET · NuGet", generic: "C/C++ · vcpkg", unknown: "生态未记录",
};
export function familyFromFormats(formats: readonly SourceFormat[]): PackageFamily | null {
  const found = new Set<PackageFamily>();
  for (const value of formats) {
    if (Object.hasOwn(nativeFamilies, value)) found.add(nativeFamilies[value as keyof typeof nativeFamilies]);
  }
  return found.size === 1 ? [...found][0] : null;
}

export function familyLabel(value: string, formats?: readonly SourceFormat[]) {
  if (value === "generic" && formats && !formats.includes("vcpkg")) return "通用包";
  return Object.hasOwn(familyLabels, value) ? familyLabels[value as keyof typeof familyLabels] : familyLabels.unknown;
}

// P0's closed enum is preserved. Do not trust a URL prefix on its own.
export function packageFamily(item: {
  name: string; version?: string | null; origin?: string | null; ecosystem?: string | null;
}) {
  if (item.ecosystem !== "unknown" || !item.origin) return item.ecosystem || "unknown";
  const kind = item.origin.split("/", 1)[0];
  if (item.name.length > 200 || (item.version && item.version.length > 200)) return "unknown";
  if (item.version && !/^[A-Za-z0-9][A-Za-z0-9.+_-]*(?:#[0-9]+)?$/.test(item.version)) return "unknown";
  const suffix = item.version ? "@" + encodeURIComponent(item.version) : "";
  if (item.origin !== kind + "/" + item.name + suffix) return "unknown";
  if (item.version && kind !== "pkg:generic" &&
      !/^[vV]?[0-9]+(?:\.[0-9]+){0,3}(?:-?[A-Za-z][A-Za-z0-9.-]*|-[0-9][A-Za-z0-9.-]*)?(?:\+[A-Za-z0-9.-]+)?$/.test(item.version))
    return "unknown";
  if (kind === "pkg:composer" && /^[a-z0-9][a-z0-9_.-]*\/[a-z0-9][a-z0-9_.-]*$/.test(item.name)) return "composer";
  if (kind === "pkg:nuget" && item.version && /^[0-9]/.test(item.version) && /^[A-Za-z0-9_]+(?:[.-][A-Za-z0-9_]+)*$/.test(item.name)) return "nuget";
  if (kind === "pkg:generic" && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(item.name)) return "generic";
  return "unknown";
}
