"use client";

// Phone input with a dial-code combobox as the leading InputGroup addon.
//
// The stored value is the single source of truth: the full phone string as
// kept in the backend ("+376 812 345" or legacy free text without prefix).
// The dial prefix is derived with findByDial on every render, so typing a
// full number with a prefix updates the detected flag on its own. Legacy
// values without a prefix are left untouched: the addon just shows the
// defaultCountry flag (or a neutral 🌐) until the user picks a dial code.

import { useRef, useState } from "react";
import { Check, ChevronsUpDown } from "lucide-react";
import { COUNTRIES, findByCode, findByDial, type Country } from "@/lib/countries";
import { Flag } from "@/components/app/flag";
import { Input } from "@/components/ui/input";
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@/components/ui/input-group";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { ScrollArea } from "@/components/ui/scroll-area";
import { cn } from "@/lib/utils";

const SEPARATOR = /[\s\-().]/;

/**
 * Split a stored phone value into its detected country and the remaining
 * local part. Walks the raw string so original spacing inside the local part
 * survives ("+1 809 555 12" → DO + "555 12").
 */
function splitByDial(value: string): { country: Country | null; rest: string } {
  const country = findByDial(value);
  if (!country) return { country: null, rest: value };

  let i = 0;
  while (i < value.length && SEPARATOR.test(value[i])) i++;
  if (value[i] === "+") i += 1;
  else if (value.startsWith("00", i)) i += 2;
  // Consume the dial digits, tolerating separators between them.
  for (const digit of country.dial.slice(1)) {
    while (i < value.length && SEPARATOR.test(value[i])) i++;
    if (value[i] === digit) i++;
  }
  // Trim joining separators but keep an opening paren: it belongs to the
  // local part ("+1 (555) 010" → "(555) 010"). A dangling ")" left over from
  // a prefix like "+1(809)" is dropped.
  return { country, rest: value.slice(i).replace(/^[\s\-.)]+/, "") };
}

export function PhoneInput({
  value,
  onChange,
  defaultCountry,
  placeholder = "Teléfono",
  id,
  className,
  disabled,
}: {
  /** Full stored phone string ("+376 812 345" or legacy free text). */
  value: string;
  /** Receives the full phone string on every edit. */
  onChange: (value: string) => void;
  /** ISO code whose flag is shown for values without a detectable prefix. */
  defaultCountry?: string;
  placeholder?: string;
  id?: string;
  className?: string;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  const { country, rest } = splitByDial(value);
  const fallback = defaultCountry ? findByCode(defaultCountry) : null;

  const needle = query.trim().toLowerCase();
  const filtered = needle
    ? COUNTRIES.filter(
        (c) =>
          c.name.toLowerCase().includes(needle) ||
          c.code.toLowerCase().includes(needle) ||
          c.dial.includes(needle),
      )
    : COUNTRIES;

  const selectDial = (next: Country) => {
    // Rewrite (or set) the prefix, keeping the local part as typed.
    const local = country ? rest : value.trim();
    onChange(local ? `${next.dial} ${local}` : next.dial);
    setOpen(false);
    setQuery("");
    inputRef.current?.focus();
  };

  const handleTextChange = (text: string) => {
    if (!country) {
      // Legacy / empty value: the input holds the whole string, so detection
      // kicks in as soon as the user types a "+" or "00" prefix.
      onChange(text);
      return;
    }
    const trimmed = text.trimStart();
    if (trimmed.startsWith("+") || trimmed.startsWith("00")) {
      // The user is retyping a full number: replace the whole value.
      onChange(text);
    } else {
      onChange(text ? `${country.dial} ${text}` : "");
    }
  };

  return (
    <InputGroup className={cn("h-9", className)}>
      <InputGroupAddon>
        <Popover
          open={open}
          onOpenChange={(next) => {
            if (disabled) return;
            setOpen(next);
            if (!next) setQuery("");
          }}
        >
          <PopoverTrigger asChild>
            <InputGroupButton
              role="combobox"
              aria-expanded={open}
              aria-label="Prefijo internacional"
              disabled={disabled}
              className="gap-1 font-normal"
            >
              {country ? (
                <>
                  <Flag code={country.code} />
                  <span className="text-xs text-muted-foreground">{country.dial}</span>
                </>
              ) : fallback ? (
                <Flag code={fallback.code} />
              ) : (
                <span role="img" aria-label="Internacional">
                  🌐
                </span>
              )}
              <ChevronsUpDown className="size-3 shrink-0 opacity-50" />
            </InputGroupButton>
          </PopoverTrigger>
          <PopoverContent align="start" className="w-64 gap-0 p-0">
            <div className="border-b p-2">
              <Input
                autoFocus
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Buscar país o prefijo…"
                className="h-8"
              />
            </div>
            <ScrollArea className="h-64">
              <div className="p-1">
                {filtered.length === 0 && (
                  <div className="px-2 py-6 text-center text-sm text-muted-foreground">
                    Sin coincidencias
                  </div>
                )}
                {filtered.map((c) => (
                  <button
                    key={c.code}
                    type="button"
                    onClick={() => selectDial(c)}
                    className={cn(
                      "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-muted",
                      country?.code === c.code && "bg-muted",
                    )}
                  >
                    <Check
                      className={cn(
                        "size-4 shrink-0",
                        country?.code === c.code ? "opacity-100" : "opacity-0",
                      )}
                    />
                    <Flag code={c.code} />
                    <span className="font-mono text-xs text-muted-foreground">{c.dial}</span>
                    <span className="truncate">{c.name}</span>
                  </button>
                ))}
              </div>
            </ScrollArea>
          </PopoverContent>
        </Popover>
      </InputGroupAddon>
      <InputGroupInput
        ref={inputRef}
        id={id}
        type="tel"
        value={country ? rest : value}
        onChange={(e) => handleTextChange(e.target.value)}
        placeholder={placeholder}
        disabled={disabled}
      />
    </InputGroup>
  );
}
