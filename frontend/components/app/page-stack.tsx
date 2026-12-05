"use client";

// Vertical stack of rasterized PDF pages with an absolutely-positioned overlay
// per page. Shared by the field editor and the public signing page so both
// render identical geometry — if they diverged, a signature would land
// somewhere the placer never saw.
//
// The whole design rests on one trick: field coordinates are normalized 0..1
// with a top-left origin, which IS a CSS percentage. Nothing converts
// anything. `aspect-ratio` sizes each page from its PDF point dimensions, so
// zoom and responsive layout come free and cannot drift from the backend's
// idea of where a field sits.

import type { ReactNode } from "react";

export type PageSize = { width: number; height: number };

type PageStackProps = {
  pageSizes: PageSize[];
  /** Rasterized page URL. `width` is the pixel width to request. */
  srcFor: (page: number, width: number) => string;
  /** Overlay content for a page (absolutely positioned boxes). */
  overlay?: (page: number) => ReactNode;
  /** Click anywhere on a page, reported in normalized coordinates. */
  onPageClick?: (page: number, x: number, y: number) => void;
  /** 1 = fit container. Applied as a width percentage, so boxes scale with it. */
  zoom?: number;
  rasterWidth?: number;
  className?: string;
};

/** Normalized (0..1) position of a pointer event inside a page element. */
export function normalizedPoint(
  element: HTMLElement,
  clientX: number,
  clientY: number,
): { x: number; y: number } {
  const rect = element.getBoundingClientRect();
  return {
    x: rect.width ? (clientX - rect.left) / rect.width : 0,
    y: rect.height ? (clientY - rect.top) / rect.height : 0,
  };
}

export const clamp01 = (value: number) => Math.min(1, Math.max(0, value));

/** Percentage style for a normalized box — the identity mapping. */
export function boxStyle(x: number, y: number, w: number, h: number) {
  return {
    left: `${x * 100}%`,
    top: `${y * 100}%`,
    width: `${w * 100}%`,
    height: `${h * 100}%`,
  };
}

export function PageStack({
  pageSizes,
  srcFor,
  overlay,
  onPageClick,
  zoom = 1,
  rasterWidth = 1400,
  className,
}: PageStackProps) {
  return (
    <div className={className}>
      <div className="mx-auto space-y-4" style={{ width: `${zoom * 100}%` }}>
        {pageSizes.map((size, page) => (
          <div
            key={page}
            data-page={page}
            className="relative w-full overflow-hidden rounded-md border bg-white shadow-sm"
            style={{ aspectRatio: `${size.width} / ${size.height}` }}
            onClick={
              onPageClick
                ? (event) => {
                    const point = normalizedPoint(
                      event.currentTarget,
                      event.clientX,
                      event.clientY,
                    );
                    onPageClick(page, point.x, point.y);
                  }
                : undefined
            }
          >
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={srcFor(page, rasterWidth)}
              alt={`Página ${page + 1}`}
              draggable={false}
              // Lazy so a 40-page contract doesn't fire 40 requests at once.
              loading={page < 2 ? "eager" : "lazy"}
              className="block w-full select-none"
            />
            {overlay?.(page)}
            <span className="pointer-events-none absolute bottom-1 right-2 rounded bg-black/50 px-1.5 py-0.5 text-[10px] text-white">
              {page + 1} / {pageSizes.length}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
