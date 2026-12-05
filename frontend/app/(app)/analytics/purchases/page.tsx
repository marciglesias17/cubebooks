"use client";

// Purchases analytics: date-filtered spending KPIs, monthly spend chart and
// rankings by supplier and by category. Backed by
// /analytics/commercial/purchases, where merchant-only expenses (no contact)
// group under the merchant name.

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, formatMoney, qs } from "@/lib/api";
import { isIsoDate, useUrlFilters } from "@/lib/use-url-filters";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { DataTable, type Column } from "@/components/app/data-table";
import { DateRangeFilter, FilterBar } from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { StatCard } from "@/components/app/stat-card";
import { cn } from "@/lib/utils";

type SupplierRow = {
  contact_id: string | null;
  name: string | null;
  count: number;
  subtotal: string;
  total: string;
};

type CategoryRow = { category_id: string | null; name: string | null; total: string };

type MonthRow = { month: string; subtotal: string; total: string };

type PurchasesReport = {
  by_supplier: SupplierRow[];
  by_category: CategoryRow[];
  by_month: MonthRow[];
};

// Share of total spend, e.g. "12,4 %".
const shareFormat = new Intl.NumberFormat("es-AD", {
  style: "percent",
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

// Short axis labels (e.g. "1,2 mil"), without the currency symbol: recharts
// wraps a tick at the space before "€" on narrow screens. The tooltip keeps it.
const compact = new Intl.NumberFormat("es-AD", {
  notation: "compact",
  maximumFractionDigits: 1,
});

// Single-series monthly bars in the app-wide outflow red (palette validated
// in components/app/cashflow-chart.tsx); grid/tick tones match that chart.
const COLOR_BAR = "#d03b3b";
const COLOR_GRID = "#e7e5e4";
const COLOR_TICK = "#78716c";

function MonthlySpendChart({ months }: { months: MonthRow[] }) {
  const data = months.map((m) => ({ month: m.month, Gasto: Number(m.total) }));
  return (
    <div className="h-64 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 16, right: 8, bottom: 0, left: 8 }}>
          <CartesianGrid stroke={COLOR_GRID} strokeWidth={1} vertical={false} />
          <XAxis
            dataKey="month"
            tickLine={false}
            axisLine={{ stroke: COLOR_GRID }}
            tick={{ fill: COLOR_TICK, fontSize: 12 }}
          />
          <YAxis
            tickLine={false}
            axisLine={false}
            width={56}
            tick={{ fill: COLOR_TICK, fontSize: 12 }}
            tickFormatter={(v: number) => compact.format(v)}
          />
          <Tooltip
            formatter={(value) => formatMoney(Number(value))}
            cursor={{ fill: "rgba(0, 0, 0, 0.04)" }}
            contentStyle={{ fontSize: 12, borderRadius: 8 }}
          />
          <Bar dataKey="Gasto" fill={COLOR_BAR} barSize={18} radius={[4, 4, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

const currentYear = new Date().getFullYear();

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = { date_from: isIsoDate, date_to: isIsoDate };

export default function PurchasesAnalyticsPage() {
  // The period lives in the URL; without parameters it is the current year.
  const [filters, setFilters] = useUrlFilters(
    { date_from: `${currentYear}-01-01`, date_to: `${currentYear}-12-31` },
    { allowed: FILTER_RULES },
  );
  const from = filters.date_from;
  const to = filters.date_to;
  // Keep the fetched report tagged with the range it answers, so loading
  // states derive from a key comparison instead of extra setState calls.
  const [result, setResult] = useState<{ key: string; report: PurchasesReport } | null>(null);

  useEffect(() => {
    let cancelled = false;
    const key = `${from}|${to}`;
    api<PurchasesReport>(`/analytics/commercial/purchases${qs({ date_from: from, date_to: to })}`)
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

  const suppliers = report?.by_supplier ?? [];
  const categories = report?.by_category ?? [];
  const totalSpent = suppliers.reduce((sum, s) => sum + Number(s.total), 0);
  const expenseCount = suppliers.reduce((sum, s) => sum + s.count, 0);
  const avgTicket = expenseCount > 0 ? totalSpent / expenseCount : 0;

  // Narrow screens keep the supplier, its total and its share; the count and
  // the pre-tax subtotal move into the row's info tooltip until lg.
  const supplierColumns: Column<SupplierRow>[] = [
    {
      key: "name",
      label: "Proveedor",
      render: (row) => {
        const name = (
          <LongText text={row.name ?? "Sin proveedor"} className="max-w-56 xl:max-w-96" />
        );
        return row.contact_id ? (
          <Link href={`/contacts/${row.contact_id}`} className="hover:underline">
            {name}
          </Link>
        ) : (
          name
        );
      },
    },
    {
      key: "count",
      label: "Nº gastos",
      className: "w-28 text-right",
      showFrom: "lg",
      render: (row) => <span className="tabular-nums">{row.count}</span>,
    },
    {
      key: "subtotal",
      label: "Subtotal",
      className: "w-32 text-right",
      showFrom: "lg",
      render: (row) => <Money value={row.subtotal} />,
    },
    {
      key: "total",
      label: "Total",
      className: "w-32 text-right",
      render: (row) => <Money value={row.total} />,
    },
    {
      key: "share",
      label: "% del total",
      className: "w-24 text-right",
      render: (row) =>
        totalSpent > 0 ? shareFormat.format(Number(row.total) / totalSpent) : "—",
    },
  ];

  const categoryColumns: Column<CategoryRow>[] = [
    {
      key: "name",
      label: "Categoría",
      // Full width below lg, half of it next to the chart from lg.
      render: (row) => (
        <LongText
          text={row.name ?? "Sin categoría"}
          className="max-w-64 lg:max-w-28 xl:max-w-56 2xl:max-w-80"
        />
      ),
    },
    {
      key: "total",
      label: "Total",
      className: "w-32 text-right",
      render: (row) => <Money value={row.total} />,
    },
    {
      key: "share",
      label: "%",
      className: "w-20 text-right",
      render: (row) =>
        totalSpent > 0 ? shareFormat.format(Number(row.total) / totalSpent) : "—",
    },
  ];

  return (
    <div>
      <PageHeader
        title="Compras"
        description="Gasto por proveedor, categoría y mes"
        backHref="/analytics"
      />

      <FilterBar>
        <DateRangeFilter
          from={from}
          to={to}
          onChange={(date_from, date_to) => setFilters({ date_from, date_to })}
        />
      </FilterBar>

      {/* Dim (not skeleton-flash) while refetching so the layout holds still. */}
      <div className={cn("transition-opacity", refetching && "opacity-60")}>
        <div className="grid grid-cols-2 gap-3 max-sm:[&>*:first-child]:col-span-2 sm:grid-cols-3">
          <StatCard
            title="Total gastado"
            value={initialLoading ? "…" : formatMoney(totalSpent)}
            hint="Impuestos incluidos"
          />
          <StatCard
            title="Nº gastos"
            value={initialLoading ? "…" : expenseCount}
            hint="Documentos de gasto en el periodo"
          />
          <StatCard
            title="Gasto medio"
            value={initialLoading ? "…" : formatMoney(avgTicket)}
            hint="Total gastado entre nº de gastos"
          />
        </div>

        <div className="mt-4 grid items-start gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm font-semibold">Gasto mensual</CardTitle>
            </CardHeader>
            <CardContent>
              {report ? (
                report.by_month.length > 0 ? (
                  <MonthlySpendChart months={report.by_month} />
                ) : (
                  <p className="py-10 text-center text-sm text-muted-foreground">
                    Sin gastos en el periodo
                  </p>
                )
              ) : (
                <Skeleton className="h-64 w-full rounded-lg" />
              )}
            </CardContent>
          </Card>

          <div>
            <h2 className="mb-2 text-sm font-semibold">Por categoría</h2>
            <DataTable
              columns={categoryColumns}
              rows={categories}
              loading={initialLoading}
              emptyText="Sin gastos en el periodo"
            />
          </div>
        </div>

        <h2 className="mt-6 mb-2 text-sm font-semibold">Por proveedor</h2>
        <DataTable
          columns={supplierColumns}
          rows={suppliers}
          loading={initialLoading}
          emptyText="Sin gastos en el periodo"
          footer={
            <div className="flex items-center justify-between">
              <span>Total</span>
              <Money value={totalSpent} />
            </div>
          }
        />
      </div>
    </div>
  );
}
