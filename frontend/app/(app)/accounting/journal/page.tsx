"use client";

// Libro diario: journal entries rendered as grouped blocks (header + lines
// mini-table with per-entry totals), plus a balanced manual-entry dialog.

import { useCallback, useState } from "react";
import { Info, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, post, ApiError, formatMoney, qs, type Paged } from "@/lib/api";
import { parseAmount } from "@/lib/amount";
import { useLoad } from "@/hooks/use-load";
import { isIsoDate, useFiltersChanged, useUrlFilters } from "@/lib/use-url-filters";
import {
  DateRangeFilter,
  FilterBar,
  SearchInput,
  SelectFilter,
} from "@/components/app/filter-bar";
import { EmptyState } from "@/components/app/empty-state";
import { LongText } from "@/components/app/long-text";
import { PageHeader } from "@/components/app/page-header";
import { Pagination } from "@/components/app/pagination";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useIsMobile } from "@/hooks/use-mobile";
import { cn } from "@/lib/utils";
import {
  AccountCombobox,
  Amount,
  formatDate,
  useAccounts,
  type Account,
} from "../shared";

// --- Types ---------------------------------------------------------------------

type JournalSource = "invoice" | "expense" | "reconciliation" | "manual";

type JournalLine = {
  account_code: string;
  account_name: string | null;
  debit: string;
  credit: string;
  description: string | null;
  contact_id: string | null;
};

type JournalEntry = {
  id: string;
  year: number;
  entry_number: number;
  entry_date: string;
  description: string;
  source: JournalSource;
  reverses_entry_id: string | null;
  lines: JournalLine[];
};

const SOURCE_OPTIONS = [
  { value: "invoice", label: "Facturas" },
  { value: "expense", label: "Compras" },
  { value: "reconciliation", label: "Conciliación" },
  { value: "manual", label: "Manual" },
];

const SOURCE_BADGE: Record<JournalSource, { label: string; className: string }> = {
  invoice: { label: "Factura", className: "border-blue-200 bg-blue-100 text-blue-700" },
  expense: { label: "Compra", className: "border-amber-200 bg-amber-100 text-amber-800" },
  reconciliation: {
    label: "Conciliación",
    className: "border-emerald-200 bg-emerald-100 text-emerald-700",
  },
  manual: { label: "Manual", className: "border-zinc-200 bg-zinc-100 text-zinc-700" },
};

const LIMIT = 20;

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = {
  date_from: isIsoDate,
  date_to: isIsoDate,
  source: SOURCE_OPTIONS.map((option) => option.value),
};

// --- Page ------------------------------------------------------------------------

