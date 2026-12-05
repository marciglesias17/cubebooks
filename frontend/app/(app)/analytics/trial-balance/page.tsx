"use client";

// Sumas y saldos (trial balance) for a date range: per-account debit/credit
// sums and net balances, with a totals footer asserting debe == haber.

import { useEffect, useState } from "react";
import { Info } from "lucide-react";
import { api, formatMoney, qs } from "@/lib/api";
import { isIsoDate, useUrlFilters } from "@/lib/use-url-filters";
import { Badge } from "@/components/ui/badge";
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
import { DateRangeFilter, FilterBar } from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { PageHeader } from "@/components/app/page-header";
import { cn } from "@/lib/utils";

type TrialRow = {
  code: string;
  name: string | null;
  debit_sum: string;
  credit_sum: string;
  debit_balance: string;
  credit_balance: string;
};

type TrialTotals = {
  debit_sum: string;
  credit_sum: string;
  debit_balance: string;
  credit_balance: string;
};

type TrialBalance = {
  date_from: string | null;
  date_to: string | null;
  rows: TrialRow[];
  totals: TrialTotals;
};

const AMOUNT_KEYS = ["debit_sum", "credit_sum", "debit_balance", "credit_balance"] as const;
type AmountKey = (typeof AMOUNT_KEYS)[number];

const HEADERS: { key: AmountKey; label: string }[] = [
  { key: "debit_sum", label: "Sumas debe" },
  { key: "credit_sum", label: "Sumas haber" },
  { key: "debit_balance", label: "Saldo deudor" },
  { key: "credit_balance", label: "Saldo acreedor" },
];

/** Whole cents, to compare Decimal strings without float noise. */
const cents = (value: string) => Math.round(Number(value) * 100);

// Narrow desktops (md to lg) cannot fit six columns, so the debit/credit sums
// step aside and show in an info tooltip next to the account name; the net
// balances always stay. Phones keep the sideways scroll with every column, as
// they have no hover to open the tooltip.
const SUM_KEYS = new Set<AmountKey>(["debit_sum", "credit_sum"]);
const SUM_CELL = "md:hidden lg:table-cell";
const amountCell = (key: AmountKey) => (SUM_KEYS.has(key) ? SUM_CELL : undefined);

/** Info icon listing the sums while their columns are hidden (md to lg). */
function HiddenSumsTip({ values }: { values: Record<AmountKey, string> }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label="Más información"
          className="hidden shrink-0 rounded-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:inline-flex lg:hidden"
        >
          <Info className="size-3.5" />
        </button>
      </TooltipTrigger>
      <TooltipContent side="right" className="max-w-sm">
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
          {HEADERS.filter((header) => SUM_KEYS.has(header.key)).map((header) => (
            <div key={header.key} className="contents">
              <dt className="opacity-70">{header.label}</dt>
              <dd className="tabular-nums">{formatMoney(values[header.key])}</dd>
            </div>
          ))}
        </dl>
      </TooltipContent>
    </Tooltip>
  );
}

// Numeric cell: zeros dimmed so the debit/credit sides read at a glance.
function Amount({ value }: { value: string }) {
  const amount = Number(value);
  return (
    <span className={cn("tabular-nums", amount === 0 && "text-muted-foreground/50")}>
      {formatMoney(value)}
    </span>
  );
}

const currentYear = new Date().getFullYear();

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = { date_from: isIsoDate, date_to: isIsoDate };

