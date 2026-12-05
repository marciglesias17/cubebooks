// Saving and sharing files from the browser.
//
// On desktop a plain <a download> pointing at the endpoint is all it takes. A
// phone, and above all the installed iPhone app, has no downloads bar, so there
// the file is fetched into memory and handed to the system share sheet
// ("Guardar en Archivos", Mail, AirDrop...). navigator.share() only works
// inside a tap, and the tap that started the fetch is long gone by the time the
// file arrives: callers fetch first and show a "Guardar" button once ready.

import { api, ApiError } from "@/lib/api";

/**
 * Phone or tablet: prefer the share sheet over <a download>. True for a
 * touch-first device and for the app installed on an iPhone or iPad
 * (navigator.standalone, which only iOS has). An app installed from a desktop
 * browser is deliberately not included: it runs in a window with a working
 * download bar, and the Windows share dialog cannot even save to disk.
 */
export function prefersShareSheet(): boolean {
  if (typeof window === "undefined") return false;
  return (
    (navigator as Navigator & { standalone?: boolean }).standalone === true ||
    window.matchMedia("(pointer: coarse)").matches
  );
}

/** Filename from a Content-Disposition header: RFC 5987 `filename*` wins. */
export function filenameFromDisposition(header: string | null): string | null {
  if (!header) return null;
  const extended = /filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)/.exec(header);
  if (extended) {
    try {
      return decodeURIComponent(extended[1].trim());
    } catch {
      /* malformed escape: fall back to the plain parameter */
    }
  }
  const plain = /filename\s*=\s*(?:"([^"]*)"|([^;]+))/.exec(header);
  return plain ? (plain[1] ?? plain[2]).trim() || null : null;
}

/**
 * Fetch a URL into a File. Same-origin `/api/...` URLs go through api() so
 * they get its session handling and error messages; anything else (`blob:`)
 * is fetched directly. The name comes from Content-Disposition when present.
 */
export async function fetchFile(url: string, fallbackName: string): Promise<File> {
  let res: Response;
  if (url.startsWith("/api/")) {
    const result = await api<unknown>(url.slice("/api".length));
    if (!(result instanceof Response)) {
      throw new ApiError(500, "La respuesta no es un fichero");
    }
    res = result;
  } else {
    res = await fetch(url);
    if (!res.ok) throw new ApiError(res.status, res.statusText || "Error");
  }
  const blob = await res.blob();
  const name = filenameFromDisposition(res.headers.get("content-disposition")) ?? fallbackName;
  return new File([blob], name, { type: blob.type });
}

/** Whether the system share sheet accepts this file. */
export function canShareFile(file: File): boolean {
  return (
    typeof navigator !== "undefined" &&
    typeof navigator.canShare === "function" &&
    navigator.canShare({ files: [file] })
  );
}

/** Classic download of an in-memory file through a temporary <a download>. */
export function downloadFile(file: File): void {
  const url = URL.createObjectURL(file);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = file.name;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  // The click only queues the download: give it time before freeing the blob.
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/**
 * Hand a fetched file to the user: share sheet on a phone or tablet that can
 * share files, download everywhere else (desktop always downloads, even where
 * the browser has a share dialog). Must run inside a tap. Resolves false when
 * the user dismissed the share sheet.
 */
export async function saveFile(file: File): Promise<boolean> {
  if (prefersShareSheet() && canShareFile(file)) {
    try {
      await navigator.share({ files: [file] });
      return true;
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return false;
      // NotAllowedError and friends: fall through to a plain download.
    }
  }
  downloadFile(file);
  return true;
}

/**
 * Whether to offer "Compartir" for a link: a touch device or the installed app
 * with navigator.share() (links need no canShare check). Desktop browsers keep
 * their copy button alone, even the ones that do have a share dialog.
 */
export function canShareLinks(): boolean {
  return (
    typeof navigator !== "undefined" &&
    typeof navigator.share === "function" &&
    prefersShareSheet()
  );
}

/**
 * Share a link through the system sheet. Must run inside a tap. Resolves
 * "cancelled" when the user dismissed the sheet and "failed" when the browser
 * refused, so the caller can fall back to copying.
 */
export async function shareLink(data: {
  title: string;
  url: string;
}): Promise<"shared" | "cancelled" | "failed"> {
  if (!canShareLinks()) return "failed";
  try {
    await navigator.share(data);
    return "shared";
  } catch (err) {
    return err instanceof DOMException && err.name === "AbortError" ? "cancelled" : "failed";
  }
}
