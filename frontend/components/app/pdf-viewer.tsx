"use client";

// Document viewer behind PdfDialog.
//
// Desktop keeps the browser's own PDF viewer in an iframe. Touch devices and
// narrow screens cannot: iOS paints only the first page of a PDF inside an
// iframe and Android paints nothing. There (and for blob: URLs everywhere,
// which Safari will not frame) the document is fetched and shown
// as images in a scrollable column: PDF pages are rasterised with pdf.js
// (loaded on demand, one page at a time as it scrolls into view) and an
// `image/*` response is shown as is.

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Minus, Plus } from "lucide-react";
import { ApiError } from "@/lib/api";
import { fetchFile } from "@/lib/download";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { cn } from "@/lib/utils";

type PdfDocument = import("pdfjs-dist").PDFDocumentProxy;

const TOUCH_QUERY = "(pointer: coarse), (max-width: 767px)";

function subscribeTouch(onChange: () => void) {
  const mql = window.matchMedia(TOUCH_QUERY);
  mql.addEventListener("change", onChange);
  return () => mql.removeEventListener("change", onChange);
}

/** True where the iframe viewer does not work: touch devices and below md. */
export function useTouchViewer(): boolean {
  return useSyncExternalStore(
    subscribeTouch,
    () => window.matchMedia(TOUCH_QUERY).matches,
    () => false,
  );
}

type PdfViewerProps = {
  url: string;
  title?: string;
  /** Name for the fetched file when the response carries none. */
  filename?: string;
  className?: string;
  /** Touch mode only: the fetched document, so the caller can offer "Guardar". */
  onFile?: (file: File) => void;
};

export function PdfViewer({ url, title, filename, className, onFile }: PdfViewerProps) {
  const touch = useTouchViewer();
  // A blob: document (generated payslip, template preview) inherits this
  // page's `frame-ancestors 'none'` policy, and WebKit then refuses to show it
  // in an iframe even on desktop: those always take the image viewer. Desktop
  // callers open such documents in a new tab instead, and PdfDialog keeps
  // "Abrir en pestaña" there for the native viewer.
  if (!touch && !url.startsWith("blob:")) {
    return (
      <iframe
        src={url}
        title={title ?? "Documento PDF"}
        className={cn("min-h-0 w-full flex-1 rounded border", className)}
      />
    );
  }
  // Keyed by URL so every document starts from a clean loading state.
  return (
    <RasterViewer
      key={url}
      url={url}
      title={title}
      filename={filename}
      className={className}
      onFile={onFile}
    />
  );
}

// --- Touch viewer ------------------------------------------------------------

type Loaded =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "image"; src: string }
  | { kind: "pdf"; doc: PdfDocument };

const ZOOM_STEPS = [1, 1.5, 2, 3];
// Rendered page width in pixels: sharp at 3x zoom on a phone while staying far
// below the iOS canvas limit (an A4 page is about 4.6 megapixels at this width).
const RENDER_WIDTH = 1800;

async function isPdf(file: File): Promise<boolean> {
  if (file.type.includes("pdf")) return true;
  const head = new Uint8Array(await file.slice(0, 5).arrayBuffer());
  return String.fromCharCode(...head) === "%PDF-";
}

async function openPdf(file: File) {
  // The legacy build runs on older iOS versions than the default one.
  const pdfjs = await import("pdfjs-dist/legacy/build/pdf.mjs");
  pdfjs.GlobalWorkerOptions.workerSrc = new URL(
    "pdfjs-dist/legacy/build/pdf.worker.min.mjs",
    import.meta.url,
  ).toString();
  // Decoders, fonts and character maps some PDFs need (scans use JBIG2/JPEG
  // 2000). scripts/copy-pdfjs-assets.mjs copies them into public/ at build.
  return pdfjs.getDocument({
    data: await file.arrayBuffer(),
    wasmUrl: "/pdfjs/wasm/",
    standardFontDataUrl: "/pdfjs/standard_fonts/",
    cMapUrl: "/pdfjs/cmaps/",
    cMapPacked: true,
  });
}

