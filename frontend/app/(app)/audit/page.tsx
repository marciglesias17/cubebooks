"use client";

// Auditoría: read-only trail of every write across the organization. Backed by
// GET /api/audit (admin-only) — the global write-audit middleware guarantees a
// row per mutation, plus richer semantic rows where endpoints call audit().

import { useCallback, useState } from "react";
import { useLoad } from "@/hooks/use-load";
import { api, qs, type Paged } from "@/lib/api";
import { isIsoDate, useFiltersChanged, useUrlFilters } from "@/lib/use-url-filters";
import { DataTable, type Column } from "@/components/app/data-table";
import {
  DateRangeFilter,
  FilterBar,
  SearchInput,
  SelectFilter,
} from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { PageHeader } from "@/components/app/page-header";
import { Pagination } from "@/components/app/pagination";
import { Badge } from "@/components/ui/badge";

type AuditRow = {
  id: string;
  user_id: string | null;
  user_email: string | null;
  entity: string;
  entity_id: string | null;
  action: string;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  created_at: string;
};

const LIMIT = 50;

const ENTITY_OPTIONS = [
  { value: "http", label: "Peticiones (todas)" },
  { value: "invoice", label: "Facturas" },
  { value: "expense", label: "Compras" },
  { value: "contact", label: "Contactos" },
  { value: "user", label: "Usuarios" },
  { value: "setting", label: "Configuración" },
  { value: "payment_method", label: "Métodos de pago" },
];

// URL parameters, named as the /api/audit query params they feed.
type AuditFilters = {
  action: string;
  entity: string;
  date_from: string;
  date_to: string;
};

// Validation of what arrives in the query string; anything else falls back to
// the default instead of reaching the backend.
const FILTER_RULES = {
  entity: ENTITY_OPTIONS.map((option) => option.value),
  date_from: isIsoDate,
  date_to: isIsoDate,
};

/** Format an ISO timestamp as a short local date-time. */
function fmt(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleString("es-ES", {
    day: "2-digit", month: "2-digit", year: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

// Date, action and detail always show; user and entity move into the row's
// info tooltip on narrow screens (showFrom).
const COLUMNS: Column<AuditRow>[] = [
  { key: "created_at", label: "Fecha", className: "whitespace-nowrap",
    render: (r) => fmt(r.created_at), mobile: "title" },
  {
    key: "user_email",
    label: "Usuario",
    showFrom: "lg",
    render: (r) =>
      r.user_email ? <LongText text={r.user_email} className="max-w-36 xl:max-w-48" /> : "—",
  },
  {
    key: "action",
    label: "Acción",
    // Long action names (e.g. password_reset_request) are clipped below 2xl.
    render: (r) => (
      <Badge
        variant="secondary"
        className="max-w-28 font-mono md:text-[10px] 2xl:max-w-none"
        title={r.action}
      >
        <span className="truncate">{r.action}</span>
      </Badge>
    ),
  },
  { key: "entity", label: "Entidad", showFrom: "xl", render: (r) => r.entity },
  {
    key: "detail",
    label: "Detalle",
    render: (r) => {
      const path = (r.after?.path as string) || r.entity_id || "";
      const status = r.after?.status;
      // The path is clipped; the status code next to it always stays visible.
      return (
        <span className="inline-flex max-w-full items-center gap-2 text-muted-foreground">
          {path ? (
            <LongText text={path} className="max-w-36 lg:max-w-52 xl:max-w-72 2xl:max-w-96" />
          ) : null}
          {status ? <span className="shrink-0 text-xs">· {String(status)}</span> : null}
        </span>
      );
    },
  },
];

export default function AuditPage() {
  // Filters live in the URL, so a reload or a shared link restores the view.
  const [filters, setFilters] = useUrlFilters<AuditFilters>(
    { action: "", entity: "", date_from: "", date_to: "" },
    { allowed: FILTER_RULES },
  );
  const [offset, setOffset] = useState(0);
  // Any filter change, also from outside (back/forward, a link to this same
  // page), returns to the first page.
  useFiltersChanged(filters, () => setOffset(0));
  const [data, setData] = useState<Paged<AuditRow> | null>(null);

  const update = useCallback(
    (patch: Partial<AuditFilters>) => {
      setFilters(patch);
      setOffset(0);
    },
    [setFilters],
  );

  const fetchAudit = useCallback(
    (isCurrent: () => boolean) =>
      api<Paged<AuditRow>>(`/audit${qs({ ...filters, limit: LIMIT, offset })}`)
        .then((res) => {
          if (isCurrent()) setData(res);
        })
        .catch(console.error),
    [filters, offset],
  );
  const { loading } = useLoad(fetchAudit);

  return (
    <div>
      <PageHeader
        title="Auditoría"
        description="Registro de todas las acciones de escritura en la organización"
      />

      <FilterBar>
        <SearchInput
          value={filters.action}
          onChange={(action) => update({ action })}
          placeholder="Acción (POST, PUT, issue…)"
        />
        <SelectFilter
          value={filters.entity}
          onChange={(entity) => update({ entity })}
          options={ENTITY_OPTIONS}
          placeholder="Entidad"
          allLabel="Todas las entidades"
        />
        <DateRangeFilter
          from={filters.date_from}
          to={filters.date_to}
          onChange={(date_from, date_to) => update({ date_from, date_to })}
        />
      </FilterBar>

      <DataTable
        columns={COLUMNS}
        rows={data?.items ?? []}
        loading={loading}
        emptyText="Sin registros de auditoría"
      />

      <Pagination total={data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
    </div>
  );
}