export default function JournalPage() {
  const accounts = useAccounts();
  // Filters live in the URL; the pagination offset does not.
  const [filters, setFilters] = useUrlFilters(
    { q: "", date_from: "", date_to: "", source: "" },
    { allowed: FILTER_RULES },
  );
  const [offset, setOffset] = useState(0);
  // Any filter change, also from outside (back/forward, a link to this same
  // page), returns to the first page.
  useFiltersChanged(filters, () => setOffset(0));
  const [entries, setEntries] = useState<JournalEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [dialogOpen, setDialogOpen] = useState(false);

  const fetchEntries = useCallback(
    () =>
      api<Paged<JournalEntry>>(`/accounting/journal${qs({ ...filters, limit: LIMIT, offset })}`)
        .then((page) => {
          setEntries(page.items);
          setTotal(page.total);
        })
        .catch((err) => toast.error(err instanceof ApiError ? err.message : "Error cargando el diario")),
    [filters, offset],
  );
  const { loading, reload: load } = useLoad(fetchEntries);

  // Any filter change resets to the first page.
  const patchFilters = useCallback(
    (patch: Partial<typeof filters>) => {
      setFilters(patch);
      setOffset(0);
    },
    [setFilters],
  );
  const onSearch = useCallback((q: string) => patchFilters({ q }), [patchFilters]);

  return (
    <div>
      <PageHeader
        title="Libro diario"
        description="Asientos contables ordenados por fecha"
        actions={
          <Button onClick={() => setDialogOpen(true)}>
            <Plus className="size-4" />
            Nuevo asiento
          </Button>
        }
      />

      <FilterBar>
        <DateRangeFilter
          from={filters.date_from}
          to={filters.date_to}
          onChange={(date_from, date_to) => patchFilters({ date_from, date_to })}
        />
        <SelectFilter
          value={filters.source}
          onChange={(source) => patchFilters({ source })}
          options={SOURCE_OPTIONS}
          placeholder="Origen"
          allLabel="Todos"
        />
        <SearchInput value={filters.q} onChange={onSearch} placeholder="Buscar descripción…" />
      </FilterBar>

      {loading && (
        <div className="space-y-3">
          {Array.from({ length: 3 }).map((_, i) => (
            <div key={i} className="rounded-lg border bg-card p-3">
              <Skeleton className="h-4 w-72" />
              <Skeleton className="mt-3 h-4 w-full" />
              <Skeleton className="mt-2 h-4 w-full" />
            </div>
          ))}
        </div>
      )}

      {!loading && entries.length === 0 && (
        <EmptyState
          title="Sin asientos"
          description="No hay asientos contables para los filtros seleccionados."
          action={<Button onClick={() => setDialogOpen(true)}>Nuevo asiento</Button>}
        />
      )}

      {!loading && (
        <TooltipProvider delayDuration={150}>
          <div className="space-y-3">
            {entries.map((entry) => (
              <EntryBlock key={entry.id} entry={entry} />
            ))}
          </div>
        </TooltipProvider>
      )}

      <Pagination total={total} limit={LIMIT} offset={offset} onChange={setOffset} />

      <NewEntryDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        accounts={accounts.filter((a) => a.is_active)}
        onCreated={load}
      />
    </div>
  );
}

// --- Entry block -------------------------------------------------------------------

/**
 * Account cell of a journal line. The concept column only shows from xl: below
 * it the line's concept moves into an info tooltip here on desktop, and onto a
 * second line on phones, where hover tooltips are not available.
 */
function LineAccount({ line }: { line: JournalLine }) {
  return (
    <>
      <div className="flex items-center gap-1.5">
        <span className="font-mono text-xs">{line.account_code}</span>
        {line.account_name && (
          <LongText text={line.account_name} className="max-w-28 lg:max-w-80 2xl:max-w-96" />
        )}
        {line.description && (
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                aria-label="Más información"
                className="hidden shrink-0 rounded-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:inline-flex xl:hidden"
              >
                <Info className="size-3.5" />
              </button>
            </TooltipTrigger>
            <TooltipContent side="right" className="max-w-sm">
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
                <dt className="opacity-70">Concepto</dt>
                <dd className="min-w-0 break-words">{line.description}</dd>
              </dl>
            </TooltipContent>
          </Tooltip>
        )}
      </div>
      {line.description && (
        <span className="mt-0.5 line-clamp-3 text-xs whitespace-normal text-muted-foreground md:hidden">
          {line.description}
        </span>
      )}
    </>
  );
}

