"use client";

// Cross-project profitability: which work is paying for itself. Mirrors the
// other /analytics reports — server-computed figures, totals row at the bottom.

import { useCallback, useState } from "react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, formatMoney, qs, ApiError } from "@/lib/api";
import { useUrlFilters } from "@/lib/use-url-filters";
import { DataTable, type Column } from "@/components/app/data-table";
import { FilterBar, SelectFilter } from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { PageHeader } from "@/components/app/page-header";
import { StatCard } from "@/components/app/stat-card";
import { STATUS_OPTIONS, formatHours, formatPct } from "../../projects/shared";

type Row = {
  project_id: string;
  name: string;
  code: string | null;
  contact_name: string | null;
  currency: string;
  status: string;
  revenue: { invoiced: string; draft_pending: string };
  costs: { labour: string; expenses: string; total: string };
  margin: string;
  margin_pct: string | null;
  hours: { logged: string };
};

type Overview = {
  items: Row[];
  totals: {
    invoiced: string;
    labour: string;
    expenses: string;
    cost: string;
    margin: string;
    margin_pct: string | null;
    hours: string;
  };
};

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = { status: STATUS_OPTIONS.map((option) => option.value) };

export default function ProjectsAnalyticsPage() {
  const [data, setData] = useState<Overview | null>(null);
  // The status filter lives in the URL ("" = every project that is not archived).
  const [filters, setFilters] = useUrlFilters({ status: "" }, { allowed: FILTER_RULES });
  const status = filters.status;

  const fetchOverview = useCallback(
    () =>
      api<Overview>(`/projects/reports/overview${qs({ status })}`)
        .then(setData)
        .catch((err) =>
          toast.error(err instanceof ApiError ? err.message : "Error cargando el informe"),
        ),
    [status],
  );
  useLoad(fetchOverview);

  // Narrow desktops keep the project and its margin; hours, invoiced and cost
  // join from lg and the client from xl. Until then they sit in the tooltip.
  const columns: Column<Row>[] = [
    {
      key: "name",
      label: "Proyecto",
      mobile: "title",
      render: (row) => (
        <span className="flex flex-wrap items-baseline gap-x-1 font-medium md:flex-nowrap">
          <LongText text={row.name} className="max-w-40 xl:max-w-56" />
          {row.code ? <span className="shrink-0 font-mono text-xs">({row.code})</span> : null}
        </span>
      ),
    },
    {
      key: "contact_name",
      label: "Cliente",
      showFrom: "xl",
      render: (row) => (
        <LongText text={row.contact_name ?? "Interno"} className="max-w-36 2xl:max-w-56" />
      ),
    },
    {
      key: "hours",
      label: "Horas",
      className: "w-24 text-right",
      showFrom: "lg",
      render: (row) => <span className="tabular-nums">{formatHours(row.hours.logged)}</span>,
    },
    {
      key: "invoiced",
      label: "Facturado",
      className: "w-32 text-right",
      showFrom: "lg",
      render: (row) => (
        <span className="tabular-nums">{formatMoney(row.revenue.invoiced, row.currency)}</span>
      ),
    },
    {
      key: "cost",
      label: "Coste",
      className: "w-32 text-right",
      showFrom: "lg",
      render: (row) => (
        <span className="tabular-nums">{formatMoney(row.costs.total, row.currency)}</span>
      ),
    },
    {
      key: "margin",
      label: "Margen",
      className: "w-32 text-right",
      render: (row) => (
        <span
          className={`tabular-nums ${Number(row.margin) < 0 ? "text-destructive" : ""}`}
        >
          {formatMoney(row.margin, row.currency)}
        </span>
      ),
    },
    {
      key: "margin_pct",
      label: "%",
      className: "w-20 text-right",
      render: (row) => (
        <span className="tabular-nums text-muted-foreground">
          {formatPct(row.margin_pct)}
        </span>
      ),
    },
  ];

  return (
    <div>
      <PageHeader
        title="Rentabilidad por proyecto"
        description="Facturado frente al coste de las horas y los gastos imputados"
        backHref="/analytics"
      />

      {data && (
        <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <StatCard title="Facturado" value={formatMoney(data.totals.invoiced)} />
          <StatCard
            title="Coste"
            value={formatMoney(data.totals.cost)}
            hint={`${formatMoney(data.totals.labour)} horas · ${formatMoney(
              data.totals.expenses,
            )} gastos`}
          />
          <StatCard
            title="Margen"
            value={formatMoney(data.totals.margin)}
            hint={formatPct(data.totals.margin_pct)}
          />
          <StatCard title="Horas" value={formatHours(data.totals.hours)} />
        </div>
      )}

      <FilterBar>
        <SelectFilter
          value={status}
          onChange={(next) => setFilters({ status: next })}
          options={STATUS_OPTIONS}
          placeholder="Estado"
          allLabel="Activos"
        />
      </FilterBar>

      <DataTable
        columns={columns}
        rows={data?.items ?? []}
        loading={data === null}
        rowHref={(row) => `/projects/${row.project_id}/rentabilidad`}
        emptyText="Sin proyectos"
        footer={
          data && data.items.length > 0 ? (
            <span className="text-muted-foreground">
              {data.items.length} proyecto{data.items.length === 1 ? "" : "s"} · margen{" "}
              <strong className="tabular-nums">{formatMoney(data.totals.margin)}</strong>
            </span>
          ) : undefined
        }
      />
    </div>
  );
}
