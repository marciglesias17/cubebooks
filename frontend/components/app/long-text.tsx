"use client";

// Free text that can run long inside a DataTable cell (descriptions, concepts,
// names). Table cells are `whitespace-nowrap` and an auto-layout table ignores a
// max-width set on the <td>, so the cap has to live on a block inside it: that
// is what clamps the column's min-content width. In the desktop table it is one
// clipped line and, when it is actually clipped, hovering shows the full text in
// a tooltip; on the mobile card it wraps, up to `mobileLines` lines.
//
// Touch screens have no hover, so there a tap on a clipped text unfolds it in
// place and a second tap folds it back (both layouts). Text inside a link is
// left alone: the tap belongs to the link.

import { useRef, useState, type MouseEvent } from "react";
import { cn } from "@/lib/utils";
import {
  Tooltip, TooltipContent, TooltipProvider, TooltipTrigger,
} from "@/components/ui/tooltip";
import { NO_HOVER } from "@/hooks/use-media-query";

// Literal class names (not interpolated) so Tailwind's scanner emits them.
const MOBILE_CLAMP = {
  1: "line-clamp-1",
  2: "line-clamp-2",
  3: "line-clamp-3",
} as const;

export function LongText({
  text,
  className = "max-w-48 xl:max-w-72",
  mobileLines = 2,
}: {
  text: string;
  /** Width cap of the desktop line, e.g. "max-w-40 2xl:max-w-72". */
  className?: string;
  /** Lines the mobile card shows before clipping. */
  mobileLines?: keyof typeof MOBILE_CLAMP;
}) {
  const line = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);

  // Tap to unfold/fold on touch screens. Does nothing with a mouse, inside a
  // link, or when the text fits (so the tap still reaches the row).
  function toggle(event: MouseEvent<HTMLSpanElement>) {
    if (!window.matchMedia(NO_HOVER).matches) return;
    const el = event.currentTarget;
    if (el.closest("a")) return;
    const clipped = el.scrollWidth > el.clientWidth || el.scrollHeight > el.clientHeight;
    if (!expanded && !clipped) return;
    event.stopPropagation();
    setExpanded(!expanded);
  }

  return (
    <>
      {/* Own provider: LongText is also used outside DataTable. */}
      <TooltipProvider delayDuration={150}>
        <Tooltip
          open={open}
          // Only when the line is clipped; a text that fits needs no tooltip.
          onOpenChange={(next) => {
            const el = line.current;
            setOpen(next && el !== null && el.scrollWidth > el.clientWidth);
          }}
        >
          <TooltipTrigger asChild>
            {/* data-long-text: the DataTable info tooltip lifts the cap on it. */}
            <span
              ref={line}
              data-long-text=""
              onClick={toggle}
              className={cn(
                "hidden md:block",
                expanded ? "break-words whitespace-normal" : "truncate",
                className,
              )}
            >
              {text}
            </span>
          </TooltipTrigger>
          <TooltipContent side="top" align="start" className="max-w-md break-words whitespace-normal">
            {text}
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
      <span
        onClick={toggle}
        className={cn(
          "text-left whitespace-normal md:hidden",
          !expanded && MOBILE_CLAMP[mobileLines],
        )}
      >
        {text}
      </span>
    </>
  );
}
