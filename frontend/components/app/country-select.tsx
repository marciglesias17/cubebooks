"use client";

// Searchable country combobox (Popover + Input + ScrollArea, same pattern as
// AccountCombobox in app/(app)/accounting/shared.tsx). Value is the ISO code.

import { useState } from "react";
import { Check, ChevronsUpDown, X } from "lucide-react";
import { COUNTRIES, findByCode } from "@/lib/countries";
import { Flag } from "@/components/app/flag";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { ScrollArea } from "@/components/ui/scroll-area";
import { cn } from "@/lib/utils";

export function CountrySelect({
  value,
  onChange,
  placeholder = "Selecciona país",
  id,
  className,
}: {
  /** Selected ISO-3166 alpha-2 code ("" for none). */
  value: string;
  /** Receives the picked ISO code, or "" when cleared. */
  onChange: (code: string) => void;
  placeholder?: string;
  id?: string;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");

  const selected = value ? findByCode(value) : null;
  const needle = query.trim().toLowerCase();
  const filtered = needle
    ? COUNTRIES.filter(
        (country) =>
          country.name.toLowerCase().includes(needle) ||
          country.code.toLowerCase().includes(needle),
      )
    : COUNTRIES;

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) setQuery("");
      }}
    >
      <PopoverTrigger asChild>
        <Button
          id={id}
          variant="outline"
          role="combobox"
          aria-expanded={open}
          className={cn("h-9 w-full justify-between bg-card font-normal", className)}
        >
          {selected ? (
            <span className="flex min-w-0 items-center gap-2">
              <Flag code={selected.code} />
              <span className="truncate">{selected.name}</span>
            </span>
          ) : (
            <span className="text-muted-foreground">{placeholder}</span>
          )}
          <ChevronsUpDown className="size-4 shrink-0 opacity-50" />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72 gap-0 p-0">
        <div className="border-b p-2">
          <Input
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Buscar país…"
            className="h-8"
          />
        </div>
        <ScrollArea className="h-64">
          <div className="p-1">
            {selected && (
              <button
                type="button"
                onClick={() => {
                  onChange("");
                  setOpen(false);
                  setQuery("");
                }}
                className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm text-muted-foreground hover:bg-muted"
              >
                <X className="size-4 shrink-0" />
                Quitar selección
              </button>
            )}
            {filtered.length === 0 && (
              <div className="px-2 py-6 text-center text-sm text-muted-foreground">
                Sin coincidencias
              </div>
            )}
            {filtered.map((country) => (
              <button
                key={country.code}
                type="button"
                onClick={() => {
                  onChange(country.code);
                  setOpen(false);
                  setQuery("");
                }}
                className={cn(
                  "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-muted",
                  value === country.code && "bg-muted",
                )}
              >
                <Check
                  className={cn(
                    "size-4 shrink-0",
                    value === country.code ? "opacity-100" : "opacity-0",
                  )}
                />
                <Flag code={country.code} />
                <span className="truncate">{country.name}</span>
              </button>
            ))}
          </div>
        </ScrollArea>
      </PopoverContent>
    </Popover>
  );
}
