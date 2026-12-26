import type { Scan } from '../types/domain';
import { scanApiUrl } from './scans';
import { packageFamily } from './sourceFormats';

export const sbomFormats = ['cyclonedx', 'spdx'] as const;
export type SbomFormat = typeof sbomFormats[number];

export function canExportSbom(scan: Pick<Scan, 'mode' | 'status'>): boolean {
  return scan.mode === 'api' && (scan.status === 'completed' || scan.status === 'partial');
}

export function sbomDownloadUrl(scanId: string, format: SbomFormat): string {
  if (!scanId.trim() || !sbomFormats.includes(format)) throw new Error('SBOM 下载参数无效。');
  return scanApiUrl(scanId) + '/sbom?format=' + format;
}

type Obj = Record<string, unknown>;
type Edge = [string, string];
const record = (value: unknown): value is Obj => typeof value === 'object' && value !== null && !Array.isArray(value);
const text = (value: unknown): value is string => typeof value === 'string' && !!value.trim();
const uuid = /^urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const spdxId = /^SPDXRef-[A-Za-z0-9.-]+$/;
const timestamp = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$/;
const packageUrl = /^pkg:(?:npm|pypi|golang|cargo|maven)\/[^?#\s]+@[^@/?#\s]+$/;
function packageIdentity(name: string, version: unknown, purl: unknown) {
  if (!text(purl) || (version !== undefined && !text(version))) return false;
  if (packageUrl.test(purl)) return text(version);
  return packageFamily({ ecosystem: "unknown", name, version, origin: purl }) !== "unknown";
}

const cdxSchema = 'http://cyclonedx.org/schema/bom-1.5.schema.json';
const documentId = 'SPDXRef-DOCUMENT';

function exact(value: Obj, required: string[], optional: string[] = []): boolean {
  return required.every(key => Object.hasOwn(value, key))
    && Object.keys(value).every(key => required.includes(key) || optional.includes(key));
}

function distinct(values: string[]): boolean {
  return new Set(values).size === values.length;
}

function graphValid(ids: string[], edges: Edge[]): boolean {
  const nodes = new Set(ids);
  return distinct(edges.map(edge => JSON.stringify(edge)))
    && edges.every(([from, to]) => from !== to && nodes.has(from) && nodes.has(to));
}

function properties(value: unknown): value is { name: string; value: string }[] {
  return Array.isArray(value)
    && value.every(item => record(item) && exact(item, ['name', 'value']) && text(item.name) && typeof item.value === 'string')
    && distinct(value.map(item => item.name));
}

function cdxPart(value: unknown): value is Obj & { 'bom-ref': string } {
  if (!record(value) || !exact(value, ['bom-ref', 'type', 'name', 'properties'], ['version', 'purl', 'group', 'licenses'])
    || !text(value['bom-ref']) || !text(value.name) || typeof value.type !== 'string'
    || !['application', 'library', 'framework', 'platform', 'machine-learning-model', 'data', 'container'].includes(value.type)
    || !properties(value.properties)) return false;
  if (value.type === 'machine-learning-model' || value.type === 'data') {
    const assetKind = value.type === 'data' ? 'dataset' : 'model';
    if (!/^ai-[a-f0-9]{64}$/.test(value['bom-ref']) || Object.hasOwn(value, 'purl') || Object.hasOwn(value, 'group') ||
      value.properties.find(item => item.name === 'openguard:ai:asset_type')?.value !== assetKind) return false;
  }
  if (value.type === 'container') {
    const props = value.properties;
    const prop = (name: string) => props.find(item => item.name === name)?.value;
    if (!/^container-[a-f0-9]{64}$/.test(value['bom-ref']) || Object.hasOwn(value, 'purl') || Object.hasOwn(value, 'group')
      || !text(prop('openguard:container:manifest')) || !text(prop('openguard:container:stage_or_service'))
      || !text(prop('openguard:container:image_ref')) || !['true', 'false'].includes(prop('openguard:container:pinned') ?? '')
      || !text(prop('openguard:container:base_family')) || !text(prop('openguard:container:evidence'))) return false;
  }
  if (Object.hasOwn(value, 'version') && !text(value.version) || Object.hasOwn(value, 'group') && !text(value.group)) return false;
  if (Object.hasOwn(value, 'purl') && !packageIdentity(value.name, value.version, value.purl)) return false;
  if (!Object.hasOwn(value, 'licenses')) return true;
  if (!Array.isArray(value.licenses) || value.licenses.length !== 1) return false;
  const [declared] = value.licenses;
  return record(declared) && (exact(declared, ['expression']) && text(declared.expression)
    || exact(declared, ['license']) && record(declared.license) && exact(declared.license, ['name']) && text(declared.license.name));
}

function cdx(value: Obj): boolean {
  if (!exact(value, ['$schema', 'bomFormat', 'specVersion', 'serialNumber', 'version', 'metadata', 'components', 'dependencies'])
    || value.$schema !== cdxSchema || value.bomFormat !== 'CycloneDX' || value.specVersion !== '1.5'
    || !text(value.serialNumber) || !uuid.test(value.serialNumber) || value.version !== 1
    || !record(value.metadata) || !exact(value.metadata, ['timestamp', 'component', 'tools', 'properties'])
    || !text(value.metadata.timestamp) || !timestamp.test(value.metadata.timestamp)
    || !properties(value.metadata.properties) || !cdxPart(value.metadata.component)
    || !Array.isArray(value.metadata.tools) || !value.metadata.tools.some(tool => record(tool) && tool.name === 'OpenGuard' && text(tool.version))
    || !Array.isArray(value.components) || !value.components.every(cdxPart) || !Array.isArray(value.dependencies)) return false;

  const ids = [value.metadata.component['bom-ref'], ...value.components.map(item => item['bom-ref'])];
  const parents: string[] = [], edges: Edge[] = [];
  for (const row of value.dependencies) {
    if (!record(row) || !exact(row, ['ref', 'dependsOn']) || !text(row.ref) || !ids.includes(row.ref)
      || !Array.isArray(row.dependsOn) || !row.dependsOn.every(text)) return false;
    parents.push(row.ref);
    edges.push(...row.dependsOn.map(child => [row.ref, child] as Edge));
  }
  return distinct(ids) && distinct(parents) && graphValid(ids, edges);
}

function spdxPart(value: unknown): value is Obj & { SPDXID: string } {
  if (!record(value) || !exact(value, ['SPDXID', 'name', 'downloadLocation', 'filesAnalyzed',
    'licenseConcluded', 'licenseDeclared', 'copyrightText', 'comment'], ['versionInfo', 'externalRefs', 'primaryPackagePurpose'])
    || !text(value.SPDXID) || value.SPDXID === documentId || !spdxId.test(value.SPDXID) || !text(value.name)
    || value.downloadLocation !== 'NOASSERTION' || value.filesAnalyzed !== false || !text(value.licenseDeclared)
    || value.licenseConcluded !== 'NOASSERTION' || value.copyrightText !== 'NOASSERTION' || !text(value.comment)) return false;
  if (Object.hasOwn(value, 'versionInfo') && !text(value.versionInfo)) return false;
  if (Object.hasOwn(value, 'primaryPackagePurpose')) {
    if (value.primaryPackagePurpose === 'OTHER') {
      if (!/^SPDXRef-ai-[a-f0-9]{64}$/.test(value.SPDXID) || Object.hasOwn(value, 'externalRefs')) return false;
      try {
        const properties: unknown = JSON.parse(value.comment);
        return record(properties) && ['model', 'dataset'].some(kind => properties['openguard:ai:asset_type'] === kind)
          && Object.entries(properties).every(([key, entry]) => key.startsWith('openguard:ai:') && typeof entry === 'string');
      } catch { return false; }
    }
    if (value.primaryPackagePurpose === 'CONTAINER') {
      if (!/^SPDXRef-container-[a-f0-9]{64}$/.test(value.SPDXID) || Object.hasOwn(value, 'externalRefs')) return false;
      try {
        const properties: unknown = JSON.parse(value.comment);
        return record(properties) && text(properties['openguard:container:manifest'])
          && text(properties['openguard:container:stage_or_service'])
          && text(properties['openguard:container:image_ref'])
          && ['true', 'false'].includes(String(properties['openguard:container:pinned']))
          && text(properties['openguard:container:base_family'])
          && text(properties['openguard:container:evidence'])
          && Object.entries(properties).every(([key, entry]) => key.startsWith('openguard:container:') && typeof entry === 'string');
      } catch { return false; }
    }
    return false;
  }
  if (!Object.hasOwn(value, 'externalRefs')) return true;
  if (!Array.isArray(value.externalRefs) || value.externalRefs.length !== 1) return false;
  const [ref] = value.externalRefs;
  return record(ref) && exact(ref, ['referenceCategory', 'referenceType', 'referenceLocator'])
    && ref.referenceCategory === 'PACKAGE-MANAGER' && ref.referenceType === 'purl'
    && packageIdentity(value.name, value.versionInfo, ref.referenceLocator);
}

function spdx(value: Obj): boolean {
  if (!exact(value, ['spdxVersion', 'dataLicense', 'SPDXID', 'name', 'documentNamespace', 'creationInfo',
    'packages', 'documentDescribes', 'relationships', 'comment'])
    || value.spdxVersion !== 'SPDX-2.3' || value.dataLicense !== 'CC0-1.0' || value.SPDXID !== documentId
    || !text(value.name) || !text(value.comment) || !text(value.documentNamespace)
    || !/^https:\/\/openguard\.local\/spdx\/[A-Za-z0-9.-]+-[0-9a-f]{16}$/.test(value.documentNamespace)
    || !record(value.creationInfo) || !exact(value.creationInfo, ['created', 'creators'])
    || !text(value.creationInfo.created) || !timestamp.test(value.creationInfo.created)
    || !Array.isArray(value.creationInfo.creators) || !value.creationInfo.creators.some(item =>
      text(item) && item.startsWith('Tool: OpenGuard-'))
    || !Array.isArray(value.packages) || !value.packages.every(spdxPart)
    || !Array.isArray(value.documentDescribes) || !value.documentDescribes.every(text)
    || !Array.isArray(value.relationships)) return false;

  const ids = value.packages.map(item => item.SPDXID);
  const described: string[] = [], edges: Edge[] = [];
  for (const row of value.relationships) {
    if (!record(row) || !exact(row, ['spdxElementId', 'relationshipType', 'relatedSpdxElement'])
      || !text(row.spdxElementId) || !text(row.relatedSpdxElement)) return false;
    if (row.relationshipType === 'DESCRIBES' && row.spdxElementId === documentId) described.push(row.relatedSpdxElement);
    else if (row.relationshipType === 'DEPENDS_ON') edges.push([row.spdxElementId, row.relatedSpdxElement]);
    else return false;
  }
  return distinct(ids) && distinct(value.documentDescribes) && distinct(described)
    && value.documentDescribes.length === described.length
    && value.documentDescribes.every(id => ids.includes(id) && described.includes(id)) && graphValid(ids, edges);
}

/** Validate the document shape expected from OpenGuard's real export endpoint. */
export function validateSbomPayload(format: SbomFormat, payload: unknown): Obj {
  if (!record(payload) || !(format === 'cyclonedx' && cdx(payload) || format === 'spdx' && spdx(payload))) {
    throw new Error('SBOM 数据不符合导出契约。');
  }
  return payload;
}