export default function TrialBalancePage() {
  // The period lives in the URL; without parameters it is the current year.
  const [filters, setFilters] = useUrlFilters(
    { date_from: `${currentYear}-01-01`, date_to: `${currentYear}-12-31` },
    { allowed: FILTER_RULES },
  );
  const from = filters.date_from;
  const to = filters.date_to;
  // Fetched report tagged with its range so loading/refetch states derive
  // from a key comparison instead of extra setState calls.
  const [result, setResult] = useState<{ key: string; report: TrialBalance } | null>(null);

  useEffect(() => {
    let cancelled = false;
    const key = `${from}|${to}`;
    api<TrialBalance>(`/analytics/finance/trial-balance${qs({ date_from: from, date_to: to })}`)
      .then((report) => {
        if (!cancelled) setResult({ key, report });
      })
      .catch(console.error);
    return () => {
      cancelled = true;
    };
  }, [from, to]);

  const report = result?.report ?? null;
  const initialLoading = result === null;
  const refetching = result !== null && result.key !== `${from}|${to}`;

  const balanced = report ? cents(report.totals.debit_sum) === cents(report.totals.credit_sum) : true;

  return (
    <div>
      <PageHeader
        title="Sumas y saldos"
        description="Balance de comprobación por cuenta para el periodo"
        backHref="/analytics"
      />

      <FilterBar>
        <DateRangeFilter
          from={from}
          to={to}
          onChange={(date_from, date_to) => setFilters({ date_from, date_to })}
        />
      </FilterBar>

      <div
        className={cn(
          "overflow-x-auto rounded-lg border bg-card transition-opacity",
          refetching && "opacity-60",
        )}
      >
        <TooltipProvider delayDuration={150}>
          <Table className="text-sm">
            <TableHeader>
              <TableRow className="bg-muted/50 hover:bg-muted/50">
                <TableHead className="h-9 w-20 text-xs font-medium text-muted-foreground">
                  Cuenta
                </TableHead>
                {/* The min width is for the phone scroll; from md the capped
                    name sets the width. */}
                <TableHead
                  className="h-9 min-w-48 text-xs font-medium text-muted-foreground md:min-w-0"
                >
                  Nombre
                </TableHead>
                {HEADERS.map((header) => (
                  <TableHead
                    key={header.key}
                    className={cn(
                      "h-9 text-right text-xs font-medium whitespace-nowrap text-muted-foreground",
                      amountCell(header.key),
                    )}
                  >
                    {header.label}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {initialLoading &&
                Array.from({ length: 6 }).map((_, i) => (
                  <TableRow key={`skeleton-${i}`}>
                    {[null, null, ...AMOUNT_KEYS].map((key, j) => (
                      <TableCell key={j} className={cn("py-2", key && amountCell(key))}>
                        <Skeleton className="h-4 w-full max-w-32" />
                      </TableCell>
                    ))}
                  </TableRow>
                ))}

              {report && report.rows.length === 0 && (
                <TableRow>
                  <TableCell colSpan={6} className="h-20 text-center text-muted-foreground">
                    Sin movimientos en el periodo
                  </TableCell>
                </TableRow>
              )}

              {report?.rows.map((row) => (
                <TableRow key={row.code}>
                  <TableCell className="py-2 font-mono text-xs text-muted-foreground">
                    {row.code}
                  </TableCell>
                  <TableCell className="py-2">
                    <div className="flex items-center gap-1.5">
                      <div className="min-w-0">
                        {row.name ? (
                          <LongText text={row.name} className="max-w-36 xl:max-w-96" />
                        ) : (
                          "—"
                        )}
                      </div>
                      <HiddenSumsTip values={row} />
                    </div>
                  </TableCell>
                  {AMOUNT_KEYS.map((key) => (
                    <TableCell key={key} className={cn("py-2 text-right", amountCell(key))}>
                      <Amount value={row[key]} />
                    </TableCell>
                  ))}
                </TableRow>
              ))}

              {report && report.rows.length > 0 && (
                <TableRow className="border-t bg-muted/50 font-semibold hover:bg-muted/50">
                  <TableCell className="py-2">Totales</TableCell>
                  <TableCell className="py-2">
                    <div className="flex items-center gap-1.5">
                      {balanced ? (
                        <Badge
                          variant="outline"
                          className="border-emerald-200 bg-emerald-100 text-emerald-700"
                        >
                          Debe = Haber
                        </Badge>
                      ) : (
                        <Badge variant="outline" className="border-red-200 bg-red-100 text-red-700">
                          Descuadre de{" "}
                          {formatMoney(
                            (cents(report.totals.debit_sum) - cents(report.totals.credit_sum)) / 100,
                          )}
                        </Badge>
                      )}
                      <HiddenSumsTip values={report.totals} />
                    </div>
                  </TableCell>
                  {AMOUNT_KEYS.map((key) => (
                    <TableCell
                      key={key}
                      className={cn("py-2 text-right tabular-nums", amountCell(key))}
                    >
                      {formatMoney(report.totals[key])}
                    </TableCell>
                  ))}
                </TableRow>
              )}
            </TableBody>
          </Table>
        </TooltipProvider>
      </div>
    </div>
  );
}
