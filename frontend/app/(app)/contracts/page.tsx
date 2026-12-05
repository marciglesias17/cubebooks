"use client";

// Contracts list: filter bar, dense table with status chips and signing
// progress, pagination.

import { useCallback, useState } from "react";
import Link from "next/link";
import { Plus } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, qs, ApiError } from "@/lib/api";
import { useFiltersChanged, useUrlFilters } from "@/lib/use-url-filters";
import { Button } from "@/components/ui/button";
import { DataTable, type Column } from "@/components/app/data-table";
import { FilterBar, SearchInput, SelectFilter } from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { PageHeader } from "@/components/app/page-header";
import { Pagination } from "@/components/app/pagination";
import { CONTRACT_STATUS_OPTIONS, ContractStatusBadge } from "./shared";

type ContractRow = {
  id: string;
  title: string;
  status: string;
  contact_id: string | null;
  contact_name: string | null;
  page_count: number;
  signer_count: number;
  signed_count: number;
  expires_at: string | null;
  sent_at: string | null;
  completed_at: string | null;
  created_at: string;
};

type ContractList = { items: ContractRow[]; total: number };

const PAGE_SIZE = 25;

type ContractFilters = { q: string; status: string };

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = {
  status: CONTRACT_STATUS_OPTIONS.map((option) => option.value),
};

function shortDate(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleDateString("es-AD");
}

export default function ContractsPage() {
  const [data, setData] = useState<ContractList | null>(null);
  const [offset, setOffset] = useState(0);
  // Contracts filter on title and status only; the shared `Filters` type
  // carries a date range this list doesn't use. Filters live in the URL so a
  // reload or a shared link restores the view.
  const [filters, setFilters] = useUrlFilters<ContractFilters>(
    { q: "", status: "" },
    { allowed: FILTER_RULES },
  );
  // Any filter change, also from outside (back/forward, a link to this same
  // page), returns to the first page.
  useFiltersChanged(filters, () => setOffset(0));

  const fetchData = useCallback(async () => {
    try {
      const result = await api<ContractList>(
        `/contracts${qs({
          q: filters.q,
          status: filters.status,
          limit: PAGE_SIZE,
          offset,
        })}`,
      );
      setData(result);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error cargando contratos");
    }
  }, [filters, offset]);
  const { loading } = useLoad(fetchData);

  function patchFilters(patch: Partial<ContractFilters>) {
    setFilters(patch);
    setOffset(0);
  }

  // Title, status, signatures and send date always show; customer and page
  // count move into the row's info tooltip on narrow screens (showFrom).
  const columns: Column<ContractRow>[] = [
    {
      key: "title",
      label: "Contrato",
      mobile: "title",
      render: (row) => (
        <LongText text={row.title} className="max-w-48 lg:max-w-56 xl:max-w-72 2xl:max-w-96" />
      ),
    },
    {
      key: "contact_name",
      label: "Cliente",
      showFrom: "lg",
      render: (row) =>
        row.contact_name ? (
          <LongText text={row.contact_name} className="max-w-40 xl:max-w-64" />
        ) : (
          "—"
        ),
    },
    {
      key: "status",
      label: "Estado",
      render: (row) => <ContractStatusBadge status={row.status} />,
    },
    {
      key: "progress",
      label: "Firmas",
      className: "tabular-nums",
      render: (row) => `${row.signed_count} / ${row.signer_count}`,
    },
    {
      key: "pages",
      label: "Págs.",
      className: "tabular-nums",
      mobile: "hide",
      showFrom: "xl",
      render: (row) => row.page_count || "—",
    },
    {
      key: "sent_at",
      label: "Enviado",
      className: "tabular-nums",
      render: (row) => shortDate(row.sent_at),
    },
  ];

  return (
    <>
      <PageHeader
        title="Contratos"
        description="Envía documentos a firmar y consulta su trazabilidad."
        actions={
          <Button asChild>
            <Link href="/contracts/new">
              <Plus className="size-4" /> Nuevo contrato
            </Link>
          </Button>
        }
      />

      <FilterBar>
        <SearchInput
          value={filters.q}
          onChange={(q) => patchFilters({ q })}
          placeholder="Buscar por título…"
        />
        <SelectFilter
          value={filters.status}
          onChange={(status) => patchFilters({ status })}
          options={CONTRACT_STATUS_OPTIONS}
          placeholder="Todos los estados"
        />
      </FilterBar>

      <DataTable
        columns={columns}
        rows={data?.items ?? []}
        loading={loading}
        rowHref={(row) => `/contracts/${row.id}`}
        emptyText="Todavía no hay contratos. Crea uno y súbelo para empezar a recoger firmas."
      />

      <Pagination
        total={data?.total ?? 0}
        limit={PAGE_SIZE}
        offset={offset}
        onChange={setOffset}
      />
    </>
  );
}
