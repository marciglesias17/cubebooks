"use client";

// Compras list (Holded-style "Facturas de compra"): filters, dense table,
// totals footer and pagination over GET /api/expenses.

import { useCallback, useState } from "react";
import Link from "next/link";
import { FileText, MoreHorizontal, Plus } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, patch, qs, ApiError, type Paged } from "@/lib/api";
import { isIsoDate, useFiltersChanged, useUrlFilters } from "@/lib/use-url-filters";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DataTable, type Column } from "@/components/app/data-table";
import { ExportMenu } from "@/components/app/export-menu";
import {
  DateRangeFilter,
  FilterBar,
  SearchInput,
  SelectFilter,
  type Filters,
} from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { Pagination } from "@/components/app/pagination";
import { StatusBadge } from "@/components/app/status-badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { todayIso } from "./shared";

type PurchaseRow = {
  id: string;
  contact_id: string;
  internal_number: string | null;
  supplier_invoice_number: string | null;
  contact_name: string | null;
  issue_date: string | null;
  due_date: string | null;
  currency: string;
  subtotal: string;
  tax_total: string;
  total: string;
  status: string;
  category_name: string | null;
  tags: string[] | null;
  payment_method: string | null;
  notes: string | null;
  // Non-null when the purchase was created from an imported/emailed/uploaded
  // document; used to open the original supplier PDF.
  expense_document_id: string | null;
};

const LIMIT = 25;

const STATUS_OPTIONS = [
  { value: "pending", label: "Pendiente" },
  { value: "paid", label: "Pagado" },
];

// Validation of what arrives in the query string; anything else falls back to
// the default instead of reaching the backend.
const FILTER_RULES = {
  date_from: isIsoDate,
  date_to: isIsoDate,
  status: STATUS_OPTIONS.map((option) => option.value),
};

const STATUS_LABEL: Record<string, string> = {
  pending: "Pendiente",
  paid: "Pagado",
  overdue: "Vencido",
};

/** Derive the display status: pending past its due date renders as Vencido. */
function effectiveStatus(row: PurchaseRow): string {
  if (row.status === "pending" && row.due_date && row.due_date < todayIso()) {
    return "overdue";
  }
  return row.status;
}

// Narrow desktops keep the row's identity (number, supplier), the total, the
// status and the actions; the rest steps aside via `showFrom` and is listed
// in the info tooltip next to the number.
const COLUMNS: Column<PurchaseRow>[] = [
  {
    key: "issue_date",
    label: "Fecha emisión",
    showFrom: "lg",
    render: (r) => r.issue_date ?? "—",
  },
  {
    key: "supplier_invoice_number",
    label: "Num",
    className: "font-medium",
    // The desktop info icon stays next to the number; the phone card is
    // headed by the supplier (see "Proveedor" below).
    anchor: true,
    render: (r) => (
      <span className="flex items-center gap-1.5">
        {r.expense_document_id && (
          <FileText className="size-3.5 shrink-0 text-muted-foreground" aria-label="PDF importado" />
        )}
        {r.supplier_invoice_number ? (
          <LongText text={r.supplier_invoice_number} className="max-w-28" />
        ) : (
          "—"
        )}
      </span>
    ),
  },
  {
    key: "internal_number",
    label: "Num interno",
    showFrom: "2xl",
    mobile: "hide",
    render: (r) => r.internal_number ?? "—",
  },
  {
    key: "due_date",
    label: "Vencimiento",
    showFrom: "xl",
    render: (r) => r.due_date ?? "—",
  },
  {
    key: "contact_name",
    label: "Proveedor",
    // Heading of the phone card: the supplier says more than a number that is
    // often missing.
    mobile: "title",
    render: (r, { mobile }) =>
      !r.contact_name ? (
        "—"
      ) : mobile ? (
        // The card is already a link to the purchase: no link inside a link.
        r.contact_name
      ) : (
        <Link
          href={`/contacts/${r.contact_id}`}
          className="inline-block max-w-full align-middle hover:underline"
          onClick={(e) => e.stopPropagation()}
        >
          <LongText text={r.contact_name} className="max-w-20 lg:max-w-44 2xl:max-w-30" />
        </Link>
      ),
  },
  {
    key: "notes",
    label: "Descripción",
    showFrom: "xl",
    render: (r) =>
      r.notes ? (
        <span className="text-muted-foreground">
          <LongText text={r.notes} className="max-w-40 2xl:max-w-26" />
        </span>
      ) : (
        "—"
      ),
  },
  {
    key: "tags",
    label: "Tags",
    showFrom: "2xl",
    render: (r) =>
      r.tags && r.tags.length > 0 ? (
        <span className="flex max-w-40 flex-wrap gap-1">
          {r.tags.map((tag) => (
            <Badge key={tag} variant="secondary" className="md:text-[10px]">
              {tag}
            </Badge>
          ))}
        </span>
      ) : (
        "—"
      ),
    // Plain text reads better than chips on the dark tooltip.
    tooltip: (r) => (r.tags && r.tags.length > 0 ? r.tags.join(", ") : "—"),
  },
  {
    key: "category_name",
    label: "Cuenta",
    showFrom: "2xl",
    render: (r) =>
      r.category_name ? <LongText text={r.category_name} className="max-w-24" /> : "—",
  },
  {
    key: "subtotal",
    label: "Subtotal",
    className: "text-right",
    showFrom: "2xl",
    mobile: "hide",
    render: (r) => <Money value={r.subtotal} currency={r.currency} />,
  },
  {
    key: "total",
    label: "Total",
    className: "text-right font-medium",
    render: (r) => <Money value={r.total} currency={r.currency} />,
  },
  {
    key: "status",
    label: "Estado",
    render: (r) => {
      const status = effectiveStatus(r);
      return <StatusBadge status={status} label={STATUS_LABEL[status]} />;
    },
  },
];

