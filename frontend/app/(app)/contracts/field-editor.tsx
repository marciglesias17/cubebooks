"use client";

// Drag-and-drop placement of signature fields over the rasterized PDF.
//
// Coordinates are normalized 0..1 with a top-left origin, which is exactly a
// CSS percentage — so there is no conversion anywhere in this file. Zoom is a
// width percentage on the page wrapper, which makes it scale-invariant for
// free: a field at x=0.25 sits a quarter across the page at any zoom level.

import { useCallback, useRef, useState } from "react";
import { Trash2, ZoomIn, ZoomOut } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { boxStyle, clamp01, normalizedPoint, PageStack } from "@/components/app/page-stack";
import { FIELD_KINDS, FIELD_LABEL, type ContractField, type PageSize } from "./shared";

const MIN_SIZE = 0.02;
const NUDGE = 0.002;
const NUDGE_LARGE = 0.01;
const ZOOM_LEVELS = [0.5, 0.75, 1, 1.5, 2];

type DragState = {
  index: number;
  mode: "move" | "resize";
  grabX: number;
  grabY: number;
  page: HTMLElement;
};

type FieldEditorProps = {
  contractId: string;
  pageSizes: PageSize[];
  fields: ContractField[];
  onChange: (fields: ContractField[]) => void;
  signerId: string | null;
  readOnly?: boolean;
  /** The raster already has the values burned in (signed contract), so the
   *  field boxes must not be drawn on top of the real signature. */
  stamped?: boolean;
  /** Identity of the document being rasterized, used as a cache key. */
  version?: string;
};

