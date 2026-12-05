"use client";

// Pagination footer: "X–Y de Z" plus previous/next controls.

import { useRef } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";

type PaginationProps = {
  total: number;
  limit: number;
  offset: number;
  onChange: (offset: number) => void;
};

export function Pagination({ total, limit, offset, onChange }: PaginationProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  if (total <= 0) return null;
  const from = offset + 1;
  const to = Math.min(offset + limit, total);

  function go(next: number) {
    onChange(next);
    // Phones: the buttons sit at the end of a long list of cards, so the new
    // page would open at its end. Bring the start of the list back into view.
    // Desktop stays put on purpose, so "Siguiente" can be clicked repeatedly.
    if (!window.matchMedia("(max-width: 767.98px)").matches) return;
    const list = rootRef.current?.parentElement;
    if (list && list.getBoundingClientRect().top < 0) {
      list.scrollIntoView({ block: "start" });
    }
  }

  return (
    <div
      ref={rootRef}
      className="mt-3 flex items-center justify-between text-sm text-muted-foreground"
    >
      <span>
        {from}–{to} de {total}
      </span>
      <div className="flex items-center gap-1 max-md:gap-2">
        <Button
          variant="outline"
          size="sm"
          className="h-8 max-md:h-10"
          disabled={offset <= 0}
          onClick={() => go(Math.max(0, offset - limit))}
        >
          <ChevronLeft className="size-4" />
          Anterior
        </Button>
        <Button
          variant="outline"
          size="sm"
          className="h-8 max-md:h-10"
          disabled={offset + limit >= total}
          onClick={() => go(offset + limit)}
        >
          Siguiente
          <ChevronRight className="size-4" />
        </Button>
      </div>
    </div>
  );
}