function RasterViewer({ url, title, filename, className, onFile }: PdfViewerProps) {
  const [loaded, setLoaded] = useState<Loaded>({ kind: "loading" });
  const [zoom, setZoom] = useState(1);
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);

  // The latest callback without re-running the fetch when the parent re-renders.
  const onFileRef = useRef(onFile);
  useEffect(() => {
    onFileRef.current = onFile;
  });

  useEffect(() => {
    let cancelled = false;
    let objectUrl: string | null = null;
    let task: { destroy: () => Promise<void> } | null = null;

    (async () => {
      const file = await fetchFile(url, filename ?? `${title ?? "documento"}.pdf`);
      if (cancelled) return;
      onFileRef.current?.(file);
      if (file.type.startsWith("image/")) {
        objectUrl = URL.createObjectURL(file);
        setLoaded({ kind: "image", src: objectUrl });
        return;
      }
      if (!(await isPdf(file))) {
        setLoaded({ kind: "error", message: "Este tipo de documento no se puede previsualizar." });
        return;
      }
      const loadingTask = await openPdf(file);
      task = loadingTask;
      if (cancelled) {
        loadingTask.destroy().catch(() => {});
        return;
      }
      const doc = await loadingTask.promise;
      if (cancelled) return;
      setLoaded({ kind: "pdf", doc });
    })().catch((err) => {
      if (cancelled) return;
      console.error(err);
      setLoaded({
        kind: "error",
        message: err instanceof ApiError ? err.message : "No se pudo cargar el documento.",
      });
    });

    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      task?.destroy().catch(() => {});
    };
  }, [url, title, filename]);

  const zoomIndex = ZOOM_STEPS.indexOf(zoom);

  return (
    <div className={cn("relative min-h-0 w-full flex-1", className)}>
      <div
        ref={setScroller}
        className="absolute inset-0 overflow-auto overscroll-contain rounded border bg-muted/40"
      >
        {loaded.kind === "loading" && (
          <div className="flex h-full items-center justify-center gap-2 text-sm text-muted-foreground">
            <Spinner /> Cargando documento…
          </div>
        )}
        {loaded.kind === "error" && (
          <div className="flex h-full items-center justify-center p-6 text-center text-sm text-muted-foreground">
            {loaded.message}
          </div>
        )}
        {(loaded.kind === "image" || loaded.kind === "pdf") && (
          <div className="space-y-2 p-2" style={{ width: `${zoom * 100}%` }}>
            {loaded.kind === "image" ? (
              // A blob URL: next/image has nothing to optimise here.
              // eslint-disable-next-line @next/next/no-img-element
              <img src={loaded.src} alt={title ?? "Documento"} className="w-full bg-white shadow-sm" />
            ) : (
              Array.from({ length: loaded.doc.numPages }, (_, index) => (
                <PdfPage key={index} doc={loaded.doc} number={index + 1} root={scroller} />
              ))
            )}
          </div>
        )}
      </div>
      {(loaded.kind === "image" || loaded.kind === "pdf") && (
        <div className="absolute right-3 bottom-3 flex gap-2">
          <Button
            variant="outline"
            className="size-11 rounded-full shadow-md"
            aria-label="Reducir"
            disabled={zoomIndex <= 0}
            onClick={() => setZoom(ZOOM_STEPS[zoomIndex - 1])}
          >
            <Minus className="size-5" />
          </Button>
          <Button
            variant="outline"
            className="size-11 rounded-full shadow-md"
            aria-label="Ampliar"
            disabled={zoomIndex >= ZOOM_STEPS.length - 1}
            onClick={() => setZoom(ZOOM_STEPS[zoomIndex + 1])}
          >
            <Plus className="size-5" />
          </Button>
        </div>
      )}
    </div>
  );
}

type RenderedPage = { src: string; width: number; height: number };

// One PDF page. Holds an A4-shaped placeholder until it comes near the
// viewport, then renders once and keeps the result as an image: a canvas per
// page would exhaust the canvas memory iOS allows on a long contract.
function PdfPage({
  doc,
  number,
  root,
}: {
  doc: PdfDocument;
  number: number;
  root: HTMLDivElement | null;
}) {
  const holder = useRef<HTMLDivElement | null>(null);
  const [near, setNear] = useState(false);
  const [page, setPage] = useState<RenderedPage | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const element = holder.current;
    if (!element || !root || near) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setNear(true);
      },
      { root, rootMargin: "800px 0px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [root, near]);

  useEffect(() => {
    if (!near) return;
    let cancelled = false;
    let objectUrl: string | null = null;

    (async () => {
      const pdfPage = await doc.getPage(number);
      const base = pdfPage.getViewport({ scale: 1 });
      const viewport = pdfPage.getViewport({ scale: RENDER_WIDTH / base.width });
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(viewport.width);
      canvas.height = Math.round(viewport.height);
      try {
        await pdfPage.render({ canvas, viewport }).promise;
        const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve));
        if (!blob) throw new Error("canvas.toBlob returned nothing");
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setPage({ src: objectUrl, width: canvas.width, height: canvas.height });
      } finally {
        // Free the backing store now instead of waiting for garbage collection.
        canvas.width = 0;
        canvas.height = 0;
        pdfPage.cleanup();
      }
    })().catch((err) => {
      if (cancelled) return;
      console.error(err);
      setFailed(true);
    });

    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [near, doc, number]);

  return (
    <div
      ref={holder}
      className="flex w-full items-center justify-center bg-white shadow-sm"
      style={{ aspectRatio: page ? `${page.width} / ${page.height}` : "1 / 1.414" }}
    >
      {page ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={page.src} alt={`Página ${number}`} className="size-full" />
      ) : failed ? (
        <span className="text-sm text-neutral-500">No se pudo mostrar la página {number}</span>
      ) : (
        <Spinner className="text-neutral-400" />
      )}
    </div>
  );
}