export default function PurchasesPage() {
  // Filters live in the URL (q, date_from, date_to, status), so a reload or a
  // shared link restores the same list.
  const [filters, setFilters] = useUrlFilters<Filters>(
    { q: "", date_from: "", date_to: "", status: "" },
    { allowed: FILTER_RULES },
  );
  const [offset, setOffset] = useState(0);
  // Any filter change, also from outside (back/forward, a link to this same
  // page), returns to the first page.
  useFiltersChanged(filters, () => setOffset(0));
  const [data, setData] = useState<Paged<PurchaseRow> | null>(null);

  // Any filter change resets pagination back to the first page.
  const updateFilters = useCallback(
    (patch: Partial<Filters>) => {
      setFilters(patch);
      setOffset(0);
    },
    [setFilters],
  );

  const fetchPurchases = useCallback(
    (isCurrent: () => boolean) =>
      api<Paged<PurchaseRow>>(`/expenses${qs({ ...filters, limit: LIMIT, offset })}`)
        .then((res) => {
          if (isCurrent()) setData(res);
        })
        .catch(console.error),
    [filters, offset],
  );
  const { loading, reload } = useLoad(fetchPurchases);

  async function togglePaid(row: PurchaseRow) {
    const next = row.status === "paid" ? "pending" : "paid";
    try {
      await patch(`/expenses/${row.id}`, { status: next });
      toast.success(next === "paid" ? "Marcada como pagada" : "Marcada como pendiente");
      reload();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  // The payment journal entry comes from bank reconciliation; this toggle is
  // the manual override for purchases paid outside the imported accounts.
  const columns = [
    ...COLUMNS,
    {
      key: "actions",
      label: "",
      className: "w-10",
      render: (row: PurchaseRow) => (
        <DropdownMenu>
          <DropdownMenuTrigger
            // Phone: a 40px target, like the row menus of the other lists.
            className="rounded p-1 hover:bg-muted max-md:flex max-md:size-10 max-md:items-center max-md:justify-center"
            onClick={(e) => e.stopPropagation()}
            aria-label="Acciones"
          >
            <MoreHorizontal className="size-4" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()}>
            <DropdownMenuItem onClick={() => togglePaid(row)}>
              {row.status === "paid" ? "Marcar como pendiente" : "Marcar como pagada"}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      ),
    },
  ];

  const rows = data?.items ?? [];

  return (
    <div>
      <PageHeader
        title="Facturas de compra"
        description="Gastos y facturas recibidas de proveedores"
        actions={
          <>
            <ExportMenu baseUrl="/api/exports/expenses" filters={filters} />
            <Button asChild>
              <Link href="/purchases/new">
                <Plus className="size-4" />
                Nueva compra
              </Link>
            </Button>
          </>
        }
      />

      <FilterBar>
        <SearchInput
          value={filters.q}
          onChange={(q) => updateFilters({ q })}
          placeholder="Buscar proveedor, número…"
        />
        <DateRangeFilter
          from={filters.date_from}
          to={filters.date_to}
          onChange={(date_from, date_to) => updateFilters({ date_from, date_to })}
        />
        <SelectFilter
          value={filters.status}
          onChange={(status) => updateFilters({ status })}
          options={STATUS_OPTIONS}
          placeholder="Estado"
          allLabel="Todos los estados"
        />
      </FilterBar>

      <DataTable
        columns={columns}
        rows={rows}
        loading={loading}
        rowHref={(row) => `/purchases/${row.id}`}
        emptyText="Sin compras en este periodo"
        footer={
          rows.length > 0 ? (
            <div className="flex flex-wrap justify-end gap-x-6 gap-y-1">
              <span className="text-muted-foreground">
                Subtotal: <Money value={data?.sum_subtotal ?? 0} className="text-foreground" />
              </span>
              <span className="text-muted-foreground">
                Impuestos: <Money value={data?.sum_tax ?? 0} className="text-foreground" />
              </span>
              <span>
                Total: <Money value={data?.sum_total ?? 0} />
              </span>
            </div>
          ) : undefined
        }
      />

      <Pagination
        total={data?.total ?? 0}
        limit={LIMIT}
        offset={offset}
        onChange={setOffset}
      />
    </div>
  );
}
