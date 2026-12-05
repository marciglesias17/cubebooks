"use client";

// Draw-or-type signature capture on a raw <canvas>. No dependency: the actual
// work is a pointerdown/move/up loop, and we need a typed mode in the same
// widget anyway.
//
// Two details that separate a signature from a scribble:
//   - quadraticCurveTo through midpoints, so strokes are smooth curves rather
//     than a visible polyline;
//   - export trims to the ink bounding box. An untrimmed 800x300 canvas
//     stamped into a 180x55pt box renders the signature comically small.

import { useCallback, useEffect, useRef, useState } from "react";
import { Eraser } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

const STROKE_WIDTH = 2.4;
const TRIM_PADDING = 8;

export type SignatureResult =
  | { kind: "drawn"; dataUrl: string }
  | { kind: "typed"; name: string };

type SignaturePadProps = {
  defaultName?: string;
  onChange: (value: SignatureResult | null) => void;
  allowTyped?: boolean;
};

export function SignaturePad({
  defaultName = "",
  onChange,
  allowTyped = true,
}: SignaturePadProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const drawing = useRef(false);
  const last = useRef<{ x: number; y: number } | null>(null);
  // Previous midpoint: each segment runs midpoint-to-midpoint with the raw
  // point as the control. Drawing point-to-midpoint instead would skip the
  // second half of every segment and render the stroke as a dashed line.
  const lastMid = useRef<{ x: number; y: number } | null>(null);
  // Ink bounding box, tracked as we draw so trimming stays O(1).
  const bounds = useRef({ minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity });
  // Whether the backing store has been sized at least once.
  const sized = useRef(false);
  const [hasInk, setHasInk] = useState(false);
  const [typed, setTyped] = useState(defaultName);

  const setup = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    // Layout size, not getBoundingClientRect(): the pad is mounted while its
    // dialog is still animating in (zoom-in-95), and a rect measured mid-scale
    // gives a backing store smaller than the final box, which shifts the ink
    // away from the finger.
    const cssWidth = canvas.offsetWidth;
    const cssHeight = canvas.offsetHeight;
    // Hidden (inactive tab): nothing to measure, keep what is there.
    if (!cssWidth || !cssHeight) return false;
    const ratio = window.devicePixelRatio || 1;
    const width = Math.max(1, Math.round(cssWidth * ratio));
    const height = Math.max(1, Math.round(cssHeight * ratio));
    // Assigning width/height wipes the canvas, so only do it on a real change.
    if (sized.current && canvas.width === width && canvas.height === height) return false;
    canvas.width = width;
    canvas.height = height;
    sized.current = true;
    const ctx = canvas.getContext("2d");
    if (!ctx) return false;
    ctx.scale(ratio, ratio);
    ctx.lineWidth = STROKE_WIDTH;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.strokeStyle = "#111827";
    return true;
  }, []);

  useEffect(() => {
    setup();
    const canvas = canvasRef.current;
    if (!canvas) return;
    // Observes the canvas box rather than the window: it also fires when the
    // pad comes back from the hidden tab after the device was rotated.
    const observer = new ResizeObserver(() => {
      // A resize that really changes the box wipes the canvas; drop the ink
      // state with it so we never export a blank signature.
      if (!setup() || !Number.isFinite(bounds.current.minX)) return;
      bounds.current = { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity };
      setHasInk(false);
      onChange(null);
    });
    observer.observe(canvas);
    return () => observer.disconnect();
  }, [setup, onChange]);

  const point = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = event.currentTarget;
    const rect = canvas.getBoundingClientRect();
    // Drawing coordinates are layout pixels; the rect is in visual pixels and
    // differs while an ancestor is scaled.
    const scaleX = rect.width ? canvas.offsetWidth / rect.width : 1;
    const scaleY = rect.height ? canvas.offsetHeight / rect.height : 1;
    return {
      x: (event.clientX - rect.left) * scaleX,
      y: (event.clientY - rect.top) * scaleY,
    };
  };

  const track = (p: { x: number; y: number }) => {
    const b = bounds.current;
    b.minX = Math.min(b.minX, p.x);
    b.minY = Math.min(b.minY, p.y);
    b.maxX = Math.max(b.maxX, p.x);
    b.maxY = Math.max(b.maxY, p.y);
  };

  const onPointerDown = (event: React.PointerEvent<HTMLCanvasElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId);
    drawing.current = true;
    const p = point(event);
    last.current = p;
    lastMid.current = p;
    track(p);
    // A single tap must leave a mark, not nothing.
    const ctx = canvasRef.current?.getContext("2d");
    if (ctx) {
      ctx.beginPath();
      ctx.arc(p.x, p.y, STROKE_WIDTH / 2, 0, Math.PI * 2);
      ctx.fillStyle = "#111827";
      ctx.fill();
    }
    setHasInk(true);
  };

  const onPointerMove = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (!drawing.current) return;
    const ctx = canvasRef.current?.getContext("2d");
    const previous = last.current;
    if (!ctx || !previous) return;
    const p = point(event);
    track(p);
    // Quadratic from the previous midpoint to the current one, with the raw
    // sample as the control point: consecutive segments share an endpoint, so
    // the stroke is continuous and smooth.
    const mid = { x: (previous.x + p.x) / 2, y: (previous.y + p.y) / 2 };
    const from = lastMid.current ?? previous;
    ctx.beginPath();
    ctx.moveTo(from.x, from.y);
    ctx.quadraticCurveTo(previous.x, previous.y, mid.x, mid.y);
    ctx.stroke();
    lastMid.current = mid;
    last.current = p;
  };

  const finishStroke = () => {
    drawing.current = false;
    last.current = null;
    emit();
  };

  const emit = () => {
    const canvas = canvasRef.current;
    const b = bounds.current;
    if (!canvas || !Number.isFinite(b.minX)) {
      onChange(null);
      return;
    }
    const ratio = window.devicePixelRatio || 1;
    const left = Math.max(0, (b.minX - TRIM_PADDING) * ratio);
    const top = Math.max(0, (b.minY - TRIM_PADDING) * ratio);
    const right = Math.min(canvas.width, (b.maxX + TRIM_PADDING) * ratio);
    const bottom = Math.min(canvas.height, (b.maxY + TRIM_PADDING) * ratio);
    const width = Math.max(1, Math.round(right - left));
    const height = Math.max(1, Math.round(bottom - top));

    const trimmed = document.createElement("canvas");
    trimmed.width = width;
    trimmed.height = height;
    const ctx = trimmed.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(canvas, left, top, width, height, 0, 0, width, height);
    onChange({ kind: "drawn", dataUrl: trimmed.toDataURL("image/png") });
  };

  const clear = () => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (canvas && ctx) {
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.restore();
    }
    bounds.current = { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity };
    setHasInk(false);
    onChange(null);
  };

  const drawTab = (
    <div className="space-y-2">
      <div className="relative rounded-md border-2 border-dashed bg-muted/20">
        <canvas
          ref={canvasRef}
          // touch-action:none is what stops mobile from scrolling instead of drawing.
          className="h-44 w-full touch-none rounded-md"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={finishStroke}
          // Deliberately no onPointerLeave: pointer capture keeps delivering
          // moves past the edge, and ending the stroke there would break a
          // signature in half whenever someone overshoots the pad.
          onPointerCancel={finishStroke}
        />
        {!hasInk && (
          <span className="pointer-events-none absolute inset-0 flex items-center justify-center text-sm text-muted-foreground">
            Dibuja tu firma aquí
          </span>
        )}
      </div>
      <Button type="button" variant="ghost" size="sm" onClick={clear} disabled={!hasInk}>
        <Eraser className="size-4" /> Borrar
      </Button>
    </div>
  );

  if (!allowTyped) return drawTab;

  return (
    <Tabs
      defaultValue="draw"
      onValueChange={(value) => {
        if (value === "draw") emit();
        else onChange(typed.trim() ? { kind: "typed", name: typed.trim() } : null);
      }}
    >
      <TabsList className="grid w-full grid-cols-2">
        <TabsTrigger value="draw">Dibujar</TabsTrigger>
        <TabsTrigger value="type">Escribir</TabsTrigger>
      </TabsList>
      {/* Kept mounted: unmounting the canvas would lose the drawn signature
          (and its sizing) when the signer peeks at the other tab. */}
      <TabsContent value="draw" forceMount className="mt-3 data-[state=inactive]:hidden">
        {drawTab}
      </TabsContent>
      <TabsContent value="type" className="mt-3 space-y-2">
        <Label htmlFor="typed-signature">Nombre completo</Label>
        <Input
          id="typed-signature"
          value={typed}
          placeholder="Escribe tu nombre"
          onChange={(event) => {
            setTyped(event.target.value);
            const name = event.target.value.trim();
            onChange(name ? { kind: "typed", name } : null);
          }}
        />
        <p className="rounded-md border bg-muted/20 px-3 py-4 text-center text-2xl italic">
          {typed.trim() || "Tu firma"}
        </p>
      </TabsContent>
    </Tabs>
  );
}
