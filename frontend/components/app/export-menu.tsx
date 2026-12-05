"use client";

// Export dropdown for list pages: downloads the currently filtered set as
// XLSX/CSV/PDF.
//
// Desktop clicks a temporary <a download> pointing at the export endpoint —
// same-origin, so the session cookie rides along and the filename comes from
// the Content-Disposition header.
//
// A phone or tablet has no reliable download: the file is fetched first and a
// "Guardar" button appears, whose own tap opens the system share sheet
// (navigator.share only works inside a tap). The fetched file belongs to the
// filters it was exported with: changing them, or the X next to the button,
// brings the menu back.

import { useState } from "react";
import { Download, Share, X } from "lucide-react";
import { toast } from "sonner";
import { ApiError, qs } from "@/lib/api";
import { canShareFile, downloadFile, fetchFile, prefersShareSheet, saveFile } from "@/lib/download";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

const FORMATS = [
  { extension: "xlsx", label: "Excel (.xlsx)" },
  { extension: "csv", label: "CSV" },
  { extension: "pdf", label: "PDF" },
] as const;

type ExportMenuProps = {
  /** Export endpoint path without extension, e.g. "/api/exports/invoices". */
  baseUrl: string;
  /** Current list filters; empty values are skipped by qs(). */
  filters: Record<string, string | number | boolean | null | undefined>;
};

export function ExportMenu({ baseUrl, filters }: ExportMenuProps) {
  const [preparing, setPreparing] = useState(false);
  // The fetched export and the filtered list it was made from.
  const [fetched, setFetched] = useState<{ file: File; source: string } | null>(null);
  const source = `${baseUrl}${qs(filters)}`;
  // An export of other filters is stale: never offer it for the current list.
  const ready = fetched?.source === source ? fetched.file : null;

  function downloadDirect(url: string) {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = ""; // server picks the filename via Content-Disposition
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  }

  async function download(extension: string) {
    const url = `${baseUrl}.${extension}${qs(filters)}`;
    if (!prefersShareSheet()) {
      downloadDirect(url);
      return;
    }
    setPreparing(true);
    try {
      const file = await fetchFile(url, `exportacion.${extension}`);
      if (canShareFile(file)) {
        setFetched({ file, source });
        toast.success("Exportación lista: toca Guardar");
      } else {
        // No share sheet for files (some Android browsers): plain download.
        downloadFile(file);
      }
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "No se pudo exportar");
    } finally {
      setPreparing(false);
    }
  }

  if (ready) {
    return (
      <div className="flex items-center gap-1">
        <Button
          onClick={async () => {
            // Dismissing the sheet keeps the button so the user can try again.
            if (await saveFile(ready)) setFetched(null);
          }}
        >
          <Share className="size-4" />
          Guardar
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Descartar la exportación"
          onClick={() => setFetched(null)}
        >
          <X className="size-4" />
        </Button>
      </div>
    );
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" disabled={preparing}>
          <Download className="size-4" />
          {preparing ? "Preparando…" : "Exportar"}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {FORMATS.map(({ extension, label }) => (
          <DropdownMenuItem key={extension} onSelect={() => download(extension)}>
            {label}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
