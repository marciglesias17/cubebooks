"use client";

// Shared near-fullscreen PDF viewer: documents open in an overlay instead of
// a browser tab. Controlled by the caller: render with url=null to hide.
// Below md it fills the screen and its buttons grow to 44 px touch targets.

import { useState } from "react";
import { ExternalLink, Share, XIcon } from "lucide-react";
import { toast } from "sonner";
import { saveFile } from "@/lib/download";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { PdfViewer, useTouchViewer } from "@/components/app/pdf-viewer";

export type PdfTarget = {
  url: string;
  title?: string;
  /** Name used by "Guardar" when the response does not carry one (blob: URLs). */
  filename?: string;
} | null;

export function PdfDialog({ target, onClose }: { target: PdfTarget; onClose: () => void }) {
  if (!target) return null;
  // Keyed by URL so the fetched file of one document never leaks into the next.
  return <PdfDialogContent key={target.url} target={target} onClose={onClose} />;
}

function PdfDialogContent({
  target,
  onClose,
}: {
  target: NonNullable<PdfTarget>;
  onClose: () => void;
}) {
  // Set by the image viewer once it has fetched the document; the desktop
  // iframe never reports one and keeps its own download button.
  const [file, setFile] = useState<File | null>(null);
  // A blob: URL only lives in this page, and the installed phone app cannot
  // be trusted to load it anywhere else. A desktop browser can: there the new
  // tab is the way to the native viewer (print, search, text selection), which
  // the image viewer used for blob: documents does not have.
  const touch = useTouchViewer();
  const canOpenInTab = !touch || !target.url.startsWith("blob:");

  async function save() {
    if (!file) return;
    try {
      await saveFile(file);
    } catch {
      toast.error("No se pudo guardar el documento");
    }
  }

  return (
    <Dialog open onOpenChange={() => onClose()}>
      <DialogContent
        showCloseButton={false}
        className="flex h-[92vh] flex-col gap-3 sm:max-w-[min(1100px,95vw)] max-md:top-0 max-md:h-dvh max-md:max-h-none max-md:max-w-none! max-md:rounded-none max-md:p-2 max-md:pt-[max(0.5rem,env(safe-area-inset-top))] max-md:pb-[max(0.5rem,env(safe-area-inset-bottom))]"
      >
        <DialogHeader className="flex-row items-center gap-3 space-y-0 pr-10 max-md:gap-1 max-md:pr-0 max-md:pl-2">
          <DialogTitle className="flex-1 truncate max-md:leading-normal">
            {target.title ?? "Documento"}
          </DialogTitle>
          {file && (
            <Button variant="outline" size="sm" className="max-md:size-11" onClick={save}>
              <Share className="size-3.5 max-md:size-5" />
              <span className="max-md:sr-only">Guardar</span>
            </Button>
          )}
          {canOpenInTab && (
            <Button variant="outline" size="sm" className="max-md:size-11" asChild>
              <a href={target.url} target="_blank" rel="noreferrer">
                <ExternalLink className="size-3.5 max-md:size-5" />
                <span className="max-md:sr-only">Abrir en pestaña</span>
              </a>
            </Button>
          )}
          <DialogClose asChild>
            <Button
              variant="ghost"
              size="icon-sm"
              className="absolute top-2 right-2 max-md:static max-md:size-11"
            >
              {/* An explicit size: any size-* class turns off the button default. */}
              <XIcon className="size-4 max-md:size-5" />
              <span className="sr-only">Cerrar</span>
            </Button>
          </DialogClose>
        </DialogHeader>
        <PdfViewer
          url={target.url}
          title={target.title}
          filename={target.filename}
          onFile={setFile}
        />
      </DialogContent>
    </Dialog>
  );
}
