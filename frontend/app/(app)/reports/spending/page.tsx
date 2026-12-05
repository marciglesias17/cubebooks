"use client";

// Spending report: everything here follows the date filter — the category
// breakdown (table + chart) and the in/out series, whose buckets shrink to
// weeks or days as the filtered period gets shorter.

import { useEffect, useState } from "react";
import Link from "next/link";
import { ChevronDown, ChevronRight, X } from "lucide-react";
import { toast } from "sonner";
import { api, post, qs, ApiError } from "@/lib/api";
import { isIsoDate, useUrlFilters } from "@/lib/use-url-filters";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog, DialogClose, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { DataTable, type Column } from "@/components/app/data-table";
import { DateRangeFilter, FilterBar, isoDate } from "@/components/app/filter-bar";
import { FlowChart } from "@/components/app/flow-chart";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { SpendingChart, type SpendingCategory } from "@/components/app/spending-chart";
import { cn } from "@/lib/utils";

type MonthlyRow = { month: string; in: string; out: string };

type Subscription = {
  counterparty_name: string;
  amount: string;
  occurrences: number;
  last_date: string;
};

type Granularity = "day" | "week" | "month";

type DrillTx = {
  id: string;
  booking_date: string;
  amount: string;
  currency: string;
  counterparty_name: string | null;
  description: string | null;
};

type SeriesRow = { bucket: string; in: string; out: string };

type SpendingReport = {
  by_category: SpendingCategory[];
  /** In/out over the filtered period, bucketed per `granularity`. */
  series: SeriesRow[];
  granularity: Granularity;
  period: { from: string; to: string };
  totals: { in: string; out: string };
  /** Fixed last-12-months view, filter-independent; the dashboard uses it. */
  monthly: MonthlyRow[];
  subscriptions: Subscription[];
};

const GRANULARITY_LABEL: Record<Granularity, string> = {
  day: "diario",
  week: "semanal",
  month: "mensual",
};

// Toggle of the folded per-bucket list on phones.
const GRANULARITY_DETAIL: Record<Granularity, string> = {
  day: "detalle por día",
  week: "detalle por semana",
  month: "detalle por mes",
};

// Value /banking takes in `?category_id=` for "no category".
const BANKING_UNCATEGORIZED = "none";

/** ISO date to a local Date, avoiding the UTC-parse day shift of new Date(iso). */
function parseISO(iso: string): Date {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
}

function formatBucket(iso: string, granularity: Granularity): string {
  const day = parseISO(iso);
  if (granularity === "month") {
    return day.toLocaleDateString("es-AD", { month: "long", year: "numeric" });
  }
  const label = day.toLocaleDateString("es-AD", { day: "numeric", month: "short" });
  return granularity === "week" ? `Sem. ${label}` : label;
}

function formatRange(from: string, to: string): string {
  const opts: Intl.DateTimeFormatOptions = { day: "numeric", month: "short", year: "numeric" };
  return `${parseISO(from).toLocaleDateString("es-AD", opts)} – ${parseISO(to).toLocaleDateString("es-AD", opts)}`;
}