function EntryBlock({ entry }: { entry: JournalEntry }) {
  const totalDebit = entry.lines.reduce((sum, line) => sum + Number(line.debit), 0);
  const totalCredit = entry.lines.reduce((sum, line) => sum + Number(line.credit), 0);
  const source = SOURCE_BADGE[entry.source];

  return (
    <div className="overflow-hidden rounded-lg border bg-card">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b bg-muted/50 px-3 py-2 text-sm">
        <span className="font-semibold">
          Asiento {entry.entry_number}/{entry.year}
        </span>
        <span className="text-muted-foreground">·</span>
        <span className="tabular-nums">{formatDate(entry.entry_date)}</span>
        <span className="text-muted-foreground">·</span>
        <span className="min-w-0 truncate text-muted-foreground">{entry.description}</span>
        <Badge variant="outline" className={cn("ml-auto", source.className)}>
          {source.label}
        </Badge>
      </div>
      <Table className="text-sm">
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead className="h-8 text-xs font-medium text-muted-foreground">Cuenta</TableHead>
            <TableHead className="hidden h-8 text-xs font-medium text-muted-foreground xl:table-cell">
              Concepto
            </TableHead>
            <TableHead className="h-8 w-32 text-right text-xs font-medium text-muted-foreground">
              Debe
            </TableHead>
            <TableHead className="h-8 w-32 text-right text-xs font-medium text-muted-foreground">
              Haber
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {entry.lines.map((line, i) => (
            <TableRow key={i} className="hover:bg-transparent">
              <TableCell className="py-1.5">
                <LineAccount line={line} />
              </TableCell>
              <TableCell className="hidden py-1.5 text-muted-foreground xl:table-cell">
                {line.description ? (
                  <LongText text={line.description} className="max-w-72 2xl:max-w-md" />
                ) : (
                  "—"
                )}
              </TableCell>
              <TableCell className="py-1.5 text-right">
                <Amount value={line.debit} />
              </TableCell>
              <TableCell className="py-1.5 text-right">
                <Amount value={line.credit} />
              </TableCell>
            </TableRow>
          ))}
          <TableRow className="bg-muted/30 font-medium hover:bg-muted/30">
            {/* Two cells instead of colSpan: a span over the hidden concept
                column would swallow the debit column below xl. */}
            <TableCell className="py-1.5">Total</TableCell>
            <TableCell className="hidden py-1.5 xl:table-cell" />
            <TableCell className="py-1.5 text-right tabular-nums">
              {formatMoney(totalDebit)}
            </TableCell>
            <TableCell className="py-1.5 text-right tabular-nums">
              {formatMoney(totalCredit)}
            </TableCell>
          </TableRow>
        </TableBody>
      </Table>
    </div>
  );
}

// --- New manual entry dialog ---------------------------------------------------------

type DraftLine = { account_code: string; debit: string; credit: string };

const EMPTY_LINE: DraftLine = { account_code: "", debit: "", credit: "" };

/**
 * Parse a user-typed amount into integer cents (0 when empty/invalid). Goes
 * through parseAmount so "12,50" and "1.234,56" read as typed.
 */
function toCents(value: string): number {
  const amount = parseAmount(value);
  if (amount === null) return 0;
  const cents = Number(amount.replace(".", ""));
  return Number.isFinite(cents) && cents > 0 ? cents : 0;
}

/** True when something is typed that is not a positive amount. */
function isBadAmount(value: string): boolean {
  if (value.trim() === "") return false;
  const amount = parseAmount(value);
  return amount === null || amount.startsWith("-");
}

