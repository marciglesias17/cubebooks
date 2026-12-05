"use client";

// Pérdidas y ganancias (Holded-style): PGC groups with per-account detail,
// per-period columns (year/quarter/month) and interspersed result rows.

import { useEffect, useState } from "react";
import { api, formatMoney, qs } from "@/lib/api";
import { useUrlFilters } from "@/lib/use-url-filters";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { LongText } from "@/components/app/long-text";
import { PageHeader } from "@/components/app/page-header";
import { cn } from "@/lib/utils";

type PnlAccount = { code: string; name: string; values: string[]; total: string };
type PnlGroup = {
  key: string;
  title: string;
  accounts: PnlAccount[];
  values: string[];
  total: string;
};
type PnlResultRow = { title: string; values: string[]; total: string };
type PnlReport = {
  year: number;
  granularity: Granularity;
  columns: string[];
  groups: PnlGroup[];
  result_rows: PnlResultRow[];
};

type Granularity = "year" | "quarter" | "month";

const GRANULARITIES: { value: Granularity; label: string }[] = [
  { value: "year", label: "Anual" },
  { value: "quarter", label: "Trimestral" },
  { value: "month", label: "Mensual" },
];

// Sections replicate Holded's layout: groups, then the matching result row.
// result_rows order from the backend: explotación, financiero, antes de
// impuestos, del ejercicio.
const SECTIONS: { groupKeys: string[]; resultIndex: number }[] = [
  { groupKeys: ["ingresos", "personal", "servicios_exteriores", "otros"], resultIndex: 0 },
  { groupKeys: ["ingresos_financieros", "gastos_financieros"], resultIndex: 1 },
  { groupKeys: [], resultIndex: 2 },
  { groupKeys: ["impuesto_beneficios"], resultIndex: 3 },
];

// Per-account dot colors, cycled in report order (Holded shows one per account).
const DOT_COLORS = [
  "bg-sky-500",
  "bg-emerald-500",
  "bg-amber-500",
  "bg-violet-500",
  "bg-rose-500",
  "bg-teal-500",
  "bg-indigo-500",
  "bg-orange-500",
];

// A month-by-month year never fits a laptop screen, so the period columns keep
// scrolling sideways while the concept column stays pinned on the left. Sticky
// cells need an opaque background: each one mixes its row's tint into the card
// color (same result as the translucent row tint over the card), and a hairline
// on its right edge marks where the scrolling starts.
const STICKY = "sticky left-0 z-10 shadow-[inset_-1px_0_0_var(--border)]";
const STICKY_BG = {
  header: "bg-[color-mix(in_srgb,var(--muted)_50%,var(--card))]",
  group: "bg-card",
  account: "bg-card group-hover:bg-[color-mix(in_srgb,var(--muted)_30%,var(--card))]",
  result:
    "bg-[color-mix(in_srgb,var(--muted)_40%,var(--card))] group-hover:bg-[color-mix(in_srgb,var(--muted)_60%,var(--card))]",
  lastResult: "bg-[color-mix(in_srgb,var(--muted)_70%,var(--card))]",
};

// Numeric cell: negatives red-tinted like Holded, zeros dimmed to cut noise.
function Amount({ value, className }: { value: string; className?: string }) {
  const amount = Number(value);
  return (
    <span
      className={cn(
        "tabular-nums",
        amount < 0 && "text-red-600",
        amount === 0 && "text-muted-foreground/50",
        className,
      )}
    >
      {formatMoney(value)}
    </span>
  );
}

// Years offered by the selector: the current one and the five before it.
function selectableYears(): number[] {
  const currentYear = new Date().getFullYear();
  return Array.from({ length: 6 }, (_, i) => currentYear - i);
}

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = {
  year: (value: string) => selectableYears().some((y) => String(y) === value),
  granularity: GRANULARITIES.map((g) => g.value as string),
};

