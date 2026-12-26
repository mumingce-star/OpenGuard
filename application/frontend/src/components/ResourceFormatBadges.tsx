import { sourceFormatLabels, type SourceFormat } from "../services/sourceFormats";

export function ResourceFormatBadges({ formats, verified }: { formats: readonly SourceFormat[]; verified?: boolean }) {
  if (!formats.length) return null;
  return <span className="og-v33-format-roster" aria-label="证据来源格式">
    {formats.map(format => <span className="og-v33-format-badge" key={format} data-source-format={format}
      title={verified ? "服务端证据格式" : "根据证据路径识别"}>{Object.hasOwn(sourceFormatLabels, format) ? sourceFormatLabels[format] : "来源待确认"}</span>)}
  </span>;
}