// Share of total spending, e.g. "12,4 %".
const shareFormat = new Intl.NumberFormat("es-AD", {
  style: "percent",
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

const now = new Date();

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = { date_from: isIsoDate, date_to: isIsoDate };

export default function SpendingReportPage() {
  // The period lives in the URL. With no parameter it is the current month;
  // "Todo" is an explicit empty range (?date_from=&date_to=), so it survives a
  // reload instead of snapping back to the month.
  const [filters, setFilters] = useUrlFilters(
    {
      date_from: isoDate(new Date(now.getFullYear(), now.getMonth(), 1)),
      date_to: isoDate(new Date(now.getFullYear(), now.getMonth() + 1, 0)),
    },
    { allowed: FILTER_RULES },
  );
  const { date_from: from, date_to: to } = filters;
  // Keep the fetched report tagged with the range it answers, so loading
  // states derive from a key comparison instead of extra setState calls.
  const [result, setResult] = useState<{ key: string; report: SpendingReport } | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [categorizing, setCategorizing] = useState(false);
  // Drill-down: the clicked category and, once fetched, its movements in the
  // current period. `txs === null` while the fetch is in flight.
  const [drill, setDrill] = useState<{
    category: SpendingCategory;
    txs: { items: DrillTx[]; total: number } | null;
  } | null>(null);
  // Phones fold the per-bucket in/out list; the chart and totals stay visible.
  const [seriesOpen, setSeriesOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const key = `${from}|${to}`;
    api<SpendingReport>(`/reports/spending${qs({ date_from: from, date_to: to })}`)
      .then((report) => {
        if (!cancelled) setResult({ key, report });
      })
      .catch(console.error);
    return () => {
      cancelled = true;
    };
  }, [from, to, reloadKey]);

  // Categorize every uncategorized movement of the organization (all accounts):
  // the free merchant dictionary first, then AI for the rest.
  async function autoCategorize() {
    setCategorizing(true);
    try {
      const res = await post<{
        categorized_org_rules: number; categorized_rules: number; categorized_ai: number;
        remaining: number; ai_error: string | null;
      }>("/banking/transactions/auto-categorize", { use_ai: true });
      // categorized_rules includes the learned-rule hits; split for the toast.
      const parts = [`${res.categorized_rules - res.categorized_org_rules} por reglas`];
      if (res.categorized_org_rules) parts.unshift(`${res.categorized_org_rules} por tus reglas`);
      if (res.categorized_ai) parts.push(`${res.categorized_ai} con IA`);
      let msg = `Categorizados ${parts.join(" + ")}`;
      if (res.remaining > 0) msg += ` · ${res.remaining} pendientes (pulsa de nuevo)`;
      if (res.ai_error) toast.warning(`IA no disponible: ${res.ai_error}`);
      toast.success(msg);
      setReloadKey((k) => k + 1);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setCategorizing(false);
    }
  }

  // Open the movements behind a category row, scoped to the filtered period.
  // "Sin categoría" (null id) maps to the dedicated `uncategorized` filter.
  function openCategory(category: SpendingCategory) {
    setDrill({ category, txs: null });
    api<{ items: DrillTx[]; total: number }>(
      `/banking/transactions${qs({
        date_from: from,
        date_to: to,
        limit: 500,
        ...(category.category_id
          ? { category_id: category.category_id }
          : { uncategorized: true }),
      })}`,
    )
      .then((txs) => {
        setDrill((prev) =>
          prev?.category === category ? { category, txs } : prev,
        );
      })
      .catch((err) => {
        toast.error(err instanceof ApiError ? err.message : "Error");
        setDrill(null);
      });
  }

  const report = result?.report ?? null;
  const initialLoading = result === null;
  const refetching = result !== null && result.key !== `${from}|${to}`;

  const categories = report?.by_category ?? [];
  const grandTotal = categories.reduce((sum, c) => sum + Math.abs(Number(c.total)), 0);

  const categoryColumns: Column<SpendingCategory>[] = [
    {
      key: "category_name",
      label: "Categoría",
      // Full width below lg, half of it next to the chart from lg.
      render: (row) => (
        <LongText
          text={row.category_name ?? "Sin categoría"}
          className="max-w-64 lg:max-w-32 xl:max-w-56 2xl:max-w-80"
        />
      ),
    },
    {
      key: "total",
      label: "Total",
      className: "text-right",
      render: (row) => <Money value={row.total} />,
    },
    {
      key: "share",
      label: "%",
      className: "w-20 text-right",
      render: (row) =>
        grandTotal > 0 ? shareFormat.format(Math.abs(Number(row.total)) / grandTotal) : "—",
    },
  ];

  // The dialog keeps the same width on every desktop size, so the text caps
  // are fixed and no column steps aside.
  const drillColumns: Column<DrillTx>[] = [
    { key: "booking_date", label: "Fecha", className: "w-28" },
    {
      key: "counterparty_name",
      label: "Contraparte",
      render: (row) =>
        row.counterparty_name ? (
          <LongText text={row.counterparty_name} className="max-w-40 lg:max-w-72" />
        ) : (
          "—"
        ),
    },
    {
      key: "description",
      label: "Concepto",
      render: (row) =>
        row.description ? <LongText text={row.description} className="max-w-64 lg:max-w-96" /> : "—",
    },
    {
      key: "amount",
      label: "Importe",
      className: "text-right",
      render: (row) => <Money value={row.amount} />,
    },
  ];

  const granularity = report?.granularity ?? "month";
  const seriesColumns: Column<SeriesRow>[] = [
    {
      key: "bucket",
      label: "Periodo",
      render: (row) => formatBucket(row.bucket, granularity),
    },
    {
      key: "in",
      label: "Entradas",
      className: "text-right",
      render: (row) => <Money value={row.in} />,
    },
    {
      key: "out",
      label: "Salidas",
      className: "text-right",
      render: (row) => <Money value={row.out} />,
    },
    {
      key: "net",
      label: "Neto",
      className: "text-right",
      render: (row) => <Money value={Number(row.in) - Number(row.out)} />,
    },
  ];

  const subscriptions = report?.subscriptions ?? [];
  // Each detected subscription is a monthly charge; sum gives the recurring spend.
  const subscriptionsMonthly = subscriptions.reduce((sum, s) => sum + Number(s.amount), 0);

  // Narrow screens keep the merchant, amount and month count; the last charge
  // date moves into the row's info tooltip until lg.
  const subscriptionColumns: Column<Subscription>[] = [
    {
      key: "counterparty_name",
      label: "Comercio",
      render: (row) => <LongText text={row.counterparty_name} className="max-w-56 xl:max-w-96" />,
    },
    {
      key: "amount",
      label: "Importe",
      className: "text-right",
      render: (row) => <Money value={row.amount} />,
    },
    {
      key: "occurrences",
      label: "Meses",
      className: "w-20 text-right",
      render: (row) => `×${row.occurrences}`,
    },
    {
      key: "last_date",
      label: "Último cargo",
      className: "w-32 text-right",
      showFrom: "lg",
      render: (row) => row.last_date,
    },
  ];

  // Most recent bucket first, like every other listing in the app.
  const series = report ? [...report.series].reverse() : [];
  // Phones list only the buckets that moved money: a month by day is otherwise
  // thirty cards, most of them 0,00 €.
  const activeSeries = series.filter((row) => Number(row.in) !== 0 || Number(row.out) !== 0);
  const seriesFooter = report ? (
    <div className="flex items-center justify-between">
      <span>Total del periodo</span>
      <span className="flex gap-4">
        <Money value={report.totals.in} />
        <Money value={report.totals.out} />
      </span>
    </div>
  ) : undefined;

  // The same category and period in the bank movements list.
  const drillHref = drill
    ? `/banking${qs({
        category_id: drill.category.category_id ?? BANKING_UNCATEGORIZED,
        date_from: from,
        date_to: to,
      })}`
    : "";

  return (
    <div>
      <PageHeader
        title="Informe de gasto"
        description="Gasto por categoría y evolución de tus movimientos en el periodo"
        actions={
          <Button onClick={autoCategorize} disabled={categorizing}>
            {categorizing ? "Categorizando…" : "Categorizar automáticamente"}
          </Button>
        }
      />

      <FilterBar>
        <DateRangeFilter
          from={from}
          to={to}
          onChange={(nextFrom, nextTo) => setFilters({ date_from: nextFrom, date_to: nextTo })}
        />
      </FilterBar>

      {/* Dim (not skeleton-flash) while refetching so the layout holds still. */}
      <div className={cn("transition-opacity", refetching && "opacity-60")}>
        <div className="grid items-start gap-4 lg:grid-cols-2">
          {/* min-w-0 keeps the wrapper from widening its grid track. */}
          <div className="min-w-0 max-md:hidden">
            <DataTable
              columns={categoryColumns}
              rows={categories}
              loading={initialLoading}
              onRowClick={openCategory}
              emptyText="Sin gastos en el periodo"
              footer={
                <div className="flex items-center justify-between">
                  <span>Total</span>
                  <Money value={grandTotal} />
                </div>
              }
            />
          </div>

          {/* Phones: one compact line per category instead of a stacked card. */}
          <div className="min-w-0 overflow-hidden rounded-lg border bg-card text-sm md:hidden">
            {initialLoading ? (
              <div className="space-y-3 p-3">
                {Array.from({ length: 5 }).map((_, i) => (
                  <Skeleton key={i} className="h-7 w-full" />
                ))}
              </div>
            ) : categories.length === 0 ? (
              <p className="px-4 py-10 text-center text-muted-foreground">
                Sin gastos en el periodo
              </p>
            ) : (
              <ul className="divide-y">
                {categories.map((row) => (
                  <li key={row.category_id ?? "none"}>
                    <button
                      type="button"
                      onClick={() => openCategory(row)}
                      className="flex min-h-13 w-full items-center gap-2 px-3 py-2 text-left transition-colors active:bg-muted/50"
                    >
                      <span className="min-w-0 flex-1 truncate">
                        {row.category_name ?? "Sin categoría"}
                      </span>
                      <span className="shrink-0 text-right">
                        <span className="block font-medium tabular-nums">
                          <Money value={row.total} />
                        </span>
                        {grandTotal > 0 && (
                          <span className="block text-xs text-muted-foreground tabular-nums">
                            {shareFormat.format(Math.abs(Number(row.total)) / grandTotal)}
                          </span>
                        )}
                      </span>
                      <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {!initialLoading && categories.length > 0 && (
              <div className="flex items-center justify-between border-t bg-muted/50 px-3 py-2 font-medium">
                <span>Total</span>
                <Money value={grandTotal} />
              </div>
            )}
          </div>

          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm font-semibold">Distribución</CardTitle>
            </CardHeader>
            <CardContent>
              {report ? (
                <SpendingChart categories={report.by_category} />
              ) : (
                <Skeleton className="h-64 w-full rounded-lg" />
              )}
            </CardContent>
          </Card>
        </div>

        <h2 className="mt-6 mb-2 text-sm font-semibold">Suscripciones detectadas</h2>
        <DataTable
          columns={subscriptionColumns}
          rows={subscriptions}
          loading={initialLoading}
          emptyText="No se han detectado suscripciones en el periodo"
          footer={
            <div className="flex items-center justify-between">
              <span>Gasto mensual estimado ({subscriptions.length})</span>
              <Money value={subscriptionsMonthly} />
            </div>
          }
        />

        <h2 className="mt-6 mb-2 text-sm font-semibold">
          Entradas y salidas
          {report && (
            <span className="font-normal text-muted-foreground">
              {" · "}
              {formatRange(report.period.from, report.period.to)}
              {" · "}
              {GRANULARITY_LABEL[report.granularity]}
            </span>
          )}
        </h2>
        <Card className="mb-2">
          <CardContent className="pt-4">
            {report ? (
              <FlowChart
                points={report.series.map((row) => ({
                  label: formatBucket(row.bucket, report.granularity),
                  Entradas: Number(row.in),
                  Salidas: Number(row.out),
                }))}
              />
            ) : (
              <Skeleton className="h-72 w-full rounded-lg" />
            )}
          </CardContent>
        </Card>

        <div className="max-md:hidden">
          <DataTable
            columns={seriesColumns}
            rows={series}
            loading={initialLoading}
            emptyText="Sin movimientos"
            footer={seriesFooter}
          />
        </div>

        {/* Phones: totals always on screen, the per-bucket cards behind a
            toggle and without the buckets that had no movement. */}
        <div className="space-y-2 md:hidden">
          {seriesFooter && (
            <div className="rounded-lg border bg-muted/50 px-3 py-2 text-sm font-medium">
              {seriesFooter}
            </div>
          )}
          {activeSeries.length > 0 && (
            <Button
              variant="outline"
              className="h-11 w-full justify-between"
              aria-expanded={seriesOpen}
              onClick={() => setSeriesOpen((open) => !open)}
            >
              <span>
                {seriesOpen ? "Ocultar" : "Ver"} {GRANULARITY_DETAIL[granularity]} (
                {activeSeries.length})
              </span>
              <ChevronDown
                className={cn("size-4 transition-transform", seriesOpen && "rotate-180")}
              />
            </Button>
          )}
          {seriesOpen && activeSeries.length > 0 && (
            <DataTable columns={seriesColumns} rows={activeSeries} emptyText="Sin movimientos" />
          )}
        </div>
      </div>

      <Dialog open={drill !== null} onOpenChange={(open) => !open && setDrill(null)}>
        {/* The dialog itself does not scroll, only the list inside it, and the
            close button lives in the header instead of the content's corner:
            title and button stay put however long the category is. */}
        <DialogContent
          showCloseButton={false}
          className="flex max-h-[85dvh] flex-col overflow-hidden sm:max-w-3xl lg:max-w-5xl"
        >
          <DialogHeader className="shrink-0">
            <div className="flex items-start justify-between gap-2">
              <DialogTitle className="min-w-0 pt-1 leading-snug">
                {drill?.category.category_name ?? "Sin categoría"}
              </DialogTitle>
              <DialogClose asChild>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  className="-mt-1.5 -mr-1.5 shrink-0 max-md:size-11"
                  aria-label="Cerrar"
                >
                  <X />
                </Button>
              </DialogClose>
            </div>
            <DialogDescription className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
              <span>{report ? formatRange(report.period.from, report.period.to) : ""}</span>
              {drill && (
                <Link href={drillHref} className="-my-2 py-2">
                  Ver en Bancos
                </Link>
              )}
            </DialogDescription>
          </DialogHeader>
          {drill && (
            <div className="-mx-4 min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 pb-px">
              <DataTable
                columns={drillColumns}
                rows={drill.txs?.items ?? []}
                loading={drill.txs === null}
                emptyText="Sin movimientos en el periodo"
                footer={
                  drill.txs ? (
                    <div className="flex items-center justify-between">
                      <span>
                        {drill.txs.total} movimientos
                        {drill.txs.total > drill.txs.items.length &&
                          ` (mostrando ${drill.txs.items.length})`}
                      </span>
                      <Money value={drill.category.total} />
                    </div>
                  ) : undefined
                }
              />
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
