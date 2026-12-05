"use client";

// Global omni-search palette (⌘K / Ctrl+K) over the active organization.
//
// Opens via a global keydown listener OR programmatically from anywhere in the
// app shell through the module-level openCommandPalette() helper (used by the
// sidebar "Buscar…" button). As the user types it debounces (250ms) a request
// to GET /api/search?q= — starting at 2 characters — and renders the backend's
// pre-grouped results. Selecting a hit routes to its href and closes.
//
// cmdk's own client-side filtering is disabled (shouldFilter={false}): the
// server already decided what matches, so every returned item must render.

import { useEffect, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import {
  FileCheck,
  FileMinus,
  FileText,
  Landmark,
  Package,
  Receipt,
  User,
  type LucideIcon,
} from "lucide-react";
import { api, qs } from "@/lib/api";
import { Money } from "@/components/app/money";
import { Spinner } from "@/components/ui/spinner";
import {
  Command,
  CommandDialog,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";

// ---- Backend shapes (mirror app/modules/search/router.py) ------------------

type SearchItem = {
  type: string;
  id: string;
  title: string;
  subtitle?: string | null;
  amount?: string | null;
  date?: string | null; // ISO "YYYY-MM-DD"
  href: string;
};
type SearchGroup = { type: string; label: string; items: SearchItem[] };
type SearchResults = { query: string; groups: SearchGroup[] };

// ---- Open-from-anywhere event bus ------------------------------------------

const OPEN_EVENT = "cubebooks:open-command-palette";

/** Open the command palette from anywhere in the app shell (e.g. the sidebar
 *  "Buscar…" button) without threading state through React context. */
export function openCommandPalette() {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(OPEN_EVENT));
  }
}

// ---- Config ----------------------------------------------------------------

const MIN_CHARS = 2;
const DEBOUNCE_MS = 250;

// Per entity-type icon; keys match the `type` field the backend emits.
const ICONS: Record<string, LucideIcon> = {
  invoice: FileText,
  quote: FileCheck,
  credit_note: FileMinus,
  expense: Receipt,
  contact: User,
  service: Package,
  transaction: Landmark,
};

/** Format an ISO date without a timezone shift (parse as local Y/M/D). */
function formatDate(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  if (!y || !m || !d) return iso;
  return new Intl.DateTimeFormat("es-ES", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(new Date(y, m - 1, d));
}

export function CommandPalette() {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchResults | null>(null);

  // Global ⌘K / Ctrl+K toggle.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Programmatic open (sidebar button et al.).
  useEffect(() => {
    const onOpen = () => setOpen(true);
    window.addEventListener(OPEN_EVENT, onOpen);
    return () => window.removeEventListener(OPEN_EVENT, onOpen);
  }, []);

  // Debounced, abortable search. All state writes live inside the timeout so
  // none run synchronously in the effect body; a fresh keystroke clears the
  // pending timer and aborts the in-flight request, so only the latest query
  // ever lands in state.
  useEffect(() => {
    const term = query.trim();
    const controller = new AbortController();
    const handle = setTimeout(() => {
      if (term.length < MIN_CHARS) {
        setResults(null);
        return;
      }
      api<SearchResults>(`/search${qs({ q: term })}`, { signal: controller.signal })
        .then((data) => setResults(data))
        .catch(() => {
          if (controller.signal.aborted) return; // superseded — keep last state
          setResults({ query: term, groups: [] });
        });
    }, DEBOUNCE_MS);
    return () => {
      clearTimeout(handle);
      controller.abort();
    };
  }, [query]);

  function handleOpenChange(next: boolean) {
    setOpen(next);
    if (!next) {
      // Reset so a reopen starts clean rather than flashing stale results.
      setQuery("");
      setResults(null);
    }
  }

  function handleSelect(href: string) {
    setOpen(false);
    router.push(href);
  }

  const term = query.trim();
  let body: ReactNode;
  if (term.length < MIN_CHARS) {
    body = (
      <div className="px-3 py-10 text-center text-sm text-muted-foreground">
        Escribe para buscar facturas, contactos, compras…
      </div>
    );
  } else if (results && results.groups.length > 0) {
    // Keep showing results while a follow-up query loads to avoid flicker.
    body = results.groups.map((group) => (
      <CommandGroup key={group.type} heading={group.label}>
        {group.items.map((item) => {
          const Icon = ICONS[item.type] ?? FileText;
          const hasMeta = Boolean(item.amount || item.date);
          return (
            <CommandItem
              key={item.id}
              value={item.id}
              onSelect={() => handleSelect(item.href)}
              className="gap-3"
            >
              <Icon className="size-4 shrink-0 text-muted-foreground" />
              <div className="flex min-w-0 flex-1 flex-col">
                <span className="truncate">{item.title}</span>
                {item.subtitle ? (
                  <span className="truncate text-xs text-muted-foreground">
                    {item.subtitle}
                  </span>
                ) : null}
              </div>
              {hasMeta ? (
                // data-slot="command-shortcut" suppresses CommandItem's
                // trailing check icon so our meta owns the right edge.
                <div
                  data-slot="command-shortcut"
                  className="ml-auto flex shrink-0 flex-col items-end pl-2 text-right"
                >
                  {item.amount ? (
                    <Money value={item.amount} className="text-sm" />
                  ) : null}
                  {item.date ? (
                    <span className="text-xs text-muted-foreground">
                      {formatDate(item.date)}
                    </span>
                  ) : null}
                </div>
              ) : null}
            </CommandItem>
          );
        })}
      </CommandGroup>
    ));
  } else if (results) {
    // Definitive empty response (results present, zero groups).
    body = (
      <div className="px-3 py-10 text-center text-sm text-muted-foreground">
        No se encontró nada para{" "}
        <span className="text-foreground">“{term}”</span>.
      </div>
    );
  } else {
    // No response yet for the current term — debouncing or in flight.
    body = (
      <div className="flex items-center justify-center gap-2 px-3 py-10 text-sm text-muted-foreground">
        <Spinner className="size-4" />
        Buscando…
      </div>
    );
  }

  return (
    <CommandDialog
      open={open}
      onOpenChange={handleOpenChange}
      title="Buscar"
      description="Busca facturas, presupuestos, compras, contactos, servicios y movimientos"
    >
      <Command shouldFilter={false}>
        <CommandInput
          value={query}
          onValueChange={setQuery}
          placeholder="Buscar facturas, contactos, compras…"
        />
        <CommandList>{body}</CommandList>
      </Command>
    </CommandDialog>
  );
}
