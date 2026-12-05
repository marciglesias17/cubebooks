"use client";

// Sales invoices list (Holded-style): filter bar, dense table with status
// chips and row menu, totals footer over the filtered set, pagination.

import { useCallback, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { MoreHorizontal, Plus } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, qs, ApiError, type Paged } from "@/lib/api";
import { isIsoDate, useFiltersChanged, useUrlFilters } from "@/lib/use-url-filters";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { DataTable, type Column } from "@/components/app/data-table";
import { ExportMenu } from "@/components/app/export-menu";
import {
  DateRangeFilter,
  FilterBar,
  SearchInput,
  SelectFilter,
  type Filters,
} from "@/components/app/filter-bar";
import { PdfDialog, type PdfTarget } from "@/components/app/pdf-dialog";
import { ShareDialog, type ShareTarget } from "@/components/app/share-dialog";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { Pagination } from "@/components/app/pagination";
import { StatusBadge } from "@/components/app/status-badge";

type InvoiceRow = {
  id: string;
  kind: "invoice" | "credit_note";
  contact_id: string;
  full_number: string | null;
  issue_date: string | null;
  due_date: string | null;
  currency: string;
  subtotal: string;
  tax_total: string;
  total: string;
  status: string;
  contact_name: string | null;
  effective_status: string;
};

const PAGE_SIZE = 25;

// The backend filters on the stored status; "overdue" is a derived state
// (effective_status), so that option is resolved client-side over the full set.
const OVERDUE = "overdue";
// Backend hard limit for `limit`; used to fetch the whole set in overdue mode.
const MAX_FETCH = 500;

const STATUS_OPTIONS = [
  { value: "draft", label: "Borrador" },
  { value: "issued", label: "Emitida" },
  { value: "sent", label: "Enviada" },
  { value: "partially_paid", label: "Cobro parcial" },
  { value: "paid", label: "Cobrada" },
  { value: OVERDUE, label: "Vencido" },
  { value: "voided", label: "Anulada" },
];

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = {
  date_from: isIsoDate,
  date_to: isIsoDate,
  status: STATUS_OPTIONS.map((option) => option.value),
};

/** Default filter period: the current year. */
function currentYearRange(): [string, string] {
  const year = new Date().getFullYear();
  return [`${year}-01-01`, `${year}-12-31`];
}