export default function PnlPage() {
  const years = selectableYears();

  // Year and granularity live in the URL; without parameters the report is the
  // current year month by month. Neither select has an empty option, so an
  // empty parameter typed by hand counts as the default too.
  const [filters, setFilters] = useUrlFilters(
    { year: String(years[0]), granularity: "month" },
    { allowed: FILTER_RULES },
  );
  const year = Number(filters.year) || years[0];
  const granularity = (filters.granularity || "month") as Granularity;
  // Fetched report tagged with its params so loading/refetch states derive
  // from a key comparison instead of extra setState calls.
  const [result, setResult] = useState<{ key: string; report: PnlReport } | null>(null);

  useEffect(() => {
    let cancelled = false;
    const key = `${year}|${granularity}`;
    api<PnlReport>(`/analytics/finance/pnl${qs({ year, granularity })}`)
      .then((report) => {
        if (!cancelled) setResult({ key, report });
      })
      .catch(console.error);
    return () => {
      cancelled = true;
    };
  }, [year, granularity]);

  const report = result?.report ?? null;
  const refetching = result !== null && result.key !== `${year}|${granularity}`;

  // With a single period column the Total column would duplicate it.
  const showTotal = (report?.columns.length ?? 0) > 1;
  const numericCols = report ? report.columns.length + (showTotal ? 1 : 0) : 0;

  // Stable dot color per account, assigned in report order.
  const dotByCode = new Map<string, string>();
  report?.groups.forEach((group) =>
    group.accounts.forEach((account) =>
      dotByCode.set(account.code, DOT_COLORS[dotByCode.size % DOT_COLORS.length]),
    ),
  );

  const groupsByKey = new Map(report?.groups.map((group) => [group.key, group]) ?? []);
  const hasMovement = (report?.groups.length ?? 0) > 0;

  return (
    <div>
      <PageHeader
        title="Pérdidas y ganancias"
        description="Cuenta de resultados por grupos del PGC con detalle por cuenta"
        backHref="/analytics"
        actions={
          <>
            <Select value={String(year)} onValueChange={(v) => setFilters({ year: v })}>
              <SelectTrigger className="h-9 w-28 bg-card">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {years.map((y) => (
                  <SelectItem key={y} value={String(y)}>
                    {y}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select
              value={granularity}
              onValueChange={(v) => setFilters({ granularity: v })}
            >
              <SelectTrigger className="h-9 w-32 bg-card">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {GRANULARITIES.map((g) => (
                  <SelectItem key={g.value} value={g.value}>
                    {g.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </>
        }
      />

      {report ? (
        <div
          className={cn(
            "overflow-x-auto rounded-lg border bg-card transition-opacity",
            refetching && "opacity-60",
          )}
        >
          <Table className="text-sm">
            <TableHeader>
              <TableRow className="bg-muted/50 hover:bg-muted/50">
                <TableHead
                  className={cn(
                    "h-9 min-w-48 text-xs font-medium text-muted-foreground",
                    STICKY,
                    STICKY_BG.header,
                  )}
                >
                  Concepto
                </TableHead>
                {report.columns.map((col) => (
                  <TableHead
                    key={col}
                    className="h-9 text-right text-xs font-medium whitespace-nowrap text-muted-foreground"
                  >
                    {col}
                  </TableHead>
                ))}
                {showTotal && (
                  <TableHead className="h-9 text-right text-xs font-semibold whitespace-nowrap text-muted-foreground">
                    Total
                  </TableHead>
                )}
              </TableRow>
            </TableHeader>
            <TableBody>
              {!hasMovement && (
                <TableRow>
                  <TableCell
                    colSpan={numericCols + 1}
                    className="h-20 text-center text-muted-foreground"
                  >
                    Sin movimientos en {report.year}
                  </TableCell>
                </TableRow>
              )}

              {hasMovement &&
                SECTIONS.flatMap(({ groupKeys, resultIndex }) => {
                  const sectionGroups = groupKeys
                    .map((key) => groupsByKey.get(key))
                    .filter((group): group is PnlGroup => group !== undefined);
                  const resultRow = report.result_rows[resultIndex];
                  const lastResult = resultIndex === report.result_rows.length - 1;
                  return [
                    ...sectionGroups.flatMap((group) => [
                      // Group header: bold title with per-period group totals.
                      <TableRow key={group.key} className="hover:bg-transparent">
                        <TableCell
                          className={cn(
                            "py-2 font-semibold whitespace-nowrap",
                            STICKY,
                            STICKY_BG.group,
                          )}
                        >
                          <LongText
                            text={group.title}
                            className="max-w-48 xl:max-w-64 2xl:max-w-80"
                          />
                        </TableCell>
                        {group.values.map((value, i) => (
                          <TableCell key={i} className="py-2 text-right font-semibold">
                            <Amount value={value} />
                          </TableCell>
                        ))}
                        {showTotal && (
                          <TableCell className="py-2 text-right font-semibold">
                            <Amount value={group.total} />
                          </TableCell>
                        )}
                      </TableRow>,
                      ...group.accounts.map((account) => (
                        <TableRow key={account.code} className="group hover:bg-muted/30">
                          <TableCell
                            className={cn("py-1.5 whitespace-nowrap", STICKY, STICKY_BG.account)}
                          >
                            <span className="flex items-center gap-2 pl-6">
                              <span
                                className={cn(
                                  "size-2 shrink-0 rounded-full",
                                  dotByCode.get(account.code),
                                )}
                              />
                              <span className="min-w-0 text-muted-foreground">
                                <LongText
                                  text={`${account.code} - ${account.name}`}
                                  className="max-w-40 xl:max-w-56 2xl:max-w-72"
                                />
                              </span>
                            </span>
                          </TableCell>
                          {account.values.map((value, i) => (
                            <TableCell key={i} className="py-1.5 text-right">
                              <Amount value={value} />
                            </TableCell>
                          ))}
                          {showTotal && (
                            <TableCell className="py-1.5 text-right font-medium">
                              <Amount value={account.total} />
                            </TableCell>
                          )}
                        </TableRow>
                      )),
                    ]),
                    resultRow && (
                      <TableRow
                        key={resultRow.title}
                        className={cn(
                          "group border-t hover:bg-muted/60",
                          lastResult ? "bg-muted/70 hover:bg-muted/70" : "bg-muted/40",
                        )}
                      >
                        <TableCell
                          className={cn(
                            "py-2 whitespace-nowrap",
                            lastResult ? "font-bold" : "font-semibold",
                            STICKY,
                            lastResult ? STICKY_BG.lastResult : STICKY_BG.result,
                          )}
                        >
                          {resultRow.title}
                        </TableCell>
                        {resultRow.values.map((value, i) => (
                          <TableCell
                            key={i}
                            className={cn(
                              "py-2 text-right",
                              lastResult ? "font-bold" : "font-semibold",
                            )}
                          >
                            <Amount value={value} />
                          </TableCell>
                        ))}
                        {showTotal && (
                          <TableCell
                            className={cn(
                              "py-2 text-right",
                              lastResult ? "font-bold" : "font-semibold",
                            )}
                          >
                            <Amount value={resultRow.total} />
                          </TableCell>
                        )}
                      </TableRow>
                    ),
                  ];
                })}
            </TableBody>
          </Table>
        </div>
      ) : (
        <Skeleton className="h-96 w-full rounded-lg" />
      )}
    </div>
  );
}
