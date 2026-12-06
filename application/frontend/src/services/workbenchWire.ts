export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export const isText = (value: unknown): value is string => typeof value === "string" && !!value.trim();
export const isNullableText = (value: unknown): value is string | null => value === null || isText(value);
export const isCount = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
export const isHash = (value: unknown): value is string => typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
export const isUtc = (value: unknown): value is string =>
  isText(value) && /Z$/.test(value) && Number.isFinite(Date.parse(value));
export const isTextList = (value: unknown): value is string[] => Array.isArray(value) && value.every(isText);

export type WorkbenchPage<T> = {
  schema_version: string;
  total: number; limit: number; offset: number; has_more: boolean; items: T[];
};

export function decodePage<T>(
  value: unknown, schema: string, decodeItem: (item: unknown) => T, expected?: { offset: number; limit: number },
): WorkbenchPage<T> {
  if (!isRecord(value) || value.schema_version !== schema || !isCount(value.total) ||
    !isCount(value.limit) || value.limit < 1 || value.limit > 100 || !isCount(value.offset) ||
    typeof value.has_more !== "boolean" || !Array.isArray(value.items) ||
    value.items.length !== Math.min(value.limit, Math.max(value.total - value.offset, 0)) ||
    value.has_more !== (value.offset + value.items.length < value.total) ||
    (expected && (expected.offset !== value.offset || expected.limit !== value.limit))) {
    throw new Error("工作台分页响应不符合接口约定。");
  }
  const { total, limit, offset, has_more } = value;
  return { schema_version: schema, total, limit, offset, has_more, items: value.items.map(decodeItem) };
}
