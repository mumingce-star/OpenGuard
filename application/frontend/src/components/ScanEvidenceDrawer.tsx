import type { Scan } from "../types/domain";
import { EvidenceReader } from "./EvidenceReader";
import { Dialog } from "./ui";

export function EvidenceIds({ ids, open }: { ids: readonly string[]; open?: (id: string) => void }) {
  return <div className="og-v32-evidence-ids">
    <span>Evidence ID</span>
    {ids.length ? [...new Set(ids)].map(id => open
      ? <button key={id} type="button" onClick={() => open(id)} aria-label={"打开证据 " + id}><code>{id}</code></button>
      : <code key={id}>{id}</code>) : <small>待补充</small>}
  </div>;
}

export function ScanEvidenceDrawer({ scan, id, close }: { scan: Scan; id: string; close: () => void }) {
  return <Dialog title="证据原文" onClose={close} className="og-v32-drawer">
    <EvidenceReader key={id} scan={scan} ids={[id]} initialId={id} />
  </Dialog>;
}