export function FieldEditor({
  contractId,
  pageSizes,
  fields,
  onChange,
  signerId,
  readOnly = false,
  stamped = false,
  version = "0",
}: FieldEditorProps) {
  const [armed, setArmed] = useState<string | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [zoom, setZoom] = useState(1);
  const drag = useRef<DragState | null>(null);

  const addField = useCallback(
    (page: number, x: number, y: number) => {
      if (!armed || readOnly) return;
      const spec = FIELD_KINDS.find((f) => f.value === armed);
      const size = pageSizes[page];
      if (!spec || !size) return;
      // Default box sizes are expressed in PDF points, so they normalize
      // against the real page — a field looks the same on A4 and on Letter.
      const w = Math.min(0.9, spec.wPt / size.width);
      const h = Math.min(0.5, spec.hPt / size.height);
      const next: ContractField = {
        signer_id: signerId,
        page,
        kind: spec.value,
        x: clamp01(Math.min(x - w / 2, 1 - w)),
        y: clamp01(Math.min(y - h / 2, 1 - h)),
        w,
        h,
        required: true,
        label: spec.label,
        font_size_pt: 10,
        position: fields.length,
      };
      onChange([...fields, next]);
      setSelected(fields.length);
      setArmed(null);
    },
    [armed, fields, onChange, pageSizes, readOnly, signerId],
  );

  const onPointerDown = (
    event: React.PointerEvent<HTMLElement>,
    index: number,
    mode: "move" | "resize",
  ) => {
    if (readOnly) return;
    event.stopPropagation();
    event.preventDefault();
    const page = (event.target as HTMLElement).closest<HTMLElement>("[data-page]");
    if (!page) return;
    const field = fields[index];
    const point = normalizedPoint(page, event.clientX, event.clientY);
    drag.current = {
      index,
      mode,
      grabX: point.x - field.x,
      grabY: point.y - field.y,
      page,
    };
    setSelected(index);
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  };

  const onPointerMove = (event: React.PointerEvent<HTMLElement>) => {
    const state = drag.current;
    if (!state) return;
    const point = normalizedPoint(state.page, event.clientX, event.clientY);
    onChange(
      fields.map((field, index) => {
        if (index !== state.index) return field;
        if (state.mode === "move") {
          return {
            ...field,
            x: clamp01(Math.min(point.x - state.grabX, 1 - field.w)),
            y: clamp01(Math.min(point.y - state.grabY, 1 - field.h)),
          };
        }
        return {
          ...field,
          w: Math.max(MIN_SIZE, Math.min(point.x - field.x, 1 - field.x)),
          h: Math.max(MIN_SIZE, Math.min(point.y - field.y, 1 - field.y)),
        };
      }),
    );
  };

  const endDrag = () => {
    drag.current = null;
  };

  const removeAt = (index: number) => {
    onChange(fields.filter((_, i) => i !== index));
    setSelected(null);
  };

  const nudge = (index: number, dx: number, dy: number) => {
    onChange(
      fields.map((field, i) =>
        i === index
          ? {
              ...field,
              x: clamp01(Math.min(field.x + dx, 1 - field.w)),
              y: clamp01(Math.min(field.y + dy, 1 - field.h)),
            }
          : field,
      ),
    );
  };

  const onKeyDown = (event: React.KeyboardEvent, index: number) => {
    if (readOnly) return;
    const step = event.shiftKey ? NUDGE_LARGE : NUDGE;
    const moves: Record<string, [number, number]> = {
      ArrowLeft: [-step, 0],
      ArrowRight: [step, 0],
      ArrowUp: [0, -step],
      ArrowDown: [0, step],
    };
    if (moves[event.key]) {
      event.preventDefault();
      nudge(index, ...moves[event.key]);
    } else if (event.key === "Delete" || event.key === "Backspace") {
      event.preventDefault();
      removeAt(index);
    }
  };

  const overlay = (page: number) => (
    <>
      {(stamped ? [] : fields).map((field, index) =>
        field.page !== page ? null : (
          <div
            key={index}
            role="button"
            tabIndex={0}
            aria-label={`${FIELD_LABEL[field.kind] ?? field.kind}, página ${page + 1}`}
            onPointerDown={(event) => onPointerDown(event, index, "move")}
            onPointerMove={onPointerMove}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
            onKeyDown={(event) => onKeyDown(event, index)}
            onClick={(event) => event.stopPropagation()}
            style={boxStyle(field.x, field.y, field.w, field.h)}
            className={[
              "absolute flex items-center justify-center rounded-sm border-2 text-[11px] font-medium",
              readOnly ? "cursor-default" : "cursor-move touch-none",
              selected === index
                ? "border-primary bg-primary/20 ring-2 ring-primary/40"
                : "border-blue-500/70 bg-blue-500/15 hover:bg-blue-500/25",
            ].join(" ")}
          >
            <span className="pointer-events-none truncate px-1">
              {field.label || FIELD_LABEL[field.kind] || field.kind}
            </span>
            {!readOnly && selected === index && (
              <span
                role="button"
                aria-label="Redimensionar"
                onPointerDown={(event) => onPointerDown(event, index, "resize")}
                onPointerMove={onPointerMove}
                onPointerUp={endDrag}
                className="absolute -bottom-1 -right-1 size-3 cursor-se-resize touch-none rounded-sm border border-white bg-primary"
              />
            )}
          </div>
        ),
      )}
    </>
  );

  return (
    <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,1fr)_260px]">
      <div>
        {/* Placement needs a pointer and room; below lg the document is
            read-only rather than cramped and frustrating. */}
        <div className="mb-2 rounded-md border bg-muted/30 px-3 py-2 text-xs text-muted-foreground lg:hidden">
          Para colocar campos usa un ordenador. Aquí puedes revisar el documento.
        </div>
        <PageStack
          pageSizes={pageSizes}
          // `v` identifies WHICH document is being rasterized. Without it the
          // URL is identical before and after signing, so a browser that cached
          // the draft keeps serving the unsigned page until its entry expires —
          // no-cache on the response cannot retract a copy already stored.
          srcFor={(page, width) =>
            `/api/contracts/${contractId}/pages/${page}.png?w=${width}&v=${version}`
          }
          overlay={overlay}
          onPageClick={armed ? addField : undefined}
          zoom={zoom}
          className={armed ? "cursor-crosshair" : undefined}
        />
      </div>

      <div className="space-y-4 lg:sticky lg:top-4">
        <div className="rounded-lg border bg-card p-4">
          <div className="mb-2 flex items-center justify-between">
            <h3 className="text-sm font-semibold">Campos</h3>
            <div className="flex items-center gap-1">
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label="Alejar"
                disabled={zoom <= ZOOM_LEVELS[0]}
                onClick={() =>
                  setZoom((z) => ZOOM_LEVELS[Math.max(0, ZOOM_LEVELS.indexOf(z) - 1)] ?? z)
                }
              >
                <ZoomOut className="size-4" />
              </Button>
              <span className="w-10 text-center text-xs tabular-nums text-muted-foreground">
                {Math.round(zoom * 100)}%
              </span>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label="Acercar"
                disabled={zoom >= ZOOM_LEVELS[ZOOM_LEVELS.length - 1]}
                onClick={() =>
                  setZoom(
                    (z) =>
                      ZOOM_LEVELS[
                        Math.min(ZOOM_LEVELS.length - 1, ZOOM_LEVELS.indexOf(z) + 1)
                      ] ?? z,
                  )
                }
              >
                <ZoomIn className="size-4" />
              </Button>
            </div>
          </div>

          {stamped ? (
            <p className="text-xs text-muted-foreground">
              Contrato firmado. Estás viendo el documento definitivo, con la firma
              y los datos ya incorporados al PDF.
            </p>
          ) : readOnly ? (
            <p className="text-xs text-muted-foreground">
              El contrato ya se ha enviado; los campos no se pueden modificar.
            </p>
          ) : (
            <>
              <p className="mb-2 text-xs text-muted-foreground">
                {armed
                  ? "Haz clic en el documento para colocarlo."
                  : "Elige un tipo y haz clic en el documento."}
              </p>
              <div className="grid grid-cols-2 gap-1.5">
                {FIELD_KINDS.map((spec) => (
                  <Button
                    key={spec.value}
                    type="button"
                    size="sm"
                    variant={armed === spec.value ? "default" : "outline"}
                    onClick={() => setArmed(armed === spec.value ? null : spec.value)}
                  >
                    {spec.label}
                  </Button>
                ))}
              </div>
            </>
          )}
        </div>

        {selected !== null && fields[selected] && !readOnly && (
          <div className="space-y-3 rounded-lg border bg-card p-4">
            <h3 className="text-sm font-semibold">
              {FIELD_LABEL[fields[selected].kind] ?? fields[selected].kind}
            </h3>
            <p className="text-xs text-muted-foreground">
              Página {fields[selected].page + 1}. Usa las flechas para ajustar
              (Mayús para pasos mayores).
            </p>
            <div className="flex items-center justify-between">
              <Label htmlFor="field-required" className="text-sm font-normal">
                Obligatorio
              </Label>
              <Switch
                id="field-required"
                checked={fields[selected].required}
                onCheckedChange={(checked) =>
                  onChange(
                    fields.map((field, i) =>
                      i === selected ? { ...field, required: checked } : field,
                    ),
                  )
                }
              />
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="w-full text-destructive"
              onClick={() => removeAt(selected)}
            >
              <Trash2 className="size-4" /> Eliminar campo
            </Button>
          </div>
        )}

        <div className="rounded-lg border bg-card p-4 text-xs text-muted-foreground">
          {stamped ? (
            <>
              {fields.length} campo{fields.length === 1 ? "" : "s"} firmado
              {fields.length === 1 ? "" : "s"} sobre {pageSizes.length} página
              {pageSizes.length === 1 ? "" : "s"}. El certificado de firma va como
              última página del PDF descargable.
            </>
          ) : (
            <>
              {fields.length} campo{fields.length === 1 ? "" : "s"} colocado
              {fields.length === 1 ? "" : "s"} en {pageSizes.length} página
              {pageSizes.length === 1 ? "" : "s"}.
            </>
          )}
        </div>
      </div>
    </div>
  );
}
