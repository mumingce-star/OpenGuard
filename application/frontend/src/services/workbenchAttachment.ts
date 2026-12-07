import { accountRequestOptions, handleAccountResponse } from "./auth";
import { ApiError } from "./scans";

const apiBase = (import.meta.env.VITE_API_BASE_URL || "/api/v1").replace(/\/$/, "");

export async function readWorkbenchAttachment(path: string, media: string, signal?: AbortSignal): Promise<Blob> {
  const response = await fetch(apiBase + path, accountRequestOptions({ method: "GET", cache: "no-store", signal }));
  handleAccountResponse(response.status);
  if (!response.ok) {
    const result = await response.json().catch(() => null);
    throw new ApiError(response.status, "附件读取失败（HTTP " + response.status + "）。", result?.error?.code);
  }
  if (response.headers.get("content-type")?.split(";")[0].trim() !== media) {
    throw new Error("附件类型与所选格式不一致，已停止下载。");
  }
  const digest = response.headers.get("content-digest");
  const bytes = await response.arrayBuffer();
  if (digest) {
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const encoded = btoa(String.fromCharCode(...hash));
    if (digest !== "sha-256=:" + encoded + ":") throw new Error("附件 SHA-256 校验失败，已停止下载。");
  }
  signal?.throwIfAborted();
  return new Blob([bytes], { type: media });
}

export function saveWorkbenchAttachment(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