export default function InvoicesPage() {
  const [data, setData] = useState<Paged<InvoiceRow> | null>(null);
  const [offset, setOffset] = useState(0);
  const [pdf, setPdf] = useState<PdfTarget>(null);
  const [share, setShare] = useState<ShareTarget>(null);
  // Filters live in the URL. The period defaults to the current year; picking
  // "Todo" leaves `?date_from=&date_to=` so that choice survives a reload.
  const [yearFrom, yearTo] = currentYearRange();
  const [filters, setFilters] = useUrlFilters<Filters>(
    { q: "", date_from: yearFrom, date_to: yearTo, status: "" },
    { allowed: FILTER_RULES },
  );
  // Any filter change, also from outside (back/forward, a link to this same
  // page), returns to the first page.
  useFiltersChanged(filters, () => setOffset(0));

  const overdueMode = filters.status === OVERDUE;

  const fetchData = useCallback(async () => {
    try {
      const query = qs({
        q: filters.q,
        status: overdueMode ? "" : filters.status,
        date_from: filters.date_from,
        date_to: filters.date_to,
        limit: overdueMode ? MAX_FETCH : PAGE_SIZE,
        offset: overdueMode ? 0 : offset,
      });
      setData(await api<Paged<InvoiceRow>>(`/invoices${query}`));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error cargando facturas");
    }
  }, [filters, offset, overdueMode]);
  const { loading, reload: load } = useLoad(fetchData);

  function patchFilters(patch: Partial<Filters>) {
    setFilters(patch);
    setOffset(0);
  }

  // Rows + totals for the current view. In overdue mode the whole set is
  // filtered and paginated client-side and the sums recomputed to match.
  const view = useMemo(() => {
    if (!data) return { rows: [] as InvoiceRow[], total: 0, sumSubtotal: 0, sumTotal: 0 };
    if (!overdueMode) {
      return {
        rows: data.items,
        total: data.total,
        sumSubtotal: Number(data.sum_subtotal ?? 0),
        sumTotal: Number(data.sum_total ?? 0),
      };
    }
    const filtered = data.items.filter((row) => row.effective_status === OVERDUE);
    return {
      rows: filtered.slice(offset, offset + PAGE_SIZE),
      total: filtered.length,
      sumSubtotal: filtered.reduce((acc, row) => acc + Number(row.subtotal), 0),
      sumTotal: filtered.reduce((acc, row) => acc + Number(row.total), 0),
    };
  }, [data, overdueMode, offset]);

  async function rowAction(row: InvoiceRow, verb: "send" | "void" | "pdf" | "share") {
    if (verb === "pdf") {
      setPdf({ url: `/api/invoices/${row.id}/pdf`, title: row.full_number ?? "Factura" });
      return;
    }
    if (verb === "share") {
      setShare({ id: row.id, title: row.full_number ?? "Factura" });
      return;
    }
    if (verb === "void" && !window.confirm("¿Anular el documento? Esta acción no se puede deshacer.")) {
      return;
    }
    try {
      await post(`/invoices/${row.id}/${verb}`, verb === "send" ? {} : undefined);
      toast.success(verb === "send" ? "Factura enviada" : "Factura anulada");
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  // Narrow desktops keep number, client, total, status and menu; the issue date
  // and the subtotal step into the number's info tooltip until there is room.
  const columns: Column<InvoiceRow>[] = [
    {
      key: "issue_date",
      label: "Fecha emisión",
      className: "w-30 whitespace-nowrap",
      showFrom: "lg",
      render: (row) => row.issue_date ?? "—",
    },
    {
      key: "full_number",
      label: "Número",
      className: "font-medium",
      mobile: "title",
      render: (row) =>
        row.full_number ?? <span className="font-normal text-muted-foreground">Borrador</span>,
    },
    {
      key: "contact_name",
      label: "Cliente",
      render: (row, { mobile }) =>
        !row.contact_name ? (
          "—"
        ) : mobile ? (
          // The card is already a link to the document: no link inside a link.
          row.contact_name
        ) : (
          <Link
            href={`/contacts/${row.contact_id}`}
            className="hover:underline"
            onClick={(e) => e.stopPropagation()}
          >
            <LongText text={row.contact_name} className="max-w-18 lg:max-w-40 xl:max-w-72" />
          </Link>
        ),
    },
    {
      key: "subtotal",
      label: "Subtotal",
      className: "w-28 text-right",
      showFrom: "xl",
      mobile: "hide",
      render: (row) => <Money value={row.subtotal} currency={row.currency} />,
    },
    {
      key: "total",
      label: "Total",
      className: "w-28 text-right",
      render: (row) => <Money value={row.total} currency={row.currency} />,
    },
    {
      key: "status",
      label: "Estado",
      className: "w-28",
      render: (row) => <StatusBadge status={row.effective_status} />,
    },
    {
      key: "menu",
      label: "",
      className: "w-10 text-right",
      render: (row) => <RowMenu row={row} onAction={rowAction} />,
    },
  ];

  return (
    <div>
      <PageHeader
        title="Facturas"
        actions={
          <>
            <ExportMenu
              baseUrl="/api/exports/invoices"
              filters={{
                q: filters.q,
                // "overdue" is a client-side derived state the backend does
                // not accept; mirror the list request and drop it.
                status: overdueMode ? "" : filters.status,
                date_from: filters.date_from,
                date_to: filters.date_to,
              }}
            />
            <Button asChild>
              <Link href="/invoices/new">
                <Plus className="size-4" />
                Nueva factura
              </Link>
            </Button>
          </>
        }
      />

      <FilterBar>
        <SearchInput
          value={filters.q}
          onChange={(q) => patchFilters({ q })}
          placeholder="Buscar número o cliente…"
        />
        <DateRangeFilter
          from={filters.date_from}
          to={filters.date_to}
          onChange={(date_from, date_to) => patchFilters({ date_from, date_to })}
        />
        <SelectFilter
          value={filters.status}
          onChange={(status) => patchFilters({ status })}
          options={STATUS_OPTIONS}
          placeholder="Estado"
          allLabel="Todos los estados"
          className="w-44"
        />
      </FilterBar>

      <DataTable
        columns={columns}
        rows={view.rows}
        loading={loading}
        rowHref={(row) => `/invoices/${row.id}`}
        emptyText="No hay facturas para los filtros seleccionados"
        footer={
          <div className="flex items-center justify-end gap-6">
            <span className="text-muted-foreground">
              Subtotal: <Money value={view.sumSubtotal} className="text-foreground" />
            </span>
            <span className="text-muted-foreground">
              Total: <Money value={view.sumTotal} className="text-foreground" />
            </span>
          </div>
        }
      />

      <Pagination total={view.total} limit={PAGE_SIZE} offset={offset} onChange={setOffset} />
      <PdfDialog target={pdf} onClose={() => setPdf(null)} />
      <ShareDialog target={share} onClose={() => setShare(null)} />
    </div>
  );
}

function RowMenu({
  row,
  onAction,
}: {
  row: InvoiceRow;
  onAction: (row: InvoiceRow, verb: "send" | "void" | "pdf" | "share") => void;
}) {
  const router = useRouter();
  const canSend = row.status !== "draft" && row.status !== "voided";
  const canVoid = row.status === "draft" || row.status === "issued";
  // Backend refuses to share drafts: they have no number and may still change.
  const canShare = row.status !== "draft";

  // Duplicate creates a fresh numberless draft copying contact/lines/taxes and
  // opens it directly in the editor.
  async function duplicate() {
    try {
      const created = await post<{ id: string }>(`/invoices/${row.id}/duplicate`);
      toast.success("Factura duplicada");
      router.push(`/invoices/${created.id}`);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Acciones"
          onClick={(e) => e.stopPropagation()}
        >
          <MoreHorizontal className="size-4" />
        </Button>
      </DropdownMenuTrigger>
      {/* Radix portals still bubble React events to the row's onClick (which
          navigates), so stop them here or every menu action also opens the row. */}
      <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()}>
        <DropdownMenuItem onSelect={() => router.push(`/invoices/${row.id}`)}>
          Ver
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => onAction(row, "pdf")}>
          PDF
        </DropdownMenuItem>
        <DropdownMenuItem disabled={!canShare} onSelect={() => onAction(row, "share")}>
          Compartir
        </DropdownMenuItem>
        <DropdownMenuItem disabled={!canSend} onSelect={() => onAction(row, "send")}>
          Enviar
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={duplicate}>
          Duplicar
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          variant="destructive"
          disabled={!canVoid}
          onSelect={() => onAction(row, "void")}
        >
          Anular
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