function NewEntryDialog({
  open,
  onOpenChange,
  accounts,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  accounts: Account[];
  onCreated: () => void;
}) {
  const today = new Date().toISOString().slice(0, 10);
  const [entryDate, setEntryDate] = useState(today);
  const [description, setDescription] = useState("");
  const [lines, setLines] = useState<DraftLine[]>([{ ...EMPTY_LINE }, { ...EMPTY_LINE }]);
  const [saving, setSaving] = useState(false);

  const totalDebit = lines.reduce((sum, line) => sum + toCents(line.debit), 0);
  const totalCredit = lines.reduce((sum, line) => sum + toCents(line.credit), 0);
  const balanced = totalDebit === totalCredit && totalDebit > 0;
  const difference = (totalDebit - totalCredit) / 100;
  const complete =
    entryDate !== "" &&
    description.trim() !== "" &&
    lines.every((l) => l.account_code && !isBadAmount(l.debit) && !isBadAmount(l.credit));
  // Below sm the "Debe / Haber" header row is hidden: name the boxes there.
  const isMobile = useIsMobile();
  const canSubmit = balanced && complete && !saving;

  function patchLine(index: number, patch: Partial<DraftLine>) {
    setLines((prev) => prev.map((line, i) => (i === index ? { ...line, ...patch } : line)));
  }

  function reset() {
    setEntryDate(today);
    setDescription("");
    setLines([{ ...EMPTY_LINE }, { ...EMPTY_LINE }]);
  }

  async function submit() {
    setSaving(true);
    try {
      await post("/accounting/journal", {
        entry_date: entryDate,
        description: description.trim(),
        lines: lines.map((line) => ({
          account_code: line.account_code,
          debit: parseAmount(line.debit) ?? "0",
          credit: parseAmount(line.credit) ?? "0",
        })),
      });
      toast.success("Asiento creado");
      reset();
      onOpenChange(false);
      onCreated();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error creando el asiento");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle>Nuevo asiento manual</DialogTitle>
        </DialogHeader>
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-[200px_1fr]">
            <div className="space-y-1">
              <Label>Fecha *</Label>
              <Input type="date" value={entryDate} onChange={(e) => setEntryDate(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>Descripción *</Label>
              <Input
                placeholder="Concepto del asiento"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </div>
          </div>

          <div className="space-y-2">
            <div className="hidden grid-cols-12 gap-2 text-xs font-medium text-muted-foreground sm:grid">
              <span className="col-span-5">Cuenta</span>
              <span className="col-span-3 text-right">Debe</span>
              <span className="col-span-3 text-right">Haber</span>
              <span className="col-span-1" />
            </div>
            {lines.map((line, i) => (
              <div key={i} className="grid grid-cols-1 gap-2 sm:grid-cols-12 sm:items-center">
                <AccountCombobox
                  accounts={accounts}
                  value={line.account_code}
                  onChange={(code) => patchLine(i, { account_code: code })}
                  placeholder="Cuenta…"
                  className="w-full sm:col-span-5"
                />
                <div className="flex items-center gap-2 sm:contents">
                  <Input
                    inputMode="decimal"
                    aria-label="Debe"
                    aria-invalid={isBadAmount(line.debit) || undefined}
                    placeholder={isMobile ? "Debe" : "0,00"}
                    value={line.debit}
                    onChange={(e) => patchLine(i, { debit: e.target.value })}
                    className="flex-1 text-right tabular-nums sm:col-span-3"
                  />
                  <Input
                    inputMode="decimal"
                    aria-label="Haber"
                    aria-invalid={isBadAmount(line.credit) || undefined}
                    placeholder={isMobile ? "Haber" : "0,00"}
                    value={line.credit}
                    onChange={(e) => patchLine(i, { credit: e.target.value })}
                    className="flex-1 text-right tabular-nums sm:col-span-3"
                  />
                  <div className="shrink-0 text-right sm:col-span-1">
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label="Eliminar línea"
                      disabled={lines.length <= 2}
                      onClick={() => setLines((prev) => prev.filter((_, j) => j !== i))}
                    >
                      <Trash2 className="size-4" />
                    </Button>
                  </div>
                </div>
              </div>
            ))}
            <Button
              variant="outline"
              size="sm"
              onClick={() => setLines((prev) => [...prev, { ...EMPTY_LINE }])}
            >
              <Plus className="size-4" />
              Añadir línea
            </Button>
          </div>

          <div className="flex items-center justify-between rounded-md border bg-muted/30 px-3 py-2 text-sm">
            <span className={cn("font-medium", balanced ? "text-emerald-700" : "text-amber-700")}>
              {balanced
                ? "Asiento cuadrado"
                : totalDebit === 0 && totalCredit === 0
                  ? "Introduce importes"
                  : `Descuadre: ${formatMoney(difference)}`}
            </span>
            <span className="tabular-nums text-muted-foreground">
              Debe {formatMoney(totalDebit / 100)} · Haber {formatMoney(totalCredit / 100)}
            </span>
          </div>

          <Button className="w-full" onClick={submit} disabled={!canSubmit}>
            {saving ? "Guardando…" : "Crear asiento"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
