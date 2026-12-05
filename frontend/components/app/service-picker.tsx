"use client";

// Searchable service combobox for document line "concept" fields. The input
// doubles as free text: typing reports plain text through onFreeText, while
// picking a suggestion from the catalog returns the full Service object.
// Follows the Popover + Input + ScrollArea pattern of AccountCombobox.

import { useEffect, useState } from "react";
import { api, formatMoney, qs } from "@/lib/api";
import { Input } from "@/components/ui/input";
import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import { ScrollArea } from "@/components/ui/scroll-area";
import { cn } from "@/lib/utils";

export type Service = {
  id: string;
  code: string | null;
  name: string;
  description: string | null;
  unit_price: string;
  tax_id: string | null;
  category_id: string | null;
  active: boolean;
};

const SEARCH_DELAY = 200;

export function ServicePicker({
  value,
  onPick,
  onFreeText,
  placeholder = "Concepto o servicio del catálogo…",
  className,
  ariaLabel = "Concepto",
}: {
  /** Current free text (e.g. the line description). */
  value: string;
  /** A catalog service was chosen from the list. */
  onPick: (service: Service) => void;
  /** The user typed plain text (no service picked). */
  onFreeText: (text: string) => void;
  placeholder?: string;
  className?: string;
  ariaLabel?: string;
}) {
  const [open, setOpen] = useState(false);
  // null = request in flight (or not fired yet) for the current text.
  const [results, setResults] = useState<Service[] | null>(null);
  const [highlight, setHighlight] = useState(-1);

  // Debounced server-side search by name/code while the list is open.
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      api<Service[]>(`/services${qs({ active: true, q: value.trim() })}`)
        .then((rows) => {
          if (cancelled) return;
          setResults(rows);
          setHighlight(-1);
        })
        .catch(console.error);
    }, SEARCH_DELAY);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [open, value]);

  function pick(service: Service) {
    onPick(service);
    setOpen(false);
    setHighlight(-1);
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (!open) {
        setOpen(true);
        return;
      }
      setHighlight((h) => Math.min(h + 1, (results?.length ?? 0) - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setHighlight((h) => Math.max(h - 1, -1));
    } else if (e.key === "Enter" && open) {
      e.preventDefault();
      const highlighted = highlight >= 0 ? results?.[highlight] : undefined;
      // No highlighted suggestion: keep the typed text as a free-text line.
      if (highlighted) pick(highlighted);
      else setOpen(false);
    } else if (e.key === "Tab") {
      setOpen(false);
    }
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverAnchor asChild>
        <Input
          role="combobox"
          aria-expanded={open}
          aria-label={ariaLabel}
          value={value}
          placeholder={placeholder}
          className={className}
          onChange={(e) => {
            onFreeText(e.target.value);
            if (!open) setOpen(true);
          }}
          // Only auto-open on focus while empty; on filled lines the list
          // would rarely match the full description and just adds noise.
          onFocus={() => {
            if (!value.trim()) setOpen(true);
          }}
          onKeyDown={handleKeyDown}
        />
      </PopoverAnchor>
      <PopoverContent
        align="start"
        className="w-80 gap-0 p-0"
        // Keep the caret in the input so the user can keep typing.
        onOpenAutoFocus={(e) => e.preventDefault()}
      >
        <ScrollArea className="max-h-64">
          <div className="p-1">
            {results === null && (
              <div className="px-2 py-4 text-center text-sm text-muted-foreground">
                Buscando…
              </div>
            )}
            {results !== null && results.length === 0 && (
              <div className="px-2 py-4 text-center text-sm text-muted-foreground">
                Sin coincidencias en el catálogo
              </div>
            )}
            {(results ?? []).map((service, i) => (
              <button
                key={service.id}
                type="button"
                onClick={() => pick(service)}
                onMouseEnter={() => setHighlight(i)}
                className={cn(
                  "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm",
                  highlight === i && "bg-muted",
                )}
              >
                {service.code && (
                  <span className="shrink-0 font-mono text-xs text-muted-foreground">
                    {service.code}
                  </span>
                )}
                <span className="truncate">{service.name}</span>
                <span className="ml-auto shrink-0 text-xs text-muted-foreground tabular-nums">
                  {formatMoney(service.unit_price)}
                </span>
              </button>
            ))}
          </div>
        </ScrollArea>
        <div className="border-t px-3 py-1.5 text-[11px] text-muted-foreground">
          Escribe libremente para una línea sin servicio
        </div>
      </PopoverContent>
    </Popover>
  );
}
