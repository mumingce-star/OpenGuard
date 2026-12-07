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
  gradle_dynamic_dependency_unverified: "Gradle 动态依赖无法静态核验",
  python_constraint_unverified: "Python 约束声明缺少可核验的版本",
  python_lock_pin_unverified: "Python 锁定版本缺少可核验证据",
};

export const gradleScopeNote = "动态表达式、Version Catalog、平台与本地项目引用作为覆盖缺口保留，版本与许可结论仍待核验。";
export const constraintScopeNote = "constraints.txt 仅声明约束，实际解析版本与 PURL 缺少证据，许可适用性仍待核验。";
